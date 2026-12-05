"""Small public attendance downloads. No room, profile or private report inputs."""
from io import BytesIO
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

LANGUAGES = {
    "en": {
        "title": "Public attendance summary",
        "description": "Participants recorded as connected at least once; a range, not an exact count.",
        "participants": "participants",
        "sheet": "Public summary",
        "min": "Minimum in range",
        "max": "Maximum in range",
        "created": "Public link created",
        "copy_now": "Copy it now. The full link is shown only when created; generating another link disables this one.",
        "link": "Summary link",
        "copy": "Copy link",
        "back": "Back to the private report",
        "not_ready": "The summary cannot be shared yet",
        "too_few": "Fewer than 5 participants were recorded as connected. No new link was created. The full report stays private.",
        "heading": "Meeting attendance",
        "loading": "Checking the link…",
        "no_js": "Enable JavaScript to open this summary.",
        "xlsx": "Download XLSX",
        "pdf": "Download PDF",
        "languages": "Summary language",
    },
    "id": {
        "title": "Ringkasan kehadiran publik",
        "description": "Peserta tercatat tersambung setidaknya sekali; kisaran, bukan jumlah pasti.",
        "participants": "peserta",
        "sheet": "Ringkasan publik",
        "min": "Kisaran minimum",
        "max": "Kisaran maksimum",
        "created": "Tautan publik dibuat",
        "copy_now": "Salin sekarang. Tautan lengkap hanya ditampilkan saat dibuat; membuat ulang menonaktifkan tautan ini.",
        "link": "Tautan ringkasan",
        "copy": "Salin tautan",
        "back": "Kembali ke laporan privat",
        "not_ready": "Ringkasan belum bisa dibagikan",
        "too_few": "Jumlah peserta yang tercatat tersambung kurang dari 5. Tidak ada tautan baru yang dibuat. Laporan lengkap tetap privat.",
        "heading": "Kehadiran rapat",
        "loading": "Memeriksa tautan…",
        "no_js": "Aktifkan JavaScript untuk membuka ringkasan ini.",
        "xlsx": "Unduh XLSX",
        "pdf": "Unduh PDF",
        "languages": "Bahasa ringkasan",
    },
}
MINIMUM = 5
MAXIMUM = 4000


def valid_floor(floor):
    return type(floor) is int and MINIMUM <= floor <= MAXIMUM and floor % 5 == 0


def download(kind, floor, lang="en"):
    copy = LANGUAGES[lang]
    title, description = copy["title"], copy["description"]
    if not valid_floor(floor):
        raise ValueError("Invalid public attendance bucket")
    if kind == "pdf":
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen.canvas import Canvas

        out = BytesIO()
        pdf = Canvas(out, pagesize=A4, invariant=1)
        pdf.setTitle(title)
        pdf.setAuthor("ScanMeet")
        pdf.setFont("Helvetica-Bold", 21)
        pdf.drawString(44, 760, title)
        pdf.setFont("Helvetica-Bold", 25)
        pdf.drawString(44, 715, f"{floor}–{floor + 4} {copy['participants']}")
        pdf.setFont("Helvetica", 11)
        pdf.drawString(44, 686, description)
        pdf.save()
        out.seek(0)
        return out
    if kind == "xlsx":
        # Tiny deterministic Open XML workbook: no room metadata, relationships
        # to external sources, formulas, timestamps or temporary files.
        out = BytesIO()
        main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rels = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        package = "http://schemas.openxmlformats.org/package/2006"
        content = "application/vnd.openxmlformats-officedocument.spreadsheetml"
        files = {
            "[Content_Types].xml": (
                f'<Types xmlns="{package}/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                f'<Override PartName="/xl/workbook.xml" ContentType="{content}.sheet.main+xml"/>'
                f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{content}.worksheet+xml"/>'
                '</Types>'
            ),
            "_rels/.rels": (
                f'<Relationships xmlns="{package}/relationships">'
                f'<Relationship Id="rId1" Type="{rels}/officeDocument" Target="xl/workbook.xml"/>'
                '</Relationships>'
            ),
            "xl/workbook.xml": (
                f'<workbook xmlns="{main}" xmlns:r="{rels}"><sheets>'
                f'<sheet name="{copy["sheet"]}" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ),
            "xl/_rels/workbook.xml.rels": (
                f'<Relationships xmlns="{package}/relationships">'
                f'<Relationship Id="rId1" Type="{rels}/worksheet" Target="worksheets/sheet1.xml"/>'
                '</Relationships>'
            ),
            "xl/worksheets/sheet1.xml": (
                f'<worksheet xmlns="{main}"><cols><col min="1" max="1" width="61" customWidth="1"/>'
                '<col min="2" max="2" width="27" customWidth="1"/></cols><sheetData>'
                f'<row r="1"><c r="A1" t="inlineStr"><is><t>{title}</t></is></c></row>'
                f'<row r="2"><c r="A2" t="inlineStr"><is><t>{copy["min"]}</t></is></c>'
                f'<c r="B2" t="inlineStr"><is><t>{copy["max"]}</t></is></c></row>'
                f'<row r="3"><c r="A3"><v>{floor}</v></c><c r="B3"><v>{floor + 4}</v></c></row>'
                f'<row r="4"><c r="A4" t="inlineStr"><is><t>{description}</t></is></c></row>'
                '</sheetData></worksheet>'
            ),
        }
        with ZipFile(out, "w", compression=ZIP_DEFLATED) as result:
            for name, xml in files.items():
                result.writestr(ZipInfo(name), xml.encode("utf-8"), compress_type=ZIP_DEFLATED)
        out.seek(0)
        return out
    raise ValueError("Invalid download format")
