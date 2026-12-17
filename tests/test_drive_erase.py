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
    assert erasures.run_due() == 3 and folder.erased == files and folder.trashed == [home] and queue(store) == []


def test_a_folder_with_something_else_in_it_stays(space):
    client, store, folder, key, erasures, _, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Shared notes"}).json()["id"]
    item = upload(client, key, "a.txt", DATA, project=project).json()["id"]
    file_id, home = drive_id(store, item), store.drive_layout.project_folder(project)
    folder.entries["by-hand"] = {"id": "by-hand", "mimeType": "text/plain", "parents": [home]}
    assert client.delete(f"/api/v1/projects/{project}", headers=key).status_code == 204
    assert erasures.run_due() == 2 and folder.erased == [file_id] and folder.trashed == []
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

        def refuse(subject, root=None, failure=failure):
            raise failure

        assert DriveErasures(store, refuse).run_due() == 0
        assert folder.erased == [] and len(queue(store)) == 2
        assert erasures.run_due() == 0  # not due again yet
        now[0] += 120
    assert erasures.run_due() == 2 and folder.erased == [file_id] and queue(store) == []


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
    store.purge_expired()  # takes nothing before its side in Drive is queued
    with store._conn() as db:
        assert db.execute("SELECT 1 FROM projects WHERE id = ?", (project,)).fetchone()
    assert erasures.run_due() == 2 and folder.erased == [file_id] and folder.trashed == [home]
    store.purge_expired()
    with store._conn() as db:
        assert not db.execute("SELECT 1 FROM projects WHERE id = ?", (project,)).fetchone()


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


