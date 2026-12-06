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
    for row in events:
        when = parse_dt(row.get("happened_at"))
        if when is None:
            continue
        if row["event_type"] in ("participant_joined", "participant_left") and row.get("user_id") and row.get("participant_sid"):
            events_by_user[row["user_id"]][row["participant_sid"]].append((when, row["event_type"]))
    result = []
    for who, sessions in events_by_user.items():
        spans, starts, observed_leaves = [], [], []
        incomplete = False
        pending = False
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
            else:
                # Never convert room shutdown or a missing leave into an exit.
                incomplete = pending = True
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
            "spans": tuple(merged), "pending": pending,
        })
    return sorted(result, key=lambda row: (row["first"], row["name"].casefold()))


def report_visuals(rows, room, *, now=None):
    """Summarize confirmed spans, never extrapolating an open connection.

    Per-user spans are already merged. Half-open intervals prevent a reconnect or
    a simultaneous leave/join from double-counting a participant in the peak.
    Percentages are display geometry, not a grade or a percentage of attention.
    """
    from datetime import datetime

    clock = now or datetime.now(timezone.utc)
    start = parse_dt(room.get("started_at"))
    cutoff = parse_dt(room.get("ended_at"))
    active = room.get("status") == "active" and cutoff is None
    if active:
        limit = parse_dt(room.get("expires_at"))
        if limit and limit <= clock:
            active = False
        cutoff = min(clock, limit) if limit else clock
    if cutoff is None and room.get("status") in ("ending", "ended"):
        # If the room end has not been saved, do not infer presence beyond the
        # latest observed exit. The rows still retain their partial evidence.
        exits = [row["last"] for row in rows if row.get("last")]
        cutoff = max(exits, default=None)
    result = {
        "participants": len(rows),
        "partial": sum(row.get("status") == "Parsial" for row in rows),
        "unclosed": sum(bool(row.get("pending")) for row in rows) if active else None,
        "peak": None, "timeline": [], "bins": [], "start": start, "end": cutoff,
    }
    if not start or not cutoff or cutoff <= start:
        return result

    span_seconds = (cutoff - start).total_seconds()
    changes = defaultdict(int)
    for row in rows:
        clipped = [(max(a, start), min(b, cutoff)) for a, b in row.get("spans", ())]
        positions = []
        for a, b in clipped:
            if b <= a:
                continue
            positions.append({
                "from": a, "to": b,
                "left": round(100 * (a - start).total_seconds() / span_seconds, 3),
                "width": round(100 * (b - a).total_seconds() / span_seconds, 3),
            })
            changes[a] += 1
            changes[b] -= 1
        result["timeline"].append({"row": row, "segments": positions})
    if not changes:
        return result

    # Build the simultaneous-presence line only from validated join+leave pairs.
    count = 0
    intervals = []
    points = sorted(changes)
    for i, at in enumerate(points[:-1]):
        count += changes[at]
        intervals.append((at, points[i+1], count))
    peak = max(value for _a, _b, value in intervals)
    result["peak"] = peak
    from math import ceil

    # Prefer five-minute intervals; expand in five-minute increments for a
    # long meeting so the final interval does not shift earlier time labels.
    step = timedelta(minutes=5 * max(1, ceil(span_seconds / (12 * 300))))
    a = start
    while a < cutoff:
        b = min(a + step, cutoff)
        value = max((n for left, right, n in intervals if left < b and right > a), default=0)
        result["bins"].append({
            "start": a, "end": b, "count": value, "percent": round(100 * value / peak, 2),
        })
        a = b
    return result


def display_stamp(value):
    return value.astimezone(WIB).strftime("%d/%m/%Y %H:%M:%S") if value else "—"


def report_values(row):
    return (row["name"], row["status"], display_stamp(row["first"]), display_stamp(row["last"]),
            row["minutes"], row["connections"])


def export_xlsx(title, rows, *, visuals=None):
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
    if visuals and visuals.get("timeline"):
        timeline = wb.create_sheet("Linimasa")
        timeline.append(("Peserta", "Awal interval (WIB)", "Akhir interval (WIB)", "Menit"))
        for line in visuals["timeline"]:
            for segment in line["segments"]:
                start, stop = segment["from"], segment["to"]
                timeline.append((line["row"]["name"], display_stamp(start), display_stamp(stop),
                                 round((stop - start).total_seconds() / 60, 1)))
                timeline.cell(timeline.max_row, 1).data_type = "s"
        timeline.freeze_panes = "B2"
        timeline.auto_filter.ref = f"A1:D{timeline.max_row}"
        for idx, width in enumerate((36, 26, 26, 16), 1):
            timeline.column_dimensions[get_column_letter(idx)].width = width
    if visuals and visuals.get("bins"):
        from openpyxl.chart import BarChart, Reference

        graph = wb.create_sheet("Grafik koneksi")
        graph.append(("Mulai (WIB)", "Puncak terkonfirmasi", "Akhir (WIB)"))
        for slot in visuals["bins"]:
            graph.append((display_stamp(slot["start"]), slot["count"], display_stamp(slot["end"])))
        graph.column_dimensions["A"].width = 24
        graph.column_dimensions["B"].width = 24
        graph.column_dimensions["C"].width = 24
        bars = BarChart()
        bars.title = "Koneksi terkonfirmasi per rentang"
        bars.y_axis.title = "Jumlah peserta"
        bars.add_data(Reference(graph, min_col=2, min_row=1, max_row=graph.max_row), titles_from_data=True)
        bars.set_categories(Reference(graph, min_col=1, min_row=2, max_row=graph.max_row))
        graph.add_chart(bars, "E2")
    wb.save(out)
    out.seek(0)
    return out


def export_pdf(title, rows, *, visuals=None):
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
    if visuals and visuals.get("bins"):
        chart_rows = [["Rentang (WIB)", "Puncak terkonfirmasi", "Grafik"]]
        from reportlab.graphics.shapes import Drawing, Rect

        for slot in visuals["bins"]:
            bar = Drawing(280, 12)
            if slot["count"]:
                bar.add(Rect(0, 1, slot["percent"] * 2.6, 9,
                             strokeColor=None, fillColor=colors.HexColor("#2563EB")))
            chart_rows.append([f"{display_stamp(slot['start'])} – {display_stamp(slot['end'])}",
                               str(slot["count"]), bar])
        story.extend((Spacer(1, 14), Paragraph("Puncak koneksi per rentang", styles["Heading2"]),
                      Table(chart_rows, colWidths=(315, 125, 290), repeatRows=1)))
    if visuals and any(line["segments"] for line in visuals.get("timeline", [])):
        timeline_rows = [["Peserta", "Awal interval (WIB)", "Akhir interval (WIB)"]]
        for line in visuals["timeline"]:
            for segment in line["segments"]:
                timeline_rows.append([Paragraph(escape(line["row"]["name"]), styles["Normal"]),
                                      display_stamp(segment["from"]), display_stamp(segment["to"])])
        story.extend((Spacer(1, 14), Paragraph("Linimasa koneksi terkonfirmasi", styles["Heading2"]),
                      Table(timeline_rows, colWidths=(270, 220, 220), repeatRows=1)))
    SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=30, rightMargin=30,
                      topMargin=26, bottomMargin=26).build(story)
    out.seek(0)
    return out
