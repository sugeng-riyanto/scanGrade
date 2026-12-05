"""Aggregate provider-confirmed connections and prepare private attendance reports."""
from collections import defaultdict
from datetime import timedelta, timezone
from html import escape
from io import BytesIO

from app.utils.exam_window import parse_dt

TABLE = "scanmeet_room_attendance"
RETENTION_DAYS = 30
REPORT_WINDOW = timedelta(days=RETENTION_DAYS)
WIB = timezone(timedelta(hours=7))
TYPES = {"participant_joined", "participant_left", "room_finished"}
HEADERS = ("Peserta", "Status", "Masuk awal (WIB)", "Keluar terakhir (WIB)",
           "Menit terkonfirmasi", "Jumlah koneksi")
NOTE = ("Sumber: koneksi media ScanMeet, bukan daftar ruang tunggu. Durasi hanya menghitung koneksi "
        "yang terkonfirmasi. Data yang tidak lengkap ditandai dan bukan bukti ketidakhadiran.")


def derive_attendance(events, names):
    """Pair a provider's join/leave by connection SID, without inventing missing times."""
    events_by_user = defaultdict(lambda: defaultdict(list))
    end = None
    for row in events:
        when = parse_dt(row.get("happened_at"))
        if when is None:
            continue
        if row["event_type"] == "room_finished":
            end = when if end is None else min(end, when)
        elif row.get("user_id") and row.get("participant_sid"):
            events_by_user[row["user_id"]][row["participant_sid"]].append((when, row["event_type"]))
    result = []
    for who, sessions in events_by_user.items():
        spans, starts, observed_leaves = [], [], []
        incomplete = False
        for session in sessions.values():
            joined = sorted(stamp for stamp, kind in session if kind == "participant_joined")
            if not joined:
                incomplete = True
                continue
            first = joined[0]
            starts.append(first)
            leaves = sorted(stamp for stamp, kind in session if kind == "participant_left" and stamp >= first)
            if leaves:
                observed_leaves.append(leaves[0])
                spans.append((first, leaves[0]))
            elif end is not None and end >= first:
                # Room shutdown is not a confirmed individual exit. Report
                # incomplete rather than making everyone present until shutdown.
                incomplete = True
            else:
                incomplete = True
        if not starts:
            continue
        merged = []
        for start, stop in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(stop, merged[-1][1]))
            else:
                merged.append((start, stop))
        minutes = round(sum((stop - start).total_seconds() for start, stop in merged) / 60, 1)
        result.append({
            "name": names.get(who) or "Peserta", "status": "Parsial" if incomplete else "Terkonfirmasi",
            "first": min(starts), "last": max(observed_leaves) if observed_leaves else None,
            "minutes": minutes if merged else None, "connections": len(starts),
        })
    return sorted(result, key=lambda row: (row["first"], row["name"].casefold()))


def display_stamp(value):
    return value.astimezone(WIB).strftime("%d/%m/%Y %H:%M:%S") if value else "—"


def report_values(row):
    return (row["name"], row["status"], display_stamp(row["first"]), display_stamp(row["last"]),
            row["minutes"], row["connections"])


def export_xlsx(title, rows):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    out = BytesIO()
    wb = Workbook()
    ws = wb.active
    ws.title = "Kehadiran"
    ws.merge_cells("A1:F1")
    ws["A1"] = "ScanMeet | Pelacak kehadiran"
    ws["A1"].font = Font(bold=True, size=17, color="173762")
    ws.merge_cells("A2:F2")
    ws["A2"] = title
    ws["A2"].data_type = "s"
    ws.append(HEADERS)
    for cell in ws[3]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2456A6")
    for line in rows:
        ws.append(report_values(line))
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"  # no spreadsheet formulas from names
    ws.freeze_panes = "C4"
    ws.auto_filter.ref = f"A3:F{max(3, ws.max_row)}"
    for i, width in enumerate((35, 19, 25, 25, 22, 18), 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws2 = wb.create_sheet("Catatan")
    ws2["A1"] = NOTE
    ws2["A1"].alignment = Alignment(wrap_text=True)
    ws2.column_dimensions["A"].width = 95
    ws2.row_dimensions[1].height = 45
    wb.save(out)
    out.seek(0)
    return out


def export_pdf(title, rows):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    out = BytesIO()
    styles = getSampleStyleSheet()
    story = [
        Paragraph("ScanMeet | Pelacak kehadiran", styles["Title"]),
        Paragraph(escape(title), styles["Heading2"]),
        Paragraph(escape(NOTE), styles["Normal"]), Spacer(1, 12),
    ]
    table_rows = [list(HEADERS)]
    for row in rows:
        name, status, start, stop, minutes, count = report_values(row)
        table_rows.append([Paragraph(escape(name), styles["Normal"]), status, start,
                           stop, "—" if minutes is None else str(minutes), str(count)])
    if not rows:
        story.append(Paragraph("Belum ada koneksi yang terkonfirmasi.", styles["Normal"]))
    else:
        table = Table(table_rows, colWidths=(164, 100, 126, 126, 119, 110), repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2456A6")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#EEF4FC"), colors.white]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        story.append(table)
    SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=30, rightMargin=30,
                      topMargin=26, bottomMargin=26).build(story)
    out.seek(0)
    return out
