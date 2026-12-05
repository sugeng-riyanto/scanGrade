"""Small public attendance downloads. No room, profile or private report inputs."""
from io import BytesIO
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

TITLE = "Ringkasan kehadiran publik"
DESCRIPTION = "Peserta tercatat tersambung setidaknya sekali; kisaran, bukan jumlah pasti."
MINIMUM = 5
MAXIMUM = 4000


def valid_floor(floor):
    return type(floor) is int and MINIMUM <= floor <= MAXIMUM and floor % 5 == 0


def download(kind, floor):
    if not valid_floor(floor):
        raise ValueError("Invalid public attendance bucket")
    if kind == "pdf":
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen.canvas import Canvas

        out = BytesIO()
        pdf = Canvas(out, pagesize=A4, invariant=1)
        pdf.setTitle(TITLE)
        pdf.setAuthor("ScanMeet")
        pdf.setFont("Helvetica-Bold", 21)
        pdf.drawString(44, 760, TITLE)
        pdf.setFont("Helvetica-Bold", 25)
        pdf.drawString(44, 715, f"{floor}–{floor + 4} peserta")
        pdf.setFont("Helvetica", 11)
        pdf.drawString(44, 686, DESCRIPTION)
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
                '<sheet name="Ringkasan publik" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ),
            "xl/_rels/workbook.xml.rels": (
                f'<Relationships xmlns="{package}/relationships">'
                f'<Relationship Id="rId1" Type="{rels}/worksheet" Target="worksheets/sheet1.xml"/>'
                '</Relationships>'
            ),
            "xl/worksheets/sheet1.xml": (
                f'<worksheet xmlns="{main}"><cols><col min="1" max="1" width="61" customWidth="1"/>'
                '<col min="2" max="2" width="27" customWidth="1"/></cols><sheetData>'
                f'<row r="1"><c r="A1" t="inlineStr"><is><t>{TITLE}</t></is></c></row>'
                '<row r="2"><c r="A2" t="inlineStr"><is><t>Kisaran minimum</t></is></c>'
                '<c r="B2" t="inlineStr"><is><t>Kisaran maksimum</t></is></c></row>'
                f'<row r="3"><c r="A3"><v>{floor}</v></c><c r="B3"><v>{floor + 4}</v></c></row>'
                f'<row r="4"><c r="A4" t="inlineStr"><is><t>{DESCRIPTION}</t></is></c></row>'
                '</sheetData></worksheet>'
            ),
        }
        with ZipFile(out, "w", compression=ZIP_DEFLATED) as result:
            for name, xml in files.items():
                result.writestr(ZipInfo(name), xml.encode("utf-8"), compress_type=ZIP_DEFLATED)
        out.seek(0)
        return out
    raise ValueError("Invalid download format")
