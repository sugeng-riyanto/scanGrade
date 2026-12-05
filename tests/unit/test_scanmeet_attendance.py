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


def test_large_school_exports_all_300_attendees_across_pages():
    import fitz

    count = 300
    names = {f"person-{i}": f"Synthetic Attendee {i:03d}" for i in range(1, count+1)}
    events = [ev(user, f"PA_{i}", typ, minute)
              for i, user in enumerate(names, 1)
              for typ, minute in (("participant_joined", 0), ("participant_left", 15))]
    rows = attend.derive_attendance(events, names)
    assert len(rows) == count
    sheet = load_workbook(attend.export_xlsx("Synthetic school event", rows))["Kehadiran"]
    assert {row[0] for row in sheet.iter_rows(min_row=4, values_only=True)} == set(names.values())
    assert all(row[4] == 15 for row in sheet.iter_rows(min_row=4, values_only=True))
    with fitz.open(stream=attend.export_pdf("Synthetic school event", rows).read(), filetype="pdf") as pdf:
        assert len(pdf) > 1
        text = "\n".join(page.get_text() for page in pdf)
    assert all(name in text for name in names.values())
