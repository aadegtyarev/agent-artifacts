"""Deleting for good, Google Drive included; never contacts Google."""

import pytest
from test_drive_web import upload
from test_workspace_drive import DATA, env, login  # noqa: F401 (env is a fixture)
from test_workspace_web import MAIN

from agent_artifacts.drive_erase import DriveErasures
from agent_artifacts.drive_storage import DriveTransientError
from agent_artifacts.workspace_drive import DriveGrantRequired

REPORT = "application/vnd.google-apps.document"


@pytest.fixture
def space(env, monkeypatch):  # noqa: F811
    client, store, folder, keys, _, calls, *_ = env
    now = [store.clock()]
    monkeypatch.setattr(store, "clock", lambda: now[0])
    monkeypatch.setattr(store.trash, "_clock", lambda: now[0])
    monkeypatch.setattr("agent_artifacts.web._ERASE_INTERVAL_SECONDS", 3600)
    login(client, "author")
    return client, store, folder, keys["author"], client.app.state.erasures, now, calls["refreshes"]


def queue(store):
    with store._conn() as db:
        return db.execute("SELECT kind, object_id, subject, tries FROM drive_erasures ORDER BY sequence").fetchall()


def drive_id(store, artifact):
    return store.get_drive(artifact)[1].file_id


def test_an_agent_deletes_a_file_here_at_once_and_then_in_drive(space):
    client, store, folder, key, erasures, _, opened = space
    item = upload(client, key, "draft.txt", DATA).json()["id"]
    kept = upload(client, key, "kept.txt", DATA).json()["id"]
    file_id = drive_id(store, item)
    upload(client, key, "draft.txt", b"second version", item)
    assert client.delete(f"/api/v1/artifacts/{item}", headers=key).status_code == 204
    assert client.get(f"/a/{item}").status_code == 404 and file_id in folder.entries
    assert queue(store) == [("file", file_id, "author", 0)]
    opened.clear()
    assert erasures.run_due() == 1 and opened == ["author"]
    assert folder.erased == [file_id] and file_id not in folder.entries and queue(store) == []
    assert client.get(f"/a/{kept}").status_code == 200
    with store._conn() as db:
        for table in ("drive_refs", "drive_versions", "drive_names", "drive_attempts"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE artifact_id = ?", (item,)).fetchone()  # noqa: S608
    assert upload(client, key, "draft.txt", DATA).status_code == 201  # its name is free again


def test_a_project_goes_with_its_files_and_its_empty_folder(space):
    client, store, folder, key, erasures, _, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Old"}).json()["id"]
    items = [upload(client, key, f"{n}.txt", DATA, project=project).json()["id"] for n in "ab"]
    files, home = [drive_id(store, i) for i in items], store.drive_layout.project_folder(project)
    assert client.delete(f"/api/v1/projects/{project}", headers=key).status_code == 204
    assert client.get(f"/p/{project}").status_code == 404
    assert erasures.run_due() == 3 and folder.erased == [*files, home] and queue(store) == []


def test_a_folder_with_something_else_in_it_stays(space):
    client, store, folder, key, erasures, _, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Shared notes"}).json()["id"]
    item = upload(client, key, "a.txt", DATA, project=project).json()["id"]
    file_id, home = drive_id(store, item), store.drive_layout.project_folder(project)
    folder.entries["by-hand"] = {"id": "by-hand", "mimeType": "text/plain", "parents": [home]}
    assert client.delete(f"/api/v1/projects/{project}", headers=key).status_code == 204
    assert erasures.run_due() == 2 and folder.erased == [file_id]
    assert home in folder.entries and "by-hand" in folder.entries and queue(store) == []


@pytest.mark.parametrize("change", ["moved", "not ours", "gone"])
def test_only_the_services_own_object_in_its_own_place_is_erased(space, change):
    client, store, folder, key, erasures, _, _ = space
    item = upload(client, key, "a.txt", DATA).json()["id"]
    file_id = drive_id(store, item)
    if change == "moved":
        folder.entries["elsewhere"] = {"id": "elsewhere", "mimeType": folder.entries[folder.root]["mimeType"]}
        folder.entries[file_id]["parents"] = ["elsewhere"]
    elif change == "not ours":
        folder.entries[file_id]["appProperties"] = {}
    else:
        del folder.entries[file_id]
    assert client.delete(f"/api/v1/artifacts/{item}", headers=key).status_code == 204
    assert erasures.run_due() == 1 and folder.erased == [] and queue(store) == []


def test_a_deletion_waits_for_google_and_is_never_lost(space, monkeypatch):
    client, store, folder, key, erasures, now, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Old"}).json()["id"]
    item = upload(client, key, "a.txt", DATA, project=project).json()["id"]
    file_id = drive_id(store, item)
    assert client.delete(f"/api/v1/projects/{project}", headers=key).status_code == 204
    for failure in (DriveTransientError("down"), DriveGrantRequired("revoked")):

        def refuse(subject, failure=failure):
            raise failure

        assert DriveErasures(store, refuse).run_due() == 0
        assert folder.erased == [] and len(queue(store)) == 2
        assert erasures.run_due() == 0  # not due again yet
        now[0] += 120
    assert erasures.run_due() == 2 and folder.erased[0] == file_id and queue(store) == []


def test_the_account_deletes_a_drive_file_after_the_undo_time(space):
    client, store, folder, key, erasures, now, _ = space
    item = upload(client, key, "a.txt", DATA).json()["id"]
    file_id = drive_id(store, item)

    def delete():
        data = {"kind": "file", "target": item}
        found = client.post("/account/delete", data=data, headers={"Origin": MAIN}, follow_redirects=False)
        assert found.status_code == 303
        return found.headers["location"].partition("account-undo-")[2]

    deletion = delete()
    assert client.get(f"/a/{item}").status_code == 404 and erasures.run_due() == 0 and folder.erased == []
    back = client.post("/account/undo", data={"deletion": deletion}, headers={"Origin": MAIN})
    assert back.status_code == 200 and client.get(f"/a/{item}/download").content == DATA
    delete()
    now[0] += 61
    assert erasures.run_due() == 1 and folder.erased == [file_id]
    with store._conn() as db:
        assert not db.execute("SELECT 1 FROM account_deletions").fetchone()


def test_the_account_deletes_a_project_with_files_on_disk_and_in_drive(space):
    client, store, folder, key, erasures, now, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Mixed"}).json()["id"]
    item = upload(client, key, "a.txt", DATA, project=project).json()["id"]
    file_id, home = drive_id(store, item), store.drive_layout.project_folder(project)
    asked = client.post("/account/delete", data={"kind": "project", "target": project}, headers={"Origin": MAIN})
    assert asked.status_code == 409  # the exact contents are confirmed first
    scope = asked.text.partition(f'value="{project}"')[2].partition('name="scope" value="')[2].partition('"')[0]
    data = {"kind": "project", "target": project, "scope": scope}
    assert client.post("/account/delete", data=data, headers={"Origin": MAIN}).status_code == 200
    now[0] += 61
    store.purge_expired()
    assert store.public_project(project) is None and store.projects("agent-author") == []
    assert erasures.run_due() == 2 and folder.erased == [file_id, home]


def test_a_review_document_goes_with_its_file(space):
    client, store, folder, key, erasures, now, _ = space
    items = [upload(client, key, f"{n}.txt", DATA).json()["id"] for n in "ab"]
    files = [drive_id(store, i) for i in items]
    home = folder.entries[files[0]]["parents"]
    for doc, item in zip(("doc-known", "doc-unconfirmed"), items, strict=True):
        tag = {"agentArtifactsReport": item}
        folder.entries[doc] = {"id": doc, "mimeType": REPORT, "parents": home, "appProperties": tag}
    with store._conn(write=True) as db:
        db.execute("INSERT INTO review_documents VALUES (?, ?, 1, 'doc-known', NULL)", (items[0], files[0]))
        db.execute("INSERT INTO review_documents VALUES (?, ?, 1, NULL, NULL)", (items[1], files[1]))
        db.execute(
            "INSERT INTO review_operations (artifact_id, operation_key, kind, payload_hash, requested_at) "
            "VALUES (?, 'k', 'round', 'h', 1)",
            (items[0],),
        )
    for item in items:
        assert client.delete(f"/api/v1/artifacts/{item}", headers=key).status_code == 204
    assert erasures.run_due() == 4 and set(folder.erased) == {"doc-known", "doc-unconfirmed", *files}


def test_a_project_waits_for_an_upload_into_it(space):
    client, store, folder, key, erasures, now, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Busy"}).json()["id"]
    item = upload(client, key, "a.txt", DATA, project=project).json()["id"]
    home = store.drive_layout.project_folder(project)
    with store._conn(write=True) as db:
        db.execute("INSERT INTO drive_names VALUES ('new', ?, 'b.txt', 'b.txt', 'b.txt')", (home,))
        db.execute("INSERT INTO drive_attempts VALUES ('op', 'new', 'new-file', NULL, NULL, ?)", (now[0],))
    busy = client.delete(f"/api/v1/projects/{project}", headers=key)
    assert busy.status_code == 409 and busy.json()["error"] == "storage_conflict"
    assert client.get(f"/a/{item}").status_code == 200 and queue(store) == []  # nothing is half done
    now[0] += 3601
    assert client.delete(f"/api/v1/projects/{project}", headers=key).status_code == 204
    assert ("file", "new-file", "author", 0) in queue(store)


def test_an_agent_without_a_google_account_cannot_delete_a_drive_file(space):
    client, store, folder, key, erasures, *_ = space
    item = upload(client, key, "a.txt", DATA).json()["id"]
    with store._conn(write=True) as db:
        db.execute("DELETE FROM account_agents WHERE agent = 'agent-author'")
    refused = client.delete(f"/api/v1/artifacts/{item}", headers=key)
    assert refused.status_code == 403 and refused.json()["error"] == "drive_account_required"
    assert store.get_drive(item) is not None and queue(store) == []