def test_a_file_goes_with_its_comments_drafts_and_unfinished_move(space):
    client, store, folder, key, erasures, now, _ = space
    projects = [client.post("/api/v1/projects", headers=key, json={"title": t}).json()["id"] for t in ("A", "B")]
    item, other = (upload(client, key, f"{p}.txt", DATA, project=p).json()["id"] for p in projects)
    homes = [store.drive_layout.project_folder(p) for p in projects]
    assert store.add_draft(item, "k" * 64, author="Anna", text="a draft", anchor=None)
    made = client.post(f"/api/v1/artifacts/{item}/comments", headers=key, json={"text": "a comment"})
    assert made.status_code == 201
    move(store, item, projects, homes, sent=1)
    assert client.delete(f"/api/v1/artifacts/{item}", headers=key).status_code == 204
    with store._conn() as db:
        for table in ("drive_moves", "comments", "drafts"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()  # noqa: S608
        assert not db.execute("PRAGMA foreign_key_check").fetchone()
    assert erasures.run_due() == 1 and client.get(f"/a/{other}").status_code == 200


def move(store, item, projects, homes, *, sent):
    values = {
        "artifact_id": item,
        "operation_id": "op",
        "file_id": drive_id(store, item),
        "revision_id": "1",
        "root_id": "root",
        "old_project": projects[0],
        "new_project": projects[1],
        "old_folder": homes[0],
        "new_folder": homes[1],
        "old_name": "a",
        "new_name": "a",
        "new_name_key": "a",
        "preferred": "a",
        "request": "{}",
        "blob_sent": sent,
    }
    with store._conn(write=True) as db:
        db.execute(
            f"INSERT INTO drive_moves ({','.join(values)}) VALUES ({','.join('?' * len(values))})",  # noqa: S608
            tuple(values.values()),
        )


@pytest.mark.parametrize("sent", [0, 1])
def test_a_project_is_not_deleted_under_a_file_on_its_way_into_it(space, sent):
    client, store, folder, key, erasures, now, _ = space
    projects = [client.post("/api/v1/projects", headers=key, json={"title": t}).json()["id"] for t in ("A", "B")]
    item, _ = (upload(client, key, f"{p}.txt", DATA, project=p).json()["id"] for p in projects)
    move(store, item, projects, [store.drive_layout.project_folder(p) for p in projects], sent=sent)
    target = projects[1]
    in_account = client.post("/account/delete", data={"kind": "project", "target": target}, headers={"Origin": MAIN})
    by_agent = client.delete(f"/api/v1/projects/{target}", headers=key)
    if sent:
        assert in_account.status_code == 409 and "is being moved" in in_account.text
        assert by_agent.status_code == 409 and client.get(f"/p/{target}").status_code == 200
    else:  # Drive was never asked to move it
        assert by_agent.status_code == 204 and client.get(f"/a/{item}").status_code == 200


def test_a_broken_object_does_not_keep_the_others(space, monkeypatch):
    client, store, folder, key, erasures, now, _ = space
    items = [upload(client, key, f"{n}.txt", DATA).json()["id"] for n in "ab"]
    files = [drive_id(store, i) for i in items]
    folder.entries[files[0]]["parents"] = ["not/a valid id"]
    for item in items:
        client.delete(f"/api/v1/artifacts/{item}", headers=key)
    assert erasures.run_due() >= 1 and folder.erased == [files[1]]
    assert all(row[1] == files[0] for row in queue(store))


def test_without_the_right_to_erase_the_file_goes_to_the_trash(space):
    client, store, folder, key, erasures, *_ = space
    item = upload(client, key, "a.txt", DATA).json()["id"]
    file_id = drive_id(store, item)
    folder.entries[file_id]["capabilities"] = {"canDelete": False, "canTrash": True}
    client.delete(f"/api/v1/artifacts/{item}", headers=key)
    assert erasures.run_due() == 1 and folder.erased == [] and folder.trashed == [file_id]


def test_nothing_is_erased_when_a_persons_own_folder_is_gone(space):
    client, store, folder, key, erasures, now, _ = space
    item = upload(client, key, "a.txt", DATA).json()["id"]
    client.delete(f"/api/v1/artifacts/{item}", headers=key)
    with store._conn(write=True) as db:
        db.execute("UPDATE drive_erasures SET root_id = 'another-root'")
    for _ in range(6):  # one "not found" proves little
        assert erasures.run_due() == 0 and len(queue(store)) == 1
        now[0] += 90_000
    assert erasures.run_due() == 1 and folder.erased == folder.trashed == queue(store) == []


def test_failures_do_not_count_as_looking_for_an_unconfirmed_document(space):
    client, store, folder, key, erasures, now, _ = space
    item = upload(client, key, "a.txt", DATA).json()["id"]
    with store._conn(write=True) as db:
        db.execute("INSERT INTO review_documents VALUES (?, ?, 1, NULL, NULL)", (item, drive_id(store, item)))
    home = folder.entries[drive_id(store, item)]["parents"]
    client.delete(f"/api/v1/artifacts/{item}", headers=key)

    def refuse(subject, root=None):
        raise DriveTransientError("down")

    for _ in range(4):
        DriveErasures(store, refuse).run_due()
        now[0] += 90_000
    assert erasures.run_due() == 1 and [row[0] for row in queue(store)] == ["report"]  # looked once, not found yet
    tag = {"agentArtifactsReport": item}
    folder.entries["late"] = {"id": "late", "mimeType": REPORT, "parents": home, "appProperties": tag}
    now[0] += 90_000
    assert erasures.run_due() == 1 and "late" in folder.erased and queue(store) == []


def test_a_folder_still_on_its_way_is_looked_for_later(space):
    client, store, folder, key, erasures, now, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Late"}).json()["id"]
    folder.lose_folder_response = True
    assert upload(client, key, "a.txt", DATA, project=project).status_code == 503
    assert client.delete(f"/api/v1/projects/{project}", headers=key).status_code == 204
    assert erasures.run_due() == 0 and len(queue(store)) == 1
    now[0] += 3601
    assert erasures.run_due() == 1 and len(folder.trashed) == 1


def test_an_emptied_project_goes_with_its_folder_or_says_why_not(space):
    client, store, folder, key, erasures, now, _ = space
    project = client.post("/api/v1/projects", headers=key, json={"title": "Emptied"}).json()["id"]
    item = upload(client, key, "a.txt", DATA, project=project).json()["id"]
    home = store.drive_layout.project_folder(project)
    assert client.delete(f"/api/v1/artifacts/{item}", headers=key).status_code == 204 and erasures.run_due() == 1
    asked = client.post("/account/delete", data={"kind": "project", "target": project}, headers={"Origin": MAIN})
    scope = asked.text.partition(f'value="{project}"')[2].partition('name="scope" value="')[2].partition('"')[0]
    # Nobody to clean up in Drive: say so, do not hide the project for ever.
    assert store.trash.delete("project", project, google_subject="author").status == "retained"
    data = {"kind": "project", "target": project, "scope": scope}
    assert client.post("/account/delete", data=data, headers={"Origin": MAIN}).status_code == 200
    now[0] += 61
    assert erasures.run_due() == 1 and folder.trashed == [home]
    store.purge_expired()
    with store._conn() as db:
        assert not db.execute("SELECT 1 FROM projects WHERE id = ?", (project,)).fetchone()


def test_an_unexpected_failure_for_one_person_does_not_stop_the_next(space):
    client, store, folder, key, erasures, now, _ = space
    item = upload(client, key, "a.txt", DATA).json()["id"]
    client.delete(f"/api/v1/artifacts/{item}", headers=key)
    with store._conn(write=True) as db:
        db.execute(
            "INSERT INTO drive_erasures (kind, object_id, marker, folder_id, root_id, subject, next_at) "
            "VALUES ('file', 'other', 'm', 'f', 'r', 'aaa', 0)"
        )
    real = erasures._open

    def open_drive(subject, root=None):
        if subject == "aaa":
            raise RuntimeError("broken")
        return real(subject, root=root)

    assert DriveErasures(store, open_drive).run_due() == 1 and len(folder.erased) == 1
    assert queue(store) == [("file", "other", "aaa", 1)]
