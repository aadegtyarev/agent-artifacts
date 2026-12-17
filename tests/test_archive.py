"""The archive: out of the lists, read only, and back; never contacts Google."""

import re
import sqlite3
from io import BytesIO

import pytest
from test_comments import add_draft, as_author, drafts
from test_projects import TTL, auth, env, later, new_project, patch, upload  # noqa: F401 (env is a fixture)

from agent_artifacts import store as store_module
from agent_artifacts.store import DRAFT_TTL_SECONDS, Store

DAY = 24 * 3600


def archive(client, key, item, kind="artifacts", value=True):
    return client.patch(f"/api/v1/{kind}/{item}", headers=auth(key), json={"archived": value})


def ids(client, key, kind="artifacts", archived=False):
    found = client.get(f"/api/v1/{kind}" + ("?archived=true" if archived else ""), headers=auth(key))
    assert found.status_code == 200
    return [x["id"] for x in found.json()]


def without_archive(db):
    """Back to the schema before the archive, as an older database has it."""
    for view in ("active_artifacts", "active_projects"):
        db.execute(f"DROP VIEW {view}")
    for table in ("artifacts", "projects"):
        db.execute(f"ALTER TABLE {table} DROP COLUMN archived_at")


def test_a_file_leaves_the_lists_stays_open_and_comes_back(env):  # noqa: F811
    client, store, keys = env
    key = keys["alice"]
    item = upload(client, key, "a.txt").json()["id"]
    assert client.post(f"/api/v1/artifacts/{item}/comments", headers=auth(key), json={"text": "see"}).status_code == 201
    done = archive(client, key, item)
    assert done.status_code == 200 and done.json()["archived_at"] and done.json()["expires_at"] is None
    assert ids(client, key) == [] and ids(client, key, archived=True) == [item]
    # Its lifetime ended long ago, and an ordinary file would be gone.
    later(store, TTL * 10)
    store.clean_up()
    assert client.get(f"/a/{item}").status_code == client.get(f"/a/{item}/raw").status_code == 200
    assert client.get(f"/api/v1/artifacts/{item}/content", headers=auth(key)).status_code == 200
    assert len(client.get(f"/a/{item}/comments").json()) == 1
    assert client.get("/api/v1/me", headers=auth(key)).json()["used_bytes"] == 1  # it still takes space
    assert archive(client, key, item).json()["archived_at"] == done.json()["archived_at"]  # asked twice: the first date
    back = archive(client, key, item, value=False).json()
    assert "archived_at" not in back and ids(client, key) == [item] and ids(client, key, archived=True) == []
    assert store.get(item).expires_at == pytest.approx(store.clock() + TTL, abs=5)
    assert archive(client, key, item, value=False).status_code == 200


def test_a_file_whose_lifetime_ends_goes_to_the_archive(env):  # noqa: F811
    client, store, keys = env
    key = keys["alice"]
    start = store.clock()
    now = [start]
    store.clock = lambda: now[0]
    item, other = upload(client, key, "a.txt").json()["id"], upload(client, key, "b.txt").json()["id"]
    assert add_draft(client, item).status_code == 201
    now[0] += TTL - 60
    assert store.archive.put_expired() == 0 and upload(client, key, "b.txt", artifact_id=other).status_code == 200
    # The job runs every second and comes a little early: the link never stops.
    now[0] = start + TTL - 1
    assert client.get(f"/a/{item}").status_code == 200
    assert store.archive.put_expired() == 1 and store.archive.put_expired() == 0
    for moment in (0, 1, DRAFT_TTL_SECONDS * 3):
        now[0] = start + TTL + moment
        store.clean_up()
        assert client.get(f"/a/{item}").status_code == client.get(f"/a/{item}/download").status_code == 200
    assert ids(client, key, archived=True)[-1] == item and item not in ids(client, key)
    assert client.get("/api/v1/me", headers=auth(key)).json()["used_bytes"] == 2
    assert store.get(item).archived_at == start + TTL - 1
    archive(client, key, item, value=False)
    assert store.get(item).expires_at == now[0] + TTL and len(drafts(client, item).json()) == 1


