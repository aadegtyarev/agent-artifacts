import html
import re
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from starlette.testclient import TestClient

from agent_artifacts.account_pages import DEVICE_COOKIE
from agent_artifacts.accounts import AgentNameUnavailable
from agent_artifacts.config import Config, WorkspaceConfig
from agent_artifacts.credentials import BROWSER_NAME_PATTERN, NAME_RE, browser_agent_name
from agent_artifacts.google_oidc import GoogleIdentity
from agent_artifacts.pages import AGENT_NAME_HINT, AGENT_NAME_REFUSED
from agent_artifacts.store import Store, hash_key
from agent_artifacts.web import create_app

BASE = "https://app.example"
RAW = "https://raw.example"
ORIGIN = {"Origin": BASE}


def upload(client, key, title, project=None):
    response = client.post(
        "/api/v1/artifacts",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("sample.md", b"# Fixture")},
        data={"title": title, **({"project": project} if project else {})},
    )
    assert response.status_code == 201
    return response.json()["id"]


def request_claim(client, key):
    response = client.post("/api/v1/me/account-claim", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["url"] == BASE + "/account/claim" and body["expires_in"] == 600
    assert key not in response.text and body["code"] not in body["url"]
    return body["code"]


def use_claim(client, code, follow=False, *, proof=None):
    if proof is None:
        preview = client.post("/account/claim", data={"code": code}, headers=ORIGIN | {"Accept": "application/json"})
        assert preview.status_code == 200
        proof = preview.json()["proof"]
    return client.post(
        "/account/claim", data={"code": code, "confirm": "1", "proof": proof}, headers=ORIGIN, follow_redirects=follow
    )


def name_field(page):
    """The Agent name input's tag and its note's text, or None while the note is hidden."""
    field = re.search(r'<input id="agent-name"[^>]*>', page)[0]
    note = re.search(r'<p id="agent-name-note"([^>]*)>([^<]*)</p>', page)
    assert 'class="field-note"' in note[1]
    return field, None if " hidden" in note[1] else html.unescape(note[2])


@pytest.mark.parametrize("enabled", [False, True])
def test_account_menu_is_shared_by_viewer_and_project_when_enabled(tmp_path, enabled):
    store = Store(tmp_path, max_total_bytes=1_000_000)
    key = store.add_agent("preview-agent")
    with TestClient(create_app(Config(tmp_path, BASE, accounts=enabled), store), base_url=BASE) as client:
        project = client.post(
            "/api/v1/projects", headers={"Authorization": f"Bearer {key}"}, json={"title": "Review"}
        ).json()["id"]
        artifact = upload(client, key, "File", project)
        for path in (f"/a/{artifact}", f"/p/{project}"):
            page = client.get(path)
            assert page.status_code == 200
            link = re.findall(r'<a role="menuitem"[^>]+data-act="account"[^>]*>', page.text)
            assert len(link) == int(enabled)
            if enabled:
                assert all(
                    attr in link[0] for attr in ('href="/account"', 'target="_blank"', 'rel="noopener noreferrer"')
                )
                assert re.search(r'data-act="settings"[^\n]+</button>\s*<a[^>]+data-act="account"', page.text)
        account = client.get("/account")
        assert account.status_code == (200 if enabled else 404)
        if enabled:
            assert "To connect this device" in account.text


def test_public_browser_claims_pairs_and_revokes_one_device(tmp_path):
    store = Store(tmp_path, max_total_bytes=1_000_000)
    key, outsider = store.add_agent("alice-agent"), store.add_agent("unclaimed-agent")
    app = create_app(Config(tmp_path, BASE, raw_url=RAW, accounts=True), store)
    with TestClient(app, base_url=BASE) as owner, TestClient(app, base_url=BASE) as receiver:
        project = owner.post(
            "/api/v1/projects", headers={"Authorization": f"Bearer {key}"}, json={"title": "My Project"}
        ).json()["id"]
        member = upload(owner, key, "A grouped file", project)
        standalone = upload(owner, key, "A stand-alone file")
        upload(owner, outsider, "A file this owner cannot list")
        assert receiver.get(f"/a/{member}").status_code == 200
        root = receiver.get("/")
        assert 'name="code"' not in root.text and "To connect this device" in root.text
        assert receiver.get(RAW + "/").status_code == 404
        assert owner.post("/api/v1/me/account-claim").status_code == 401
        code = request_claim(owner, key)
        assert owner.post("/account/claim", data={"code": code, "confirm": "1"}).status_code == 403
        preview = owner.post("/account/claim", data={"code": code}, headers=ORIGIN)
        assert preview.status_code == 200 and "alice-agent" in preview.text
        assert 'name="confirm"' in preview.text and DEVICE_COOKIE not in owner.cookies
        proof = re.search(r'name="proof" value="([a-f0-9]{64})"', preview.text)[1]
        assert owner.post("/account/claim", data={"code": code, "confirm": "1"}, headers=ORIGIN).status_code == 400
        response = use_claim(owner, code, proof=proof)
        assert response.status_code == 303 and response.headers["location"] == "/account?linked=1#account-agents"
        assert all(token in response.headers["set-cookie"].lower() for token in ("secure", "httponly", "samesite=lax"))
        assert use_claim(receiver, code, proof=proof).status_code == 409
        assert owner.post("/api/v1/me/account-claim", headers={"Authorization": f"Bearer {key}"}).status_code == 409
        home = owner.get("/")
        assert home.url.path == "/account" and "Your account" in home.text
        assert f'href="/p/{project}"' in home.text and f'href="/a/{member}"' in home.text
        assert f'href="/a/{standalone}"' in home.text and "Files without a project" in home.text
        assert "A file this owner cannot list" not in home.text
        assert owner.post("/account/devices/connect", headers={"Origin": "https://other.example"}).status_code == 403
        assert receiver.post("/account/devices/connect", headers=ORIGIN, follow_redirects=False).status_code == 303
        offer = owner.post("/account/devices/connect", headers=ORIGIN)
        code = re.search(r'class="account-code">([A-Z2-9]{4}-[A-Z2-9]{4})', offer.text)[1]
        assert offer.headers["cache-control"] == "no-store"
        assert code not in owner.get("/account").text
        assert 'name="code"' in receiver.get("/").text
        response = receiver.post("/account/connect", data={"code": code}, headers=ORIGIN)
        assert response.url.path == "/account" and "A grouped file" in response.text
        assert receiver.cookies.get(DEVICE_COOKIE) != owner.cookies.get(DEVICE_COOKIE)
        receiver_id = store.accounts.device(receiver.cookies.get(DEVICE_COOKIE)).id
        outsider_device = store.accounts.issue_claim(hash_key(outsider))
        with TestClient(app, base_url=BASE) as other:
            assert use_claim(other, outsider_device).status_code == 303
            unavailable = other.post("/account/devices/sign-out", data={"device": receiver_id}, headers=ORIGIN)
            assert unavailable.status_code == 404
        assert owner.post("/account/devices/sign-out", data={"device": receiver_id}, headers=ORIGIN).status_code == 200
        assert receiver.get("/account").url.path == "/"
        assert 'name="code"' not in receiver.get("/").text
        assert receiver.post("/account/connect", data={"code": code}, headers=ORIGIN).status_code == 400
        assert receiver.get(f"/a/{member}").status_code == 200


class FakeGoogle:
    def __init__(self, config, public_url, raw_url):
        self.callbacks = {url + "/auth/callback" for url in (public_url, raw_url) if url}

    def authorization_url(self, **kwargs):
        return "https://accounts.google.com/auth?" + urlencode(kwargs)

    def exchange(self, *, code, **kwargs):
        # The same email is not proof of the same subject.
        return GoogleIdentity(code, "person@company.example", "Person")


def test_browser_recovers_and_changes_only_the_requested_agent_key(tmp_path):
    store = Store(tmp_path, max_total_bytes=1_000_000)
    existing_key = store.add_agent("old-agent")
    app = create_app(Config(tmp_path, BASE, accounts=True), store)
    with TestClient(app, base_url=BASE) as owner, TestClient(app, base_url=BASE) as receiver:
        assert use_claim(owner, request_claim(owner, existing_key)).status_code == 303
        assert owner.post("/account/agents/key", data={"name": "other-agent"}).status_code == 403
        issued = owner.post("/account/agents/key", data={"name": "other-agent"}, headers=ORIGIN)
        key = re.search(r"AGENT_ARTIFACTS_KEY=(aa_[\w-]+)", issued.text)[1]
        assert issued.headers["cache-control"] == "no-store"
        file = upload(owner, key, "Keep this file")
        assert key not in owner.get("/account").text
        assert owner.post("/account/agents/key", data={"name": "other-agent"}, headers=ORIGIN).status_code == 409
        confirm = owner.post("/account/agents/revoke", data={"name": "other-agent"}, headers=ORIGIN)
        assert confirm.status_code == 200 and "Revoke this key?" in confirm.text
        headers = {"Authorization": f"Bearer {key}"}
        assert owner.get("/api/v1/me", headers=headers).status_code == 200
        response = owner.post("/account/agents/revoke", data={"name": "other-agent", "confirm": "1"}, headers=ORIGIN)
        assert "Key revoked" in response.text and "Keep this file" in response.text
        assert owner.get("/api/v1/me", headers=headers).status_code == 401
        assert receiver.get(f"/a/{file}").status_code == 200
        assert owner.get("/api/v1/me", headers={"Authorization": f"Bearer {existing_key}"}).status_code == 200

        def recovery_code():
            result = owner.post("/account/recovery/key", headers=ORIGIN)
            assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
            return re.search(r'id="setup"[^>]+value="([\w-]{43})"', result.text)[1]

        first, replacement = recovery_code(), recovery_code()
        assert first != replacement and replacement not in owner.get("/account").text
        assert receiver.post("/account/recover", data={"code": replacement}).status_code == 403
        assert receiver.post("/account/recover", data={"code": first}, headers=ORIGIN).status_code == 400
        recovered = receiver.post("/account/recover", data={"code": replacement}, headers=ORIGIN)
        assert recovered.url.path == "/account" and "Keep this file" in recovered.text
        assert owner.get("/account").url.path == "/"
        assert owner.post("/account/recover", data={"code": replacement}, headers=ORIGIN).status_code == 400
        unintentional = receiver.post(
            "/account/agents/key", data={"name": "other-agent", "purpose": "new"}, headers=ORIGIN
        )
        assert unintentional.status_code == 409 and "AGENT_ARTIFACTS_KEY=" not in unintentional.text
        new = receiver.post("/account/agents/key", data={"name": "other-agent", "purpose": "reissue"}, headers=ORIGIN)
        next_key = re.search(r"AGENT_ARTIFACTS_KEY=(aa_[\w-]+)", new.text)[1]
        assert receiver.get("/api/v1/me", headers={"Authorization": f"Bearer {next_key}"}).status_code == 200
        assert receiver.get("/api/v1/me", headers=headers).status_code == 401


def test_prefilled_agent_name_can_only_issue_once(tmp_path):
    store = Store(tmp_path, max_total_bytes=1_000_000)
    key = store.add_agent("existing")
    store.add_agent("Agent")
    store.add_agent("Agent-2")
    app = create_app(Config(tmp_path, BASE, accounts=True), store)
    with TestClient(app, base_url=BASE) as owner:
        assert use_claim(owner, request_claim(owner, key)).status_code == 303
        dashboard = owner.get("/account")
        assert re.search(r'id="agent-name"[^>]+value="Agent-3"', dashboard.text)
        form = {"name": "Agent-3", "purpose": "new"}
        headers = ORIGIN | {"Accept": "application/json"}
        issued = owner.post("/account/agents/key", headers=headers, data=form)
        assert issued.status_code == 201 and issued.headers["cache-control"] == "no-store"
        assert issued.json()["name"] == "Agent-3"
        setup = issued.json()["setup"]
        assert re.search(r"AGENT_ARTIFACTS_KEY=aa_[A-Za-z0-9_-]{43}$", setup)
        assert upload(owner, setup.split("AGENT_ARTIFACTS_KEY=")[1], "First upload")
        replay = owner.post("/account/agents/key", headers=headers, data=form)
        assert replay.status_code == 409 and "setup" not in replay.json()
        assert store.agent_info("Agent-4") is None
        after = owner.get("/account")
        assert "First upload" in after.text and re.search(r'id="agent-name"[^>]+value="Agent-4"', after.text)
        assert "AGENT_ARTIFACTS_KEY=" not in after.text


def test_create_key_turns_spaces_into_hyphens_and_notes_a_refused_name(tmp_path):
    store = Store(tmp_path, max_total_bytes=1_000_000)
    key = store.add_agent("existing")
    app = create_app(Config(tmp_path, BASE, accounts=True), store)
    with TestClient(app, base_url=BASE) as owner:
        assert use_claim(owner, request_claim(owner, key)).status_code == 303
        field, note = name_field(owner.get("/account").text)
        assert note is None and "aria-invalid" not in field and 'maxlength="64"' in field
        assert r'pattern="\s*[A-Za-z0-9_\-][A-Za-z0-9_.\-\s]*"' in field
        assert f'title="{AGENT_NAME_HINT}"' in field and AGENT_NAME_REFUSED.endswith(AGENT_NAME_HINT)

        # The script's request: the name as issued, or the refusal for the field.
        as_json = ORIGIN | {"Accept": "application/json"}
        issued = owner.post(
            "/account/agents/key", headers=as_json, data={"name": "  Claude -- Code\tWork ", "purpose": "new"}
        )
        assert issued.status_code == 201 and issued.json()["name"] == "Claude-Code-Work"
        assert store.agent_info("Claude-Code-Work") is not None
        again = owner.post("/account/agents/key", headers=as_json, data={"name": "Claude Code Work", "purpose": "new"})
        assert again.status_code == 409 and again.json()["field"] == "name"
        refused = owner.post("/account/agents/key", headers=as_json, data={"name": "Агент", "purpose": "new"})
        assert refused.status_code == 400 and refused.json() == {"message": AGENT_NAME_REFUSED, "field": "name"}

        # Without the script: the note under the field keeps the name as checked.
        page = owner.post("/account/agents/key", headers=ORIGIN, data={"name": "Claude Code Wörk", "purpose": "new"})
        field, note = name_field(page.text)
        assert page.status_code == 400 and note == AGENT_NAME_REFUSED and 'value="Claude-Code-Wörk"' in field
        assert 'aria-describedby="agent-name-note"' in field and 'aria-invalid="true"' in field
        assert " autofocus" in field
        assert page.text.count(AGENT_NAME_REFUSED) == 1
        page = owner.post("/account/agents/key", headers=ORIGIN, data={"name": "Claude Code Work", "purpose": "new"})
        field, note = name_field(page.text)
        assert page.status_code == 409 and note.startswith("This agent name is not available.")
        # Issue new key names a listed agent, not the field: its answer stays above.
        page = owner.post(
            "/account/agents/key", headers=ORIGIN, data={"name": "Claude-Code-Work", "purpose": "reissue"}
        )
        field, note = name_field(page.text)
        assert page.status_code == 409 and note is None and "aria-invalid" not in field
        assert '<p role="status">This agent name is not available.' in page.text


def test_only_the_browser_forms_turn_spaces_into_hyphens(tmp_path, monkeypatch):
    cases = {"Claude Code Work": "Claude-Code-Work", " a \t\u00a0b ": "a-b", " ": "", "Claude - Code": "Claude-Code"}
    cases |= {"a--b": "a-b", "  Claude   Code Work ": "Claude-Code-Work", "-x -": "-x-", " _a.-.b": "_a.-.b"}
    for typed, name in cases.items():
        assert browser_agent_name(typed) == name
    # The browser's pattern lets through what the server takes after the hyphens.
    samples = ("Claude Code Work", " x ", "a.b c", "-x", "_", "a  .", "", "  ")
    samples += ("Агент", ".hidden", " .x", "a/b", "a b!", "a - b", "--x", "a--b", " - ")
    for typed in samples:
        expected = bool(re.fullmatch(NAME_RE, browser_agent_name(typed)))
        assert bool(re.fullmatch(BROWSER_NAME_PATTERN, typed)) == expected, typed

    # Everywhere else the name is an identifier, taken as it is.
    store = Store(tmp_path, max_total_bytes=1_000_000)
    root = store.add_agent("root", admin=True)
    for refuse in (
        lambda: store.accounts.check_new_agent("account", "Claude Code Work"),
        lambda: store.accounts.create_consented_agent("account", "Claude Code Work"),
        lambda: store.accounts.issue_agent_key("Claude Code Work"),
    ):
        with pytest.raises(AgentNameUnavailable):
            refuse()
    with TestClient(create_app(Config(tmp_path, BASE), store), base_url=BASE) as client:
        invite = client.post(
            "/api/v1/admin/invites", headers={"Authorization": f"Bearer {root}"}, json={"name": "Claude Code Work"}
        )
        assert invite.status_code == 400
    from agent_artifacts.cli import main

    monkeypatch.setenv("AA_DATA_DIR", str(tmp_path))
    assert main(["agent", "add", "Claude Code Work"]) == 2
    assert store.agent_info("Claude-Code-Work") is None and store.agent_info("Claude Code Work") is None


def google_login(client, subject, dest):
    start = client.get("/auth/start", params={"return": dest}, follow_redirects=False)
    assert start.status_code == 303
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    response = client.get("/auth/callback", params={"state": state, "code": subject}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == dest


def test_workspace_entry_uses_same_account_page_without_public_pairing(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_artifacts.web.GoogleOIDC", FakeGoogle)
    store = Store(tmp_path, max_total_bytes=1_000_000)
    key = store.add_agent("old-agent")
    config = Config(
        tmp_path, BASE, raw_url=RAW, workspace=WorkspaceConfig("client", "secret", "company.example"), accounts=True
    )
    app = create_app(config, store)
    with TestClient(app, base_url=BASE) as owner, TestClient(app, base_url=BASE) as outsider:
        file = upload(owner, key, "Company file")
        assert owner.get("/").status_code == 200
        assert 'name="return" value="/account"' in owner.get("/").text
        assert owner.get("/account/claim").url.path == "/auth/login"
        assert owner.get("/account", follow_redirects=False).headers["location"] == "/auth/login?return=/account"
        assert owner.get(f"/a/{file}").url.path == "/auth/login"
        assert owner.get(f"/a/{file}/download").status_code == 401
        token = request_claim(owner, key)
        google_login(owner, "verified-subject", "/account")
        account = owner.get("/")
        assert account.url.path == "/account" and "Your account" in account.text
        assert "Connect another device" not in account.text and "Account recovery" not in account.text
        assert "Company file" not in account.text
        assert 'value="Agent"' in account.text and 'id="account-setup" open' in account.text
        preview = owner.post("/account/claim", data={"code": token}, headers=ORIGIN | {"Accept": "application/json"})
        assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
        assert set(preview.json()) == {"agent", "proof"} and token not in preview.text
        google_login(outsider, "different-subject", "/account")
        assert use_claim(outsider, token, proof=preview.json()["proof"]).status_code == 409
        assert store.accounts.claim_name(token) == "old-agent"
        wrong = owner.post("/account/claim", data={"code": key}, headers=ORIGIN | {"Accept": "application/json"})
        assert wrong.status_code == 400 and key not in wrong.text and "proof" not in wrong.json()
        assert use_claim(owner, token, follow=True, proof=preview.json()["proof"]).status_code == 200
        assert "Company file" in owner.get("/account").text
        viewer = owner.get(f"/a/{file}")
        assert viewer.status_code == 200 and 'data-act="account" href="/account"' in viewer.text
        assert DEVICE_COOKIE not in owner.cookies
        assert owner.post("/account/devices/connect", headers=ORIGIN).status_code == 404
        assert "Company file" not in outsider.get("/account").text
        assert outsider.get(RAW + "/account").status_code == 404
        pattern = r'name="device" value="([\w-]+)"'
        own_id = re.search(pattern, owner.get("/account").text)[1]
        with TestClient(app, base_url=BASE) as another:
            google_login(another, "verified-subject", "/account")
            devices = re.findall(pattern, owner.get("/account").text)
            assert len(devices) == 2 and own_id in devices
            another_id = next(id_ for id_ in devices if id_ != own_id)
            assert (
                outsider.post("/account/devices/sign-out", data={"device": another_id}, headers=ORIGIN).status_code
                == 404
            )
            assert (
                owner.post("/account/devices/sign-out", data={"device": another_id}, headers=ORIGIN).status_code == 200
            )
            assert another.get("/account").url.path == "/auth/login"
            response = owner.post("/account/devices/sign-out", data={"device": own_id}, headers=ORIGIN)
            assert response.url.path == "/auth/signed-out"
            assert owner.get("/account").url.path == "/auth/login"
