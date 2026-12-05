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


COLORS = dict(ink="142539", blue="184779", teal="075D58", pale="EBF4FA",
              line="BCD0DF", muted="374F64", amber="744B07", caution="FFF3D8")
MISSING = "—"
DEFINITIONS = (
    ("Peserta tercatat", "Akun dengan sedikitnya satu koneksi masuk yang tercatat; bukan jumlah undangan."),
    ("Terkonfirmasi", "Semua rangkaian koneksi yang tercatat memiliki waktu masuk dan keluar yang dapat dipasangkan."),
    ("Parsial", "Ada data masuk atau keluar yang tidak lengkap. Ini bukan bukti bahwa peserta tidak hadir."),
    ("Puncak serentak", "Jumlah peserta bersamaan tertinggi dari interval masuk–keluar yang terkonfirmasi."),
    ("Menit terkonfirmasi", "Jumlah durasi dari interval yang terkonfirmasi; interval bertumpuk dihitung sekali."),
    ("Linimasa", "Hanya interval yang terkonfirmasi. Tidak menjangkau koneksi yang belum punya waktu keluar."),
    ("Tanda —", "Waktu atau durasi tidak diketahui; tanda ini bukan angka nol."),
)


def _metrics(rows, visuals):
    visuals = visuals or {}
    partial = sum(row["status"] == "Parsial" for row in rows)
    result = [("Peserta tercatat", len(rows)), ("Terkonfirmasi", len(rows) - partial),
              ("Parsial", partial), ("Puncak serentak", visuals.get("peak"))]
    if visuals.get("unclosed") is not None:
        result.append(("Keluar belum tercatat", visuals["unclosed"]))
    return result


def _window_text(visuals):
    visuals = visuals or {}
    start, stop = visuals.get("start"), visuals.get("end")
    return (f"Jendela laporan (WIB): {display_stamp(start)} – {display_stamp(stop)}"
            if start or stop else "Jendela laporan (WIB): belum tercatat")


def _timeline(visuals):
    return [(line["row"]["name"], segment["from"], segment["to"])
            for line in (visuals or {}).get("timeline", ()) for segment in line["segments"]]