def test_an_upload_that_ends_in_the_archive_starts_no_lifetime(env):  # noqa: F811
    client, store, keys = env
    item = upload(client, keys["alice"]).json()["id"]
    archive(client, keys["alice"], item)
    store.put(BytesIO(b"late"), owner="alice", name="a.txt", kind="txt", size=4, artifact_id=item)
    assert store.get(item).size == 4 and store.get(item).expires_at is None and store.get(item).archived_at


def test_a_project_goes_and_returns_whole(env):  # noqa: F811
    client, _, keys = env
    key = keys["alice"]
    project = new_project(client, key).json()["id"]
    one, two = (upload(client, key, f"{n}.txt", project=project).json()["id"] for n in "ab")
    single = archive(client, key, one).json()
    assert single["project"] == project and single["archived_at"]
    page = client.get(f"/api/v1/projects/{project}", headers=auth(key)).json()
    assert (page["files"], page["archived_files"], [a["id"] for a in page["artifacts"]]) == (1, 1, [two])
    assert f"/a/{one}" not in client.get(f"/p/{project}").text
    assert list(client.get(f"/p/{project}/summary").json()) == [two]
    assert archive(client, key, project, "projects").json()["archived_at"]
    assert ids(client, key) == [] and ids(client, key, "projects") == []
    # The project has its file; only what was put away alone is listed beside it.
    assert ids(client, key, "projects", archived=True) == [project] and ids(client, key, archived=True) == [one]
    assert client.get(f"/p/{project}").status_code == client.get(f"/a/{two}").status_code == 200
    assert client.get(f"/api/v1/projects/{project}", headers=auth(key)).json()["artifacts"][0]["archived_at"]
    for item, value in ((one, False), (two, False), (two, True)):
        refused = archive(client, key, item, value=value)
        assert refused.status_code == 409 and refused.json()["error"] == "project_archived"
    assert "archived_at" not in archive(client, key, project, "projects", False).json()
    assert ids(client, key) == [two] and ids(client, key, archived=True) == [one]
    assert archive(client, key, one, value=False).json()["project"] == project


# What may still be done to an item in the archive. Anything else that writes must be refused.
ALLOWED = {
    ("DELETE", "/api/v1/artifacts/{id}"),
    ("PATCH", "/api/v1/artifacts/{id}"),
    ("DELETE", "/api/v1/projects/{id}"),
    ("PATCH", "/api/v1/projects/{id}"),
}


def writes(client):
    for route in client.app.routes:
        path = re.sub(r":\w+}", "}", getattr(route, "path", ""))
        if "{id}" in path and not path.startswith("/api/v1/admin"):
            for method in sorted(route.methods - {"GET", "HEAD", "OPTIONS"}):
                yield method, path


@pytest.mark.parametrize("whole", [False, True])
def test_every_write_to_the_archive_is_refused(env, whole):  # noqa: F811
    client, _, keys = env
    key = keys["alice"]
    project = new_project(client, key).json()["id"]
    item = upload(client, key, project=project).json()["id"]
    target, kind = (project, "projects") if whole else (item, "artifacts")
    assert archive(client, key, target, kind).status_code == 200
    seen = 0
    for method, path in writes(client):
        of_project = path.startswith(("/api/v1/projects", "/p/"))
        if (method, path) in ALLOWED or (of_project and not whole) or path.startswith("/a/{id}/review/finish/"):
            continue
        url = path.replace("{id}", project if of_project else item).replace("{n}", "1").replace("{d}", "x" * 11)
        refused = client.request(method, url, headers=auth(key) | as_author())
        assert (refused.status_code, refused.json()["error"]) == (409, "archived"), (method, path)
        seen += 1
    assert seen > 20
    for body in ({"title": "New"}, {"project": None}, {"order": 1}):
        assert patch(client, key, item, body).json()["error"] == "archived"
    if whole:
        assert upload(client, key, project=project).json()["error"] == "archived"
        renamed = client.patch(f"/api/v1/projects/{project}", headers=auth(key), json={"title": "New"})
        assert renamed.json()["error"] == "archived"
        other = upload(client, key).json()["id"]
        assert patch(client, key, other, {"project": project}).json()["error"] == "archived"
    assert client.delete(f"/api/v1/{kind}/{target}", headers=auth(key)).status_code == 204
    assert client.get(f"/a/{item}").status_code == 404


