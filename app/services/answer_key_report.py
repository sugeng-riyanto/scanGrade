"""Teacher copies of saved questions and answer keys."""
from io import BytesIO
from math import ceil
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from app.services import question_types as qt
from app.services.answer_key_exchange import mapping, question_types_for_exam

MIME_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
OPTION_LABELS = {
    "lefts": "Kolom kiri", "rights": "Kolom kanan", "chips": "Pilihan",
    "statements": "Pernyataan", "categories": "Kategori", "columns": "Opsi",
    "rows": "Baris",
}


def _text(value):
    return ILLEGAL_CHARACTERS_RE.sub("", str(value or "")).strip()


def _options(qtype, key):
    options = qt.public_options(qtype, key) or {}
    lines = []
    for name, label in OPTION_LABELS.items():
        values = options.get(name)
        if values:
            lines.append(label + ": " + " | ".join(
                f"{number}. {_text(item['text'] if name == 'rows' else item)}"
                for number, item in enumerate(values, 1)))
    return "\n".join(lines)


def _rows(exam, has_pdf):
    keys = mapping(exam.get("answer_key"))
    references = mapping(exam.get("question_rubrics"))
    texts = mapping(exam.get("question_texts"))
    pages = mapping(exam.get("question_pages"))
    stimuli = mapping(exam.get("question_stimuli"))
    context = {}
    for stimulus in stimuli.values():
        if not isinstance(stimulus, dict) or not isinstance(stimulus.get("questions"), list):
            continue
        content = "\n".join(filter(None, (_text(stimulus.get("title")), _text(stimulus.get("content")))))
        for index in stimulus["questions"]:
            if type(index) is int and content:
                context.setdefault(index, []).append(content)

    rows = []
    has_key = False
    for index, qtype in enumerate(question_types_for_exam(exam)):
        slot = str(index)
        key = keys.get(slot)
        if qt.is_essay(qtype):
            answer = _text(references.get(slot))
        elif qt.key_state(qtype, key) == qt.KEY_SET:
            answer = qt.describe_answer(qtype, key) or "Tidak ada pernyataan yang dipilih"
        else:
            answer = ""
        has_key |= bool(answer)
        source = ""
        if has_pdf:
            page = pages.get(slot)
            source = f"PDF asli, halaman {page + 1}" if type(page) is int else "Lihat PDF asli"
        question = "\n\n".join(filter(None, (*context.get(index, []), _text(texts.get(slot)))))
        rows.append((index + 1, qt.kind_label(qtype), question or source or "Teks soal tidak tersedia",
                     _options(qtype, key), answer or "Belum diisi", source))
    if not has_key:
        raise ValueError("Simpan minimal satu kunci jawaban sebelum mengunduh soal dan jawaban.")
    return rows


def _xlsx(title, rows, source):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Soal dan Jawaban"
    sheet.append((title,))
    sheet["A1"].data_type = "s"
    sheet.merge_cells("A1:F1")
    sheet.append(("No.", "Tipe soal", "Soal dan stimulus", "Opsi soal", "Kunci / jawaban acuan", "Sumber"))
    sheet.freeze_panes = "C3"
    for column, width in zip("ABCDEF", (8, 23, 66, 48, 57, 22)):
        sheet.column_dimensions[column].width = width
    for cell in sheet[2]:
        cell.fill = PatternFill("solid", fgColor="1C3859")
        cell.font = Font(bold=True, color="FFFFFF")
    for row in rows:
        sheet.append(row)
        for cell in sheet[sheet.max_row][1:]:
            cell.data_type = "s"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        line_count = max(sum(max(1, ceil(len(line) / width)) for line in text.split("\n"))
                         for text, width in zip(row[1:], (23, 66, 48, 57, 22)))
        sheet.row_dimensions[sheet.max_row].height = min(360, max(30, line_count * 16))
    sheet.auto_filter.ref = f"A2:F{sheet.max_row}"
    if source:
        paper = workbook.create_sheet("PDF asli")
        start = 1
        for number, page in enumerate(source, 1):
            paper.cell(start, 1, f"Halaman {number}")
            image = ExcelImage(_page_image(page))
            paper.add_image(image, f"A{start + 1}")
            start += ceil(image.height / 20) + 3
    output = BytesIO()
    workbook.save(output)
    return output


def _page_image(page):
    import fitz

    scale = min(800 / page.rect.width, 1100 / page.rect.height)
    return BytesIO(page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png"))


def _blocks(row):
    _, _, question, options, answer, source = row
    yield question
    if options:
        yield options
    if source and source != question:
        yield source
    yield "Kunci / jawaban acuan: " + answer


def _pdf(title, rows, source):
    output = BytesIO()
    styles = getSampleStyleSheet()

    def paragraph(text, style):
        return Paragraph(escape(text).replace("\n", "<br/>"), styles[style])

    story = [paragraph("Soal dan Jawaban", "Title"), paragraph(title, "Heading2")]
    for row in rows:
        story.append(paragraph(f"Soal {row[0]} · {row[1]}", "Heading3"))
        for block in _blocks(row):
            story.extend((paragraph(block, "BodyText"), Spacer(1, 5)))
    if source:
        story.append(paragraph("PDF asli disertakan setelah ringkasan soal dan jawaban ini.", "BodyText"))
    SimpleDocTemplate(output, pagesize=A4, title=title).build(story)
    if source:
        import fitz

        with fitz.open(stream=output.getvalue(), filetype="pdf") as combined:
            combined.insert_pdf(source, links=False, annots=False, widgets=False)
            return BytesIO(combined.tobytes(garbage=3))
    return output


def _docx(title, rows, source):
    from docx import Document
    from docx.shared import Inches
    from PIL import Image

    doc = Document()
    doc.add_heading("Soal dan Jawaban", 0)
    doc.add_heading(title, 1)
    for row in rows:
        doc.add_heading(f"Soal {row[0]} · {row[1]}", 2)
        for block in _blocks(row):
            doc.add_paragraph(block)
    if source:
        for number, page in enumerate(source, 1):
            doc.add_page_break()
            doc.add_heading(f"PDF asli · Halaman {number}", 2)
            image = _page_image(page)
            with Image.open(image) as dimensions:
                width, height = dimensions.size
            image.seek(0)
            doc.add_picture(image, width=Inches(min(6, 7.8 * width / height)))
    output = BytesIO()
    doc.save(output)
    return output


def export(exam, format_name, pdf_path=None):
    import fitz

    render = {"xlsx": _xlsx, "pdf": _pdf, "docx": _docx}[format_name]
    title = _text(exam.get("title")) or "Ujian"
    if pdf_path:
        try:
            source = fitz.open(pdf_path, filetype="pdf")
        except (fitz.FileDataError, fitz.FileNotFoundError) as exc:
            raise ValueError("PDF asli ujian tidak dapat dibaca.") from exc
        with source:
            if source.needs_pass or not source.is_pdf or not source.page_count:
                raise ValueError("PDF asli ujian tidak dapat dibaca.")
            output = render(title, _rows(exam, True), source)
    else:
        output = render(title, _rows(exam, False), None)
    output.seek(0)
    return output