def export_xlsx(title, rows, *, visuals=None):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    out = BytesIO()
    wb = Workbook()
    ws = wb.active
    ws.title = "Kehadiran"

    def fill(color):
        return PatternFill("solid", fgColor=COLORS[color])

    def text_cell(cell, value):
        # User-controlled names and titles remain text, whatever their first character.
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", str(value))
        cell.data_type = "s"

    def merged(sheet, row, cols, value, *, dark=False, size=12):
        sheet.merge_cells(start_row=row, end_row=row, start_column=1, end_column=cols)
        cell = sheet.cell(row, 1)
        text_cell(cell, value)
        cell.font = Font(name="Calibri", bold=True, size=size, color="FFFFFF" if dark else COLORS["ink"])
        cell.fill = fill("blue" if dark else "pale")
        cell.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
        sheet.row_dimensions[row].height = 28 if dark else 38

    def setup(sheet, widths, *, headers=None, freeze=None):
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.sheet_properties.outlinePr.summaryBelow = True
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.print_options.horizontalCentered = True
        sheet.oddFooter.left.text = "ScanMeet | Laporan privat"
        sheet.oddFooter.right.text = "Halaman &P / &N"
        for index, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        if headers:
            sheet.print_title_rows = f"1:{headers}"
        if freeze:
            sheet.freeze_panes = freeze

    def header(sheet, row):
        for cell in sheet[row]:
            cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
            cell.fill = fill("blue")
            cell.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
        sheet.row_dimensions[row].height = 30

    def data(sheet, values, rowno, *, partial=False):
        for i, value in enumerate(values, 1):
            cell = sheet.cell(rowno, i)
            if isinstance(value, str):
                text_cell(cell, value)
            else:
                cell.value = value
            cell.font = Font(name="Calibri", color=COLORS["ink"], size=11)
            cell.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
            if rowno % 2 == 0:
                cell.fill = fill("pale")
            if partial and i == 2:
                cell.fill = fill("caution")
                cell.font = Font(name="Calibri", bold=True, color=COLORS["amber"])
            cell.border = Border(bottom=Side(style="hair", color=COLORS["line"]))
        sheet.row_dimensions[rowno].height = 24

    merged(ws, 1, 6, "SCANMEET  |  Laporan kehadiran", dark=True, size=17)
    merged(ws, 2, 6, title)
    ws.append(HEADERS)
    header(ws, 3)
    for i, line in enumerate(rows, 4):
        data(ws, report_values(line), i, partial=line["status"] == "Parsial")
        ws.cell(i, 5).number_format = "0.0"
    setup(ws, (37, 22, 24, 27, 24, 18), headers=3, freeze="C4")
    ws.auto_filter.ref = f"A3:F{max(3, ws.max_row)}"
    ws.sheet_properties.tabColor = COLORS["blue"]

    summary = wb.create_sheet("Ringkasan")
    merged(summary, 1, 3, "SCANMEET  |  Ringkasan kehadiran", dark=True, size=17)
    merged(summary, 2, 3, title)
    merged(summary, 3, 3, _window_text(visuals))
    summary.append(("Indikator", "Jumlah", "Cara membaca"))
    header(summary, 4)
    meanings = dict(DEFINITIONS)
    meanings["Keluar belum tercatat"] = "Peserta dengan koneksi yang belum punya waktu keluar saat rapat berlangsung."
    for i, (name, value) in enumerate(_metrics(rows, visuals), 5):
        data(summary, (name, MISSING if value is None else value, meanings[name]), i)
        summary.cell(i, 2).font = Font(name="Calibri", size=16, bold=True, color=COLORS["teal"])
        summary.row_dimensions[i].height = 33
    merged(summary, summary.max_row + 1, 3, NOTE)
    setup(summary, (34, 16, 67), freeze="A5")
    summary.sheet_properties.tabColor = COLORS["teal"]

    notes = wb.create_sheet("Catatan")
    merged(notes, 1, 2, "SCANMEET  |  Panduan membaca data", dark=True, size=16)
    merged(notes, 2, 2, NOTE)
    notes.append(("Istilah", "Definisi"))
    header(notes, 3)
    for i, line in enumerate(DEFINITIONS, 4):
        data(notes, line, i)
        notes.row_dimensions[i].height = 32
    setup(notes, (32, 86), headers=3, freeze="A4")

    timeline_rows = _timeline(visuals)
    if timeline_rows:
        timeline = wb.create_sheet("Linimasa")
        timeline.append(("Peserta", "Awal interval (WIB)", "Akhir interval (WIB)", "Menit"))
        header(timeline, 1)
        for i, (name, start, stop) in enumerate(timeline_rows, 2):
            data(timeline, (name, display_stamp(start), display_stamp(stop),
                           round((stop - start).total_seconds() / 60, 1)), i)
            timeline.cell(i, 4).number_format = "0.0"
        setup(timeline, (37, 26, 26, 16), headers=1, freeze="B2")
        timeline.auto_filter.ref = f"A1:D{timeline.max_row}"

    bins = (visuals or {}).get("bins")
    if bins:
        graph = wb.create_sheet("Grafik koneksi")
        graph.append(("Awal (WIB)", "Puncak terkonfirmasi", "Akhir (WIB)"))
        header(graph, 1)
        for i, slot in enumerate(bins, 2):
            data(graph, (display_stamp(slot["start"]), slot["count"], display_stamp(slot["end"])), i)
        setup(graph, (24, 25, 24), headers=1, freeze="A2")
        graph.auto_filter.ref = f"A1:C{graph.max_row}"
        bars = BarChart()
        bars.type = "bar"
        bars.style = 10
        bars.title = "Puncak peserta serentak per rentang (WIB)"
        bars.legend = None
        bars.x_axis.title = "Waktu mulai rentang (WIB)"
        bars.y_axis.title = "Jumlah peserta"
        bars.width, bars.height = 25, 15
        bars.add_data(Reference(graph, min_col=2, min_row=1, max_row=graph.max_row), titles_from_data=True)
        bars.set_categories(Reference(graph, min_col=1, min_row=2, max_row=graph.max_row))
        bars.series[0].graphicalProperties.solidFill = COLORS["teal"]
        graph.add_chart(bars, "E2")
        graph.sheet_properties.tabColor = COLORS["teal"]
    wb.save(out)
    out.seek(0)
    return out


