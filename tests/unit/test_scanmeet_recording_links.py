from types import SimpleNamespace

import pytest

from app.services.scanmeet_recording_links import can_edit, drive_material_url, material_label

DRIVE = "https://drive.google.com/file/d/SyntheticVideo_A1/view"


@pytest.mark.parametrize("suffix", ["", "?usp=sharing", "?usp=drive_link"])
def test_normalizes_google_drive_file_link(suffix):
    assert drive_material_url(DRIVE + suffix) == DRIVE


def test_preserves_only_drive_resource_key():
    assert drive_material_url(DRIVE + "?usp=sharing&resourcekey=0-abc") == DRIVE + "?resourcekey=0-abc"


@pytest.mark.parametrize("value", [
    "http://drive.google.com/file/d/SyntheticVideo_A1/view",
    "https://drive.google.com.example/file/d/SyntheticVideo_A1/view",
    "https://drive.google.com:443/file/d/SyntheticVideo_A1/view",
    "https://drive.google.com@example.test/file/d/SyntheticVideo_A1/view",
    "https://drive.google.com/drive/folders/SyntheticFolder_A/anything",
    "https://drive.google.com/drive/u/001/folders/SyntheticFolder_A",
    "https://drive.google.com/drive/folders/%2e%2e",
    "https://drive.google.com/drive/folders/SyntheticFolder_A#",
    DRIVE.replace("SyntheticVideo_A1", "%2fSyntheticVideo_A1"),
    DRIVE + "#fragment", DRIVE + "?redirect=https://example.test", DRIVE + "\n",
    DRIVE + "?resourcekey=a&resourcekey=b",
])
def test_rejects_non_file_and_unsafe_link_forms(value):
    with pytest.raises(ValueError):
        drive_material_url(value)


def test_only_the_original_host_or_current_cohost_can_manage_link():
    private = {"created_by": "a", "visibility": "private"}
    public = dict(private, visibility="public")
    assert can_edit("cohost", "a", None)
    assert can_edit("cohost", "a", private)
    assert can_edit("cohost", "a", public)  # May withdraw their own link; route prevents cohost publication.
    assert not can_edit("cohost", "b", private)
    assert not can_edit("participant", "a", private)
    assert not can_edit("lobby", "a", private)
    assert can_edit("host", "a", private)
    assert can_edit("host", "a", public)
    assert not can_edit("host", "b", private)
    assert not can_edit("host", "b", public)

from app.routes import scanmeet_recordings
from tests.unit.test_scanmeet_room_routes import (
    ADMIN, OTHER_CLASS, HOST, PUPIL, ROOM, VISITOR, RoomQuery, browser,
)

PATH = f"/scanmeet/recordings/room/{ROOM}"
CSRF = "valid-test-csrf"


def save(client, **overrides):
    return client.post(PATH, data={"_csrf_token": CSRF, "action": "save", "revision": "",
                                   "drive_url": DRIVE, **overrides})


@pytest.fixture
def recordings(browser, monkeypatch):
    app, client, db, sign_in = browser
    events = []
    monkeypatch.setattr(scanmeet_recordings, "get_supabase", lambda: db)
    monkeypatch.setattr(scanmeet_recordings, "log_activity",
                        lambda action, entity, room, **metadata: events.append((action, metadata)))
    return app, client, db, sign_in, events


def test_post_meeting_link_visibility_confirmation_revocation(recordings):
    app, client, db, sign_in, events = recordings
    sign_in(HOST)
    assert client.get(PATH).status_code == 404
    app.config["SCANMEET_RECORDING_LINKS_ENABLED"] = True
    assert save(client).status_code == 404
    db.rows["scanmeet_class_rooms"][0].update(status="ended", ended_at="2026-12-05T00:00:00+00:00")
    assert save(client, _csrf_token="invalid").status_code == 403
    assert save(client, visibility="public").status_code == 400
    assert save(client).status_code == 303
    current = db.rows["scanmeet_recording_links"][0]
    assert current["visibility"] == "private" and current["public_id"] is None
    headers = client.get(PATH).headers
    assert "no-store" in headers["Cache-Control"]
    assert headers["Referrer-Policy"] == "no-referrer"

    for identity in (PUPIL, VISITOR):
        sign_in(identity)
        assert client.get(PATH).status_code == 404
    db.rows["scanmeet_class_lobby"].append(
        dict(room_id=ROOM, user_id=PUPIL, status="admitted", invited_at=None, cohost_granted_at=None))
    sign_in(PUPIL)
    assert DRIVE.encode() in client.get(PATH).data
    assert save(client, revision=current["revision"]).status_code == 403
    assert b"Materi pascarapat" in client.get("/scanmeet/rooms").data
    db.rows["profiles"][1]["class_id"] = OTHER_CLASS
    assert client.get(PATH).status_code == 404

    sign_in(HOST)
    assert save(client, revision="stale").status_code == 409
    assert save(client, revision=current["revision"], visibility="public", confirm_public="yes").status_code == 303
    public_url = "/scanmeet/recordings/public/" + current["public_id"]
    guest = app.test_client()
    public_page = guest.get(public_url)
    assert public_page.status_code == 200
    assert DRIVE.encode() in public_page.data and b"Private synthetic class" not in public_page.data
    assert "no-store" in public_page.headers["Cache-Control"]
    assert "noindex" in public_page.headers["X-Robots-Tag"]
    assert save(client, revision=current["revision"], visibility="private").status_code == 303
    assert guest.get(public_url).status_code == 404
    assert DRIVE not in str(events)
    assert [action for action, _ in events] == ["create", "update", "update"]


