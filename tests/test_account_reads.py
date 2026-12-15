"""Agents linked to one account have equal rights on each other's files and projects."""

import pytest
from starlette.testclient import TestClient

from agent_artifacts.config import Config
from agent_artifacts.store import Store, hash_key
from agent_artifacts.web import create_app


@pytest.fixture
def env(tmp_path):
    config = Config(data_dir=tmp_path, public_url="https://art.example.org", max_file_bytes=1000)
    store = Store(tmp_path, max_total_bytes=10**6)
    keys = {name: store.add_agent(name) for name in ("pc", "laptop", "stranger")}
    # pc and laptop are one person's; stranger is someone else's.
    a = store.accounts
    first = a.claim_agent(a.issue_claim(hash_key(keys["pc"])))
    a.claim_agent(a.issue_claim(hash_key(keys["laptop"])), device_token=first.device_token)
    a.claim_agent(a.issue_claim(hash_key(keys["stranger"])))
    with TestClient(create_app(config, store)) as client:
        yield client, store, keys


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def make(client, key):
    project = client.post("/api/v1/projects", headers=auth(key), json={"title": "Spec"}).json()
    art = client.post(
        "/api/v1/artifacts", headers=auth(key), data={"project": project["id"]}, files={"file": ("a.txt", b"hello")}
    ).json()
    return project, art


def test_peer_lists_and_reads_files_and_projects(env):
    client, _, keys = env
    project, art = make(client, keys["pc"])
    listed = client.get("/api/v1/artifacts", headers=auth(keys["laptop"])).json()
    assert [(a["id"], a["agent"]) for a in listed] == [(art["id"], "pc")]
    projects = client.get("/api/v1/projects", headers=auth(keys["laptop"])).json()
    assert [(p["id"], p["agent"]) for p in projects] == [(project["id"], "pc")]
    detail = client.get(f"/api/v1/projects/{project['id']}", headers=auth(keys["laptop"])).json()
    assert detail["agent"] == "pc" and [a["id"] for a in detail["artifacts"]] == [art["id"]]
    assert client.get(f"/api/v1/projects/{project['id']}/summary", headers=auth(keys["laptop"])).status_code == 200
    content = client.get(f"/api/v1/artifacts/{art['id']}/content", headers=auth(keys["laptop"]))
    assert content.status_code == 200 and content.content == b"hello"
    assert client.get(f"/api/v1/artifacts/{art['id']}/comments", headers=auth(keys["laptop"])).status_code == 200


def test_own_files_carry_no_agent_field(env):
    client, _, keys = env
    make(client, keys["pc"])
    listed = client.get("/api/v1/artifacts", headers=auth(keys["pc"])).json()
    assert len(listed) == 1 and "agent" not in listed[0]


def test_peer_replaces_edits_and_renames_but_owner_stays(env):
    client, store, keys = env
    project, art = make(client, keys["pc"])
    h = auth(keys["laptop"])
    replaced = client.put(f"/api/v1/artifacts/{art['id']}", headers=h, files={"file": ("a.txt", b"new")})
    assert replaced.status_code == 200
    revision = replaced.json()["revision"]
    assert revision != art["revision"]
    by_content = client.put(
        f"/api/v1/artifacts/{art['id']}/content",
        headers={**h, "If-Match": f'"{revision}"'},
        files={"file": ("a.txt", b"newer")},
    )
    assert by_content.status_code == 200
    assert client.get(f"/api/v1/artifacts/{art['id']}/content", headers=auth(keys["pc"])).content == b"newer"
    edited = client.patch(f"/api/v1/artifacts/{art['id']}", headers=h, json={"title": "Renamed"})
    assert edited.status_code == 200 and edited.json()["title"] == "Renamed"
    renamed = client.patch(f"/api/v1/projects/{project['id']}", headers=h, json={"title": "Spec 2"})
    assert renamed.status_code == 200 and renamed.json()["title"] == "Spec 2"
    assert store.get(art["id"]).owner == "pc"
    assert store.list("laptop") == []


def test_stale_revision_still_conflicts_for_a_peer(env):
    client, _, keys = env
    _, art = make(client, keys["pc"])
    stale = client.put(
        f"/api/v1/artifacts/{art['id']}/content",
        headers={**auth(keys["laptop"]), "If-Match": '"' + "0" * 32 + '"'},
        files={"file": ("a.txt", b"x")},
    )
    assert stale.status_code == 412


def test_peer_comments_replies_resolves_and_deletes(env):
    client, store, keys = env
    project, art = make(client, keys["pc"])
    h = auth(keys["laptop"])
    posted = client.post(f"/api/v1/artifacts/{art['id']}/comments", headers=h, json={"text": "AI: note"})
    assert posted.status_code == 201
    n = posted.json()["n"]
    assert client.post(f"/api/v1/artifacts/{art['id']}/take", headers=h).status_code == 200
    assert (
        client.post(
            f"/api/v1/artifacts/{art['id']}/comments/{n}/reply", headers=h, json={"text": "AI: done"}
        ).status_code
        == 201
    )
    assert (
        client.patch(f"/api/v1/artifacts/{art['id']}/comments/{n}", headers=h, json={"resolved": True}).status_code
        == 200
    )
    assert client.delete(f"/api/v1/artifacts/{art['id']}/comments/{n}", headers=h).status_code == 204
    assert client.delete(f"/api/v1/artifacts/{art['id']}/drafts", headers=h).status_code == 204
    assert client.delete(f"/api/v1/artifacts/{art['id']}", headers=h).status_code == 204
    assert client.get(f"/api/v1/artifacts/{art['id']}/content", headers=auth(keys["pc"])).status_code == 404
    assert client.delete(f"/api/v1/projects/{project['id']}", headers=h).status_code == 204
    assert client.get(f"/api/v1/projects/{project['id']}", headers=auth(keys["pc"])).status_code == 404


def test_other_accounts_and_unlinked_agents_see_nothing(env):
    client, store, keys = env
    project, art = make(client, keys["pc"])
    h = auth(keys["stranger"])
    assert client.get("/api/v1/artifacts", headers=h).json() == []
    assert client.get("/api/v1/projects", headers=h).json() == []
    assert client.get(f"/api/v1/projects/{project['id']}", headers=h).status_code == 404
    assert client.get(f"/api/v1/artifacts/{art['id']}/content", headers=h).status_code == 404
    assert client.put(f"/api/v1/artifacts/{art['id']}", headers=h, files={"file": ("a.txt", b"x")}).status_code == 404
    assert client.patch(f"/api/v1/artifacts/{art['id']}", headers=h, json={"title": "t"}).status_code == 404
    assert client.patch(f"/api/v1/projects/{project['id']}", headers=h, json={"title": "t"}).status_code == 404
    assert client.delete(f"/api/v1/artifacts/{art['id']}", headers=h).status_code == 404
    assert client.post(f"/api/v1/artifacts/{art['id']}/comments", headers=h, json={"text": "x"}).status_code == 404
    loner = store.add_agent("loner")
    assert client.get("/api/v1/artifacts", headers=auth(loner)).json() == []
    assert store.account_peers("loner") == ["loner"]