def export_pdf(title, rows, *, visuals=None):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.graphics.shapes import Drawing, Rect

    def color(name):
        return colors.HexColor("#" + COLORS[name])

    def p(value, *, size=9.5, bold=False, ink="ink", next_=False):
        style = ParagraphStyle("scanmeet_export", fontName="Helvetica-Bold" if bold else "Helvetica",
                               fontSize=size, leading=size * 1.3, textColor=color(ink), keepWithNext=next_)
        return Paragraph(escape(str(value)), style)

    out = BytesIO()
    page_w, _ = landscape(A4)
    text_width = page_w - 74
    story = [p("LAPORAN PRIVAT  /  SCANMEET", size=10, bold=True, ink="teal"),
             Spacer(1, 7), p(title, size=23, bold=True), Spacer(1, 5),
             p(_window_text(visuals), ink="muted"), Spacer(1, 12)]
    values = _metrics(rows, visuals)
    cards = Table([[p(name, size=9, bold=True, ink="muted") for name, _ in values],
                   [p(MISSING if value is None else value, size=20, bold=True, ink="teal") for _, value in values]],
                  colWidths=[text_width / len(values)] * len(values))
    cards.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), color("pale")),
        ("BOX", (0, 0), (-1, -1), .65, color("line")),
        ("LINEBEFORE", (1, 0), (-1, -1), .45, color("line")),
        ("TOPPADDING", (0, 0), (-1, 0), 9), ("BOTTOMPADDING", (0, 1), (-1, 1), 9),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.extend([cards, Spacer(1, 8), p(NOTE, size=9, ink="muted")])

    def heading(text):
        story.extend([Spacer(1, 14), p(text, size=14, bold=True, next_=True), Spacer(1, 5)])

    def table(head, body, widths, partial_rows=()):
        data = [[Paragraph(escape(label), ParagraphStyle("scanmeet_col", fontName="Helvetica-Bold",
                 fontSize=9, leading=11, textColor=colors.white)) for label in head]] + body
        sheet = LongTable(data, colWidths=[text_width * ratio for ratio in widths], repeatRows=1)
        rules = [
            ("BACKGROUND", (0, 0), (-1, 0), color("blue")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, color("pale")]),
            ("LINEBELOW", (0, 0), (-1, -1), .35, color("line")),
            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]
        rules.extend(("BACKGROUND", (1, i), (1, i), color("caution")) for i in partial_rows)
        sheet.setStyle(TableStyle(rules))
        return sheet

    heading("Daftar peserta")
    if not rows:
        story.append(p("Belum ada peserta dengan koneksi masuk yang tercatat."))
    else:
        details = []
        partials = []
        for i, row in enumerate(rows, 1):
            name, status, start, stop, minutes, count = report_values(row)
            partial = status == "Parsial"
            if partial:
                partials.append(i)
            details.append([p(name), p(status, bold=True, ink="amber" if partial else "teal"),
                            p(start), p(stop), p(MISSING if minutes is None else f"{minutes:.1f}"), p(count)])
        story.append(table(HEADERS, details, (.235, .14, .175, .175, .15, .125), partials))

    bins = (visuals or {}).get("bins")
    if bins:
        heading("Puncak peserta serentak per rentang")
        chart = []
        chart_width = text_width * .33 - 14
        for slot in bins:
            bar = Drawing(chart_width, 11)
            bar.add(Rect(0, 1, chart_width, 8, strokeColor=None, fillColor=color("pale")))
            if slot["count"]:
                bar.add(Rect(0, 1, chart_width * slot["percent"] / 100, 8,
                             strokeColor=None, fillColor=color("teal")))
            chart.append([p(display_stamp(slot["start"])), p(display_stamp(slot["end"])), p(slot["count"]), bar])
        story.append(table(("Awal rentang (WIB)", "Akhir rentang (WIB)", "Puncak peserta", "Skala relatif"),
                           chart, (.24, .24, .15, .37)))

    timeline = _timeline(visuals)
    if timeline:
        heading("Linimasa koneksi terkonfirmasi")
        story.append(table(("Peserta", "Awal interval (WIB)", "Akhir interval (WIB)", "Menit"),
                           [[p(name), p(display_stamp(start)), p(display_stamp(stop)),
                             p(f"{(stop - start).total_seconds() / 60:.1f}")]
                            for name, start, stop in timeline], (.32, .25, .25, .18)))

    heading("Cara membaca data")
    story.append(table(("Istilah", "Definisi"),
                       [[p(name, bold=True), p(definition)] for name, definition in DEFINITIONS], (.24, .76)))

    def page_footer(canvas, doc):
        canvas.setStrokeColor(color("line"))
        canvas.line(31, 29, page_w - 31, 29)
        canvas.setFillColor(color("muted"))
        canvas.setFont("Helvetica", 8)
        canvas.drawString(31, 17, "ScanMeet  |  Kehadiran privat  |  Waktu Indonesia Barat")
        canvas.drawRightString(page_w - 31, 17, f"Halaman {doc.page}")

    SimpleDocTemplate(out, pagesize=landscape(A4), title="ScanMeet | Laporan kehadiran",
                      author="ScanMeet", leftMargin=31, rightMargin=31, topMargin=29, bottomMargin=42
                      ).build(story, onFirstPage=page_footer, onLaterPages=page_footer)
    out.seek(0)
    return out
