from datetime import datetime, timedelta, timezone

from openpyxl import load_workbook

from app.services import scanmeet_attendance as attend

WHEN = datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)


def ev(user, sid, typ, minutes):
    return dict(user_id=user, participant_sid=sid, event_type=typ,
                happened_at=(WHEN + timedelta(minutes=minutes)).isoformat())


def test_tracker_pairs_connection_ids_and_never_infers_lobby_presence():
    rows = attend.derive_attendance([
        ev("teacher", "PA_1", "participant_joined", 0),
        ev("teacher", "PA_1", "participant_left", 10),
        ev("teacher", "PA_2", "participant_joined", 9),
        ev("teacher", "PA_2", "participant_left", 17),
        ev("pupil", "PA_3", "participant_joined", 1),
        ev(None, None, "room_finished", 20),
        ev("unknown", "PA_4", "participant_left", 20),
    ], {"teacher": "Guru A", "pupil": "Peserta B", "lobby-only": "not counted"})
    teacher, pupil = rows
    assert teacher["name"] == "Guru A" and teacher["connections"] == 2
    assert teacher["minutes"] == 17 and teacher["status"] == "Terkonfirmasi"
    assert pupil["name"] == "Peserta B" and pupil["last"] is None
    assert pupil["minutes"] is None and pupil["status"] == "Parsial"


def test_xlsx_and_pdf_render_and_names_cannot_create_spreadsheet_formulas():
    rows = attend.derive_attendance([
        ev("teacher", "PA_1", "participant_joined", 0),
        ev("teacher", "PA_1", "participant_left", 16),
    ], {"teacher": "=test"})
    wb = load_workbook(attend.export_xlsx("=not a formula", rows))
    sheet = wb["Kehadiran"]
    assert sheet["A2"].data_type == "s" and sheet["A4"].data_type == "s"
    assert sheet["A4"].value == "=test" and sheet["E4"].value == 16
    assert sheet["C4"].value == "04/12/2026 07:00:00"
    assert attend.export_pdf("Rapat & <Contoh>", rows).read().startswith(b"%PDF-")
    assert attend.export_pdf("Rapat kosong", []).read().startswith(b"%PDF-")


def test_charts_count_overlapping_connections_once_and_never_impute_open_time():
    events = [
        ev("a", "1", "participant_joined", 0), ev("a", "1", "participant_left", 9),
        ev("a", "2", "participant_joined", 6), ev("a", "2", "participant_left", 13),
        ev("b", "3", "participant_joined", 4), ev("b", "3", "participant_left", 12),
        ev("c", "4", "participant_joined", 5), ev(None, None, "room_finished", 18),
    ]
    rows = attend.derive_attendance(events, {"a": "Guru", "b": "Murid", "c": "Parsial"})
    room = {"started_at": WHEN, "ended_at": WHEN + timedelta(minutes=18), "status": "ended"}
    visuals = attend.report_visuals(rows, room)
    assert visuals["participants"] == 3 and visuals["peak"] == 2
    assert visuals["partial"] == 1 and visuals["unclosed"] is None
    assert rows[0]["minutes"] == 13 and len(visuals["timeline"][0]["segments"]) == 1
    assert visuals["timeline"][-1]["segments"] == []
    assert all(bin["count"] <= 2 for bin in visuals["bins"])


def test_unclosed_connection_is_not_confirmed_presence_and_missing_window_is_safe():
    rows = attend.derive_attendance([ev("p", "1", "participant_joined", 1)], {})
    end = WHEN + timedelta(minutes=15)
    room = {"started_at": WHEN, "expires_at": end, "status": "active"}
    visuals = attend.report_visuals(rows, room, now=WHEN+timedelta(minutes=5))
    assert visuals["unclosed"] == 1 and visuals["peak"] is None and not visuals["bins"]
    assert rows[0]["minutes"] is None
    assert attend.report_visuals(rows, {})["timeline"] == []


def test_export_charts_and_timeline_keep_formula_like_names_as_text():
    rows = attend.derive_attendance([
        ev("p", "PA_X", "participant_joined", 2), ev("p", "PA_X", "participant_left", 8),
    ], {"p": "=test"})
    view = attend.report_visuals(rows, {"started_at": WHEN, "ended_at": WHEN + timedelta(minutes=10), "status": "ended"})
    wb = load_workbook(attend.export_xlsx("Kelas", rows, visuals=view))
    assert wb["Linimasa"]["A2"].data_type == "s" and wb["Linimasa"]["A2"].value == "=test"
    assert wb["Linimasa"]["D2"].value == 6
    assert len(wb["Grafik koneksi"]._charts) == 1
    assert attend.export_pdf("Rapat & Kelas", rows, visuals=view).read().startswith(b"%PDF-")