def test_an_odd_address_does_not_lead_past_the_archive(env):  # noqa: F811
    client, store, keys = env
    item = upload(client, keys["alice"]).json()["id"]
    archive(client, keys["alice"], item)
    written = upload(client, keys["alice"], data=b"new", artifact_id=f"{item}%0A")
    assert written.status_code == 404 and store.get(item).size == 1


def test_only_the_owner_can_put_away_and_others_learn_nothing(env):  # noqa: F811
    client, _, keys = env
    item = upload(client, keys["alice"]).json()["id"]
    assert archive(client, keys["bob"], item).status_code == 404
    assert archive(client, keys["alice"], item).status_code == 200
    for key in (keys["bob"], "wrong"):
        answer = upload(client, key, artifact_id=item)
        assert answer.status_code == (404 if key == keys["bob"] else 401)
        assert archive(client, key, item, value=False).status_code == answer.status_code
    assert ids(client, keys["bob"], archived=True) == []


@pytest.mark.parametrize("body", [{"archived": 1}, {"archived": None}, {"archived": True, "title": "x"}])
def test_a_request_about_the_archive_says_only_that(env, body):  # noqa: F811
    client, _, keys = env
    item = upload(client, keys["alice"]).json()["id"]
    assert patch(client, keys["alice"], item, body).status_code == 400
    assert client.get("/api/v1/artifacts?archived=yes", headers=auth(keys["alice"])).status_code == 400


def test_drafts_wait_for_the_return(env):  # noqa: F811
    client, store, keys = env
    key = keys["alice"]
    project = new_project(client, key).json()["id"]
    alone, inside = upload(client, key).json()["id"], upload(client, key, project=project).json()["id"]
    for item in (alone, inside):
        assert add_draft(client, item).status_code == 201
    archive(client, key, alone)
    archive(client, key, project, "projects")
    later(store, DRAFT_TTL_SECONDS * 3)
    store.clean_up()
    archive(client, key, alone, value=False)
    archive(client, key, project, "projects", False)
    for item in (alone, inside):
        assert len(drafts(client, item).json()) == 1


def test_projects_in_the_archive_leave_room_for_others(env, monkeypatch):  # noqa: F811
    client, store, keys = env
    key = keys["alice"]
    monkeypatch.setattr(store_module, "MAX_PROJECTS", 1)
    monkeypatch.setattr(store.archive, "_max_projects", 1)
    first = new_project(client, key).json()["id"]
    assert new_project(client, key).status_code == 409
    archive(client, key, first, "projects")
    assert new_project(client, key).status_code == 201
    refused = archive(client, key, first, "projects", False)
    assert refused.status_code == 409 and refused.json()["error"] == "too_many"


def test_an_older_database_gets_the_archive(env, tmp_path):  # noqa: F811
    client, store, keys = env
    item = upload(client, keys["alice"]).json()["id"]
    with sqlite3.connect(store._db) as db:
        without_archive(db)
        db.execute("PRAGMA user_version = 31")
    again = Store(tmp_path, max_total_bytes=10**6, ttl_seconds=TTL)
    assert again.archive.put("artifact", item, owner="alice") and again.archive.holds("artifact", item)
