from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

import pytest

from app.services import scanmeet_archive_zip as archive, scanmeet_retention_policy as retention


ENDED = datetime(2026, 12, 4, 13, tzinfo=timezone.utc)


def item(kind, name, data=b"synthetic", school="school1", room="room1", allowed=True):
    return archive.Entry(room, school, kind, name, allowed, lambda: data)


def build(items, *, role="host", day=30, authorized=True, same_school=True):
    return archive.build_archive(
        decision=retention.plan(managed=True, ended_at=ENDED, now=ENDED + timedelta(days=day)),
        room_id="room1", school_id="school1", room_role=role, room_title="Rapat Guru",
        ended_at=ENDED, same_school=same_school, authorized=authorized, entries=items,
    )


ITEMS = [
    item("chat", "Chat.csv"),
    item("shared_files", "Materi.pdf"),
    item("shared_files", "Materi.pdf"),
    item("whiteboard_results", "Whiteboard.pdf"),
    item("attendance", "Daftar Hadir.xlsx"),
    item("attendance", "Daftar Hadir.pdf"),
]


def test_host_gets_one_named_zip_with_unique_entries_and_complete_index():
    result = build(ITEMS)
    assert result.filename == "ScanMeet_Arsip_Rapat-Guru_2026-12-04_2000-WIB.zip"
    with ZipFile(result.data) as z:
        assert z.testzip() is None
        assert set(z.namelist()) == {
            "DAFTAR-ISI.csv", "Chat/001-Chat.csv", "File-Rapat/002-Materi.pdf",
            "File-Rapat/003-Materi.pdf", "Whiteboard/004-Whiteboard.pdf",
            "Kehadiran/005-Daftar-Hadir.xlsx", "Kehadiran/006-Daftar-Hadir.pdf",
        }
        rows = z.read("DAFTAR-ISI.csv").decode("utf-8-sig").splitlines()
        assert len(rows) == 7
        assert all(member in "\n".join(rows) for member in z.namelist() if member != "DAFTAR-ISI.csv")


def test_participant_archive_omits_attendance_and_unapproved_entries_even_as_metadata():
    with ZipFile(build(ITEMS+[item("shared_files", "Rahasia.pdf", allowed=False)], role="participant").data) as z:
        assert len(z.namelist()) == 5
        assert not any("Kehadiran" in key or "Rahasia" in key for key in z.namelist())
        assert b"Kehadiran" not in z.read("DAFTAR-ISI.csv") and b"Rahasia" not in z.read("DAFTAR-ISI.csv")


def test_expiry_admin_and_cross_school_cannot_read_any_source():
    def never_iterate():
        pytest.fail("must deny before iterating archive data")
        yield
    for kwargs in (dict(day=31), dict(role="super_admin"), dict(same_school=False), dict(authorized=False)):
        with pytest.raises(PermissionError):
            build(never_iterate(), **kwargs)
    with pytest.raises(PermissionError):
        build(ITEMS+[item("shared_files", "Outside.pdf", school="school2")])


def test_archive_failure_never_returns_a_partial_zip(monkeypatch):
    with pytest.raises(ValueError):
        build(ITEMS+[item("shared_files", "../outside.pdf")])
    with pytest.raises(ValueError):
        build([item("shared_files", "Missing.pdf", data=b"")])
    monkeypatch.setattr(archive, "MAX_TOTAL_BYTES", 10)
    with pytest.raises(ValueError):
        build(ITEMS)