def test_revoked_cohost_cannot_manage_own_private_link(recordings):
    app, client, db, sign_in, _ = recordings
    app.config["SCANMEET_RECORDING_LINKS_ENABLED"] = True
    db.rows["scanmeet_class_rooms"][0].update(status="ended", ended_at="2026-12-05T00:00:00+00:00")
    grant = dict(room_id=ROOM, user_id=ADMIN, status="admitted", invited_at="2026-12-01",
                 cohost_granted_at="2026-12-01")
    db.rows["scanmeet_class_lobby"].append(grant)
    sign_in(ADMIN)
    assert save(client, visibility="public", confirm_public="yes").status_code == 403
    assert save(client).status_code == 303
    row = db.rows["scanmeet_recording_links"][0]
    assert row["created_by"] == ADMIN
    sign_in(HOST)
    assert DRIVE.encode() in client.get(PATH).data
    assert save(client, revision=row["revision"]).status_code == 403
    assert client.post(PATH, data={"action": "delete", "revision": row["revision"], "_csrf_token": CSRF}).status_code == 403
    sign_in(ADMIN)
    grant["cohost_granted_at"] = None
    assert client.get(PATH).status_code == 404
    assert save(client, revision=row["revision"]).status_code == 404
    sign_in(HOST)
    assert DRIVE.encode() not in client.get(PATH).data
    assert save(client, revision=row["revision"]).status_code == 403

def test_delete_revokes_scanmeet_public_link(recordings, monkeypatch):
    app, client, db, sign_in, events = recordings
    app.config["SCANMEET_RECORDING_LINKS_ENABLED"] = True
    db.rows["scanmeet_class_rooms"][0].update(status="ended", ended_at="2026-12-05T00:00:00+00:00")
    original = RoomQuery.execute

    def delete(query):
        query.operation = "delete"
        return query

    def execute(query):
        if query.operation != "delete":
            return original(query)
        source = db.rows[query.name]
        removed = [row for row in source if all(matches(row) for matches in query.filters)]
        source[:] = [row for row in source if row not in removed]
        return SimpleNamespace(data=removed)

    monkeypatch.setattr(RoomQuery, "delete", delete, raising=False)
    monkeypatch.setattr(RoomQuery, "execute", execute)
    sign_in(HOST)
    assert save(client, visibility="public", confirm_public="yes").status_code == 303
    row = db.rows["scanmeet_recording_links"][0]
    guest = app.test_client()
    public_url = "/scanmeet/recordings/public/" + row["public_id"]
    assert guest.get(public_url).status_code == 200
    assert client.post(PATH, data={"action": "delete", "revision": row["revision"], "_csrf_token": CSRF}).status_code == 303
    assert not db.rows["scanmeet_recording_links"]
    assert guest.get(public_url).status_code == 404
    assert events[-1] == ("delete", {"old_data": {"visibility": "public"}, "new_data": None})

FOLDER = "https://drive.google.com/drive/folders/SyntheticFolder_A"


@pytest.mark.parametrize("value", [
    FOLDER,
    FOLDER + "/?usp=sharing",
    FOLDER.replace("/drive/folders/", "/drive/u/3/folders/"),
])
def test_normalizes_folder_link_and_labels_without_identifying_file_type(value):
    assert drive_material_url(value + ("&" if "?" in value else "?") + "resourcekey=0-abc") == FOLDER + "?resourcekey=0-abc"
    assert material_label(FOLDER) == "folder"
    assert material_label(DRIVE) == "file"


def test_folder_public_replacement_requires_confirmation_and_rotates_old_link(recordings):
    app, client, db, sign_in, _ = recordings
    app.config["SCANMEET_RECORDING_LINKS_ENABLED"] = True
    db.rows["scanmeet_class_rooms"][0].update(status="ended", ended_at="2026-12-05T00:00:00+00:00")
    sign_in(HOST)
    assert save(client, visibility="public", confirm_public="yes").status_code == 303
    row = db.rows["scanmeet_recording_links"][0]
    old_public_url = "/scanmeet/recordings/public/" + row["public_id"]
    guest = app.test_client()
    assert b"Buka file di Google Drive" in guest.get(old_public_url).data
    english = guest.get(old_public_url, headers={"Accept-Language": "en-GB,en;q=0.8"})
    assert b'<html lang="en">' in english.data and b"Open file in Google Drive" in english.data
    assert b"Private synthetic class" not in english.data and "Accept-Language" in english.headers["Vary"]
    change = dict(revision=row["revision"], visibility="public", drive_url=FOLDER + "?usp=sharing")
    assert save(client, **change).status_code == 400
    assert save(client, confirm_public="yes", **change).status_code == 303
    assert row["drive_url"] == FOLDER
    assert guest.get(old_public_url).status_code == 404
    private_body = client.get(PATH).data
    assert b"folder \xc2\xb7 Google Drive" in private_body
    assert b"Open in Google Drive (new tab)" in private_body
    assert b"Pratinjau tautan" in private_body and b'target="_blank" rel="noopener noreferrer"' in private_body
    assert b"<iframe" not in private_body
    new_public_url = "/scanmeet/recordings/public/" + row["public_id"]
    assert b"Buka folder di Google Drive" in guest.get(new_public_url).data
    db.rows["profiles"][0]["status"] = "inactive"
    assert guest.get(new_public_url).status_code == 404
    db.rows["profiles"][0]["status"] = "active"
    assert save(client, revision=row["revision"], visibility="private", drive_url=FOLDER).status_code == 303
    assert guest.get(new_public_url).status_code == 404
