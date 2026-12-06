from datetime import datetime, timedelta, timezone
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.routes import scanmeet_archives as archives
from tests.unit.test_scanmeet_room_routes import (
    ADMIN, HOST, PUPIL, ROOM, VISITOR, browser, enable_collaboration,
)


URL = f"/scanmeet/arsip/{ROOM}.zip"
INDEX = "/scanmeet/arsip"
ATTACHMENT = b"%PDF-1.4\n% synthetic file\n%%EOF\n"


@pytest.fixture
def archived(browser, monkeypatch):
    app, client, db, sign_in = enable_collaboration(browser, admitted=True)
    app.config["SCANMEET_ARCHIVE_RETENTION_ENABLED"] = True
    monkeypatch.setattr(archives, "get_supabase", lambda: db)
    ended = datetime.now(timezone.utc) - timedelta(days=30, hours=1)
    started = ended - timedelta(minutes=20)
    room = db.rows["scanmeet_class_rooms"][0]
    room.update(status="ended", retention_managed=True, retention_purged_at=None,
                started_at=started.isoformat(), ended_at=ended.isoformat(), title="Rapat Guru")
    db.rows["scanmeet_room_retention_notices"] = [
        {"room_id": ROOM, "user_id": HOST, "deadline_at": (ended + timedelta(days=31)).isoformat()},
    ]
    db.rows["scanmeet_room_activity"] = [
        dict(room_id=ROOM, id="message", kind="message", author_name="   =should-not-run",
             created_at=started.isoformat(), message="=1+1"),
        dict(room_id=ROOM, id="file", kind="file", filename="Materi.pdf", media_type="application/pdf",
             size_bytes=len(ATTACHMENT), created_at=started.isoformat(), content="\\x"+ATTACHMENT.hex()),
    ]
    db.rows["scanmeet_whiteboards"] = [dict(room_id=ROOM, result_strokes=[
        dict(tool="pen",color="#173762",width=4,points=[[10,10],[60,60]])
    ])]
    db.rows["scanmeet_room_attendance"] = [
        {"room_id":ROOM, "id":"first","participant_sid":"s1","user_id":HOST,
         "event_type":"participant_joined","happened_at":started.isoformat()},
        {"room_id":ROOM, "id":"last","participant_sid":"s1","user_id":HOST,
         "event_type":"participant_left","happened_at":ended.isoformat()},
    ]
    return app, client, db, sign_in


def test_managed_room_host_gets_complete_private_zip_and_early_notice(archived):
    _, client, db, sign_in = archived
    sign_in(HOST)
    index = client.get(INDEX)
    assert index.status_code == 200 and b"data-sm-archive-warning" in index.data
    assert URL.encode() in index.data
    assert b"data-sm-retention-badge" in client.get("/scanmeet/rooms").data
    result = client.get(URL)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "private, no-store"
    assert result.headers["Surrogate-Control"] == "no-store"
    assert "ScanMeet_Arsip_Rapat-Guru_" in result.headers["Content-Disposition"]
    assert not result.headers.get("ETag")
    with ZipFile(BytesIO(result.data)) as z:
        assert z.testzip() is None
        assert set(z.namelist()) == {
            "Chat/001-Chat-Rapat.csv","File-Rapat/002-Materi.pdf","Whiteboard/003-Whiteboard.pdf",
            "Kehadiran/004-Kehadiran.xlsx","Kehadiran/005-Kehadiran.pdf","DAFTAR-ISI.csv",
        }
        assert b"'   =should-not-run" in z.read("Chat/001-Chat-Rapat.csv")
        assert b"'=1+1" in z.read("Chat/001-Chat-Rapat.csv")
        assert z.read("File-Rapat/002-Materi.pdf") == ATTACHMENT
        assert z.read("Kehadiran/004-Kehadiran.xlsx").startswith(b"PK")
        assert z.read("Whiteboard/003-Whiteboard.pdf").startswith(b"%PDF-")
    assert not any("archive" in table for table in db.rows)  # No new stored archive.


def test_participant_does_not_read_attendance_and_other_roles_are_denied(archived):
    _, client, db, sign_in = archived
    sign_in(PUPIL)
    assert b"data-sm-retention-badge" not in client.get("/scanmeet/rooms").data
    assert b"data-sm-archive-warning" not in client.get(INDEX).data
    db.calls.clear()
    part = client.get(URL)
    assert part.status_code == 200
    assert "scanmeet_room_attendance" not in db.calls
    with ZipFile(BytesIO(part.data)) as z:
        assert not any(name.startswith("Kehadiran/") for name in z.namelist())
    for role in [ADMIN, VISITOR]:
        sign_in(role)
        assert URL.encode() not in client.get(INDEX).data
        assert client.get(URL).status_code == 404


@pytest.mark.parametrize("change", [
    {"retention_managed": False}, {"status":"active"},
    {"ended_at":(datetime.now(timezone.utc)-timedelta(days=31,hours=1)).isoformat(),
     "started_at":(datetime.now(timezone.utc)-timedelta(days=31,hours=2)).isoformat()},
    {"ended_at":"2026-10-01T15:30:00"}, {"retention_purged_at":"2026-10-01T15:30:00Z"},
])
def test_denies_legacy_active_invalid_expired_and_purged_rooms_without_reading_sources(archived, change):
    _, client, db, sign_in = archived
    sign_in(HOST)
    db.rows["scanmeet_class_rooms"][0].update(change)
    db.calls.clear()
    assert client.get(URL).status_code == 404
    assert "scanmeet_room_activity" not in db.calls
    assert URL.encode() not in client.get(INDEX).data


def test_disabling_flag_closes_both_ends_and_does_not_touch_database(archived):
    app, client, db, sign_in = archived
    app.config["SCANMEET_ARCHIVE_RETENTION_ENABLED"] = "0"
    sign_in(HOST)
    db.calls.clear()
    assert client.get(INDEX).status_code == 404
    assert client.get(URL).status_code == 404
    assert not db.calls


def test_missing_source_or_revocation_cannot_send_a_partial_archive(archived, monkeypatch):
    _, client, db, sign_in = archived
    sign_in(HOST)
    file_item = db.rows["scanmeet_room_activity"][1]
    file_item["content"] = "\\x00"
    result = client.get(URL)
    assert result.status_code == 503 and not result.data.startswith(b"PK")
    file_item["content"] = "\\x"+ATTACHMENT.hex()
    sign_in(PUPIL)
    original = archives._source_entries
    def revoke(*args):
        yield from original(*args)
        db.rows["scanmeet_class_lobby"][0]["status"] = "denied"
    monkeypatch.setattr(archives, "_source_entries", revoke)
    revoked = client.get(URL)
    assert revoked.status_code == 404 and not revoked.data.startswith(b"PK")
