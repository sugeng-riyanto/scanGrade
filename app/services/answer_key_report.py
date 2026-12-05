"""Teacher copies of saved questions and answer keys."""
from base64 import b64encode
from dataclasses import dataclass
from io import BytesIO
import json
from math import ceil
from pathlib import Path
import re
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.styles import Alignment, Font, PatternFill
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image as PdfImage, Paragraph, SimpleDocTemplate, Spacer

from app.services import answer_key_visuals as visuals
from app.services import question_types as qt
from app.services.answer_key_exchange import mapping, question_types_for_exam

MIME_TYPES = {
    "qmd": "text/markdown; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "zip": "application/zip",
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


QUESTION_START = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*\*)?(?:(?:soal|question)\s+)?"
                            r"(\d{1,4})(?:[.)]\s+|\s+(?=\S))", re.IGNORECASE)


@dataclass(frozen=True)
class QuestionSection:
    number: int
    kind: str
    question: str
    options: str
    answer: str
    source: str
    clips: tuple = ()

    def cells(self):
        return self.number, self.kind, self.question, self.options, self.answer, self.source


def _numbered_starts(lines, count):
    candidates = [(position, int(match[1])) for position, text in enumerate(lines)
                  if (match := QUESTION_START.match(text)) and 1 <= int(match[1]) <= count]
    # Only use an unambiguous, complete sequence. Repeated numbering may be
    # answer options or section-local numbering and must not move a key.
    if [number for _, number in candidates] != list(range(1, count + 1)):
        return []
    return [position for position, _ in candidates]


def _pdf_sections(source, count, pages):
    if not source or any(page.rotation for page in source):
        return {}
    import fitz

    entries = []
    for page_number, page in enumerate(source):
        for block in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT, sort=True)["blocks"]:
            for line in block.get("lines", []):
                entries.append((page_number, line["bbox"][1],
                                "".join(span["text"] for span in line["spans"])))
    starts = _numbered_starts((text for _, _, text in entries), count)
    sections = {}
    for number, position in enumerate(starts, 1):
        page, top, _ = entries[position]
        expected = pages.get(str(number - 1))
        if type(expected) is int and expected != page:
            return {}
        end = starts[number] if number < len(starts) else len(entries)
        last_page, bottom = (entries[end][:2] if end < len(entries)
                             else (len(source) - 1, source[-1].rect.height))
        clips = []
        for index in range(page, last_page + 1):
            rect = source[index].rect
            clip = fitz.Rect(rect.x0, max(rect.y0, top - 3) if index == page else rect.y0,
                             rect.x1, bottom - 3 if index == last_page and end < len(entries) else rect.y1)
            if not clip.is_empty:
                clips.append((index, clip))
        if not clips:
            return {}
        sections[number] = ("\n".join(text for _, _, text in entries[position:end]), tuple(clips))
    return sections


def _markdown_questions(path, count):
    if not path:
        return {}
    sidecar = Path(path).with_suffix(".md")
    if not sidecar.is_file():
        return {}
    lines = sidecar.read_text(encoding="utf-8").splitlines()
    starts = _numbered_starts(lines, count)
    return {number: "\n".join(lines[start:end]).strip()
            for number, (start, end) in enumerate(zip(starts, starts[1:] + [len(lines)]), 1)}


def _rows(exam, source_pdf, pdf_path):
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

    types = question_types_for_exam(exam)
    pdf_sections = _pdf_sections(source_pdf, len(types), pages)
    markdown = _markdown_questions(pdf_path, len(types))
    rows = []
    has_key = False
    for index, qtype in enumerate(types):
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
        if source_pdf:
            page = pages.get(slot)
            source = f"PDF asli, halaman {page + 1}" if type(page) is int else "Lihat PDF asli"
        extracted, clips = pdf_sections.get(index + 1, ("", ()))
        stem = _text(texts.get(slot) or markdown.get(index + 1) or extracted)
        question = "\n\n".join(filter(None, (*context.get(index, []), stem)))
        rows.append(QuestionSection(
            index + 1, qt.kind_label(qtype), question or source or "Teks soal tidak tersedia",
            _options(qtype, key), answer or "Belum diisi", source, clips))
    if not has_key:
        raise ValueError("Simpan minimal satu kunci jawaban sebelum mengunduh soal dan jawaban.")
    return rows


def image_url(png):
    return "data:image/png;base64," + b64encode(png).decode("ascii")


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
        cell.font = Font(name="Aptos", bold=True, color="FFFFFF")
    for row in rows:
        values = row.cells()
        sheet.append(values)
        for cell in sheet[sheet.max_row][1:]:
            cell.data_type = "s"
            cell.font = Font(name="Aptos", size=11)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        line_count = max(sum(max(1, ceil(len(line) / width)) for line in text.split("\n"))
                         for text, width in zip(values[1:], (23, 66, 48, 57, 22)))
        sheet.row_dimensions[sheet.max_row].height = min(360, max(30, line_count * 16))
    sheet.auto_filter.ref = f"A2:F{sheet.max_row}"
    figures = None
    next_row = 1
    for row in rows:
        for block in (*_question_blocks(row), row.answer):
            for caption, png in visuals.blocks(block):
                if png is None:
                    continue
                if figures is None:
                    figures = workbook.create_sheet("Rumus dan Grafik")
                    figures.column_dimensions["A"].width = 90
                label = figures.cell(next_row, 1, f"Soal {row.number} · {caption[:200]}")
                label.alignment = Alignment(wrap_text=True)
                figures.row_dimensions[next_row].height = 32
                image = ExcelImage(BytesIO(png))
                scale = min(1, 620 / image.width)
                image.width *= scale
                image.height *= scale
                figures.add_image(image, f"A{next_row + 1}")
                next_row += ceil(image.height / 20) + 3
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


def _page_image(page, clip=None):
    import fitz

    bounds = clip if clip is not None else page.rect
    scale = min(900 / bounds.width, 1150 / bounds.height)
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False, annots=False)
    return BytesIO(pixmap.tobytes("png"))


def _question_blocks(row):
    yield row.question
    if row.options:
        yield row.options
    if row.source and row.source != row.question:
        yield row.source


def _md(title, rows, source, *, quarto=False):
    sections = [f"# Soal dan Jawaban · {title}"]
    if quarto:
        sections = ["---\n"
                    f"title: {json.dumps(title, ensure_ascii=False)}\n"
                    "lang: id\nformat: html\nexecute:\n  enabled: false\n---"]

    def markup(text):
        return visuals.markdown(text, image_url, quarto=quarto)

    for row in rows:
        sections.append(f"## Soal {row.number} · {row.kind}")
        sections.extend(map(markup, _question_blocks(row)))
        sections.extend((f"### Jawaban {row.number}", markup(row.answer)))
    return BytesIO(("\n\n".join(sections) + "\n").encode("utf-8"))


def _qmd(title, rows, source):
    return _md(title, rows, source, quarto=True)


def _images(row, source):
    for page, clip in row.clips:
        yield _page_image(source[page], clip)


def _pdf(title, rows, source):
    from matplotlib import get_data_path
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    fonts = Path(get_data_path()) / "fonts" / "ttf"
    pdfmetrics.registerFont(TTFont("ReportSans", str(fonts / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("ReportSans-Bold", str(fonts / "DejaVuSans-Bold.ttf")))
    output = BytesIO()
    styles = getSampleStyleSheet()
    styles["BodyText"].fontName = "ReportSans"
    for name in ("Title", "Heading2", "Heading3", "Heading4"):
        styles[name].fontName = "ReportSans-Bold"

    def paragraph(text, style):
        return Paragraph(escape(text).replace("\n", "<br/>"), styles[style])

    def add_block(text):
        for part, png in visuals.blocks(text):
            if png is None:
                if part.strip():
                    story.append(paragraph(part, "BodyText"))
                continue
            figure = PdfImage(BytesIO(png))
            scale = min(440 / figure.imageWidth, 320 / figure.imageHeight, .49)
            figure.drawWidth = figure.imageWidth * scale
            figure.drawHeight = figure.imageHeight * scale
            figure.hAlign = "LEFT"
            story.append(figure)
        story.append(Spacer(1, 5))

    story = [paragraph("Soal dan Jawaban", "Title"), paragraph(title, "Heading2")]
    for row in rows:
        story.append(paragraph(f"Soal {row.number} · {row.kind}", "Heading3"))
        for block in _question_blocks(row):
            add_block(block)
        for image in _images(row, source):
            figure = PdfImage(image)
            scale = min(440 / figure.imageWidth, 645 / figure.imageHeight)
            figure.drawWidth = figure.imageWidth * scale
            figure.drawHeight = figure.imageHeight * scale
            story.append(figure)
        story.append(paragraph(f"Jawaban {row.number}", "Heading4"))
        add_block(row.answer)
    appendix = source and not all(row.clips for row in rows)
    if appendix:
        story.append(paragraph("PDF asli disertakan di lampiran karena batas tiap soal tidak dapat dipastikan.", "BodyText"))
    SimpleDocTemplate(output, pagesize=A4, title=title).build(story)
    if appendix:
        import fitz

        with fitz.open(stream=output.getvalue(), filetype="pdf") as combined:
            combined.insert_pdf(source, links=False, annots=False, widgets=False)
            return BytesIO(combined.tobytes(garbage=3))
    return output


def _docx(title, rows, source):
    from docx import Document
    from docx.shared import Inches, Pt

    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Aptos"
    normal.font.size = Pt(11)
    doc.add_heading("Soal dan Jawaban", 0)
    doc.add_heading(title, 1)

    def add_picture(image, max_width=6):
        with Image.open(image) as dimensions:
            width, height = dimensions.size
        image.seek(0)
        doc.add_picture(image, width=Inches(min(max_width, 7.8 * width / height)))

    def add_block(text):
        for part, png in visuals.blocks(text):
            if png is None:
                if part.strip():
                    doc.add_paragraph(part)
            else:
                with Image.open(BytesIO(png)) as image:
                    width = image.width
                add_picture(BytesIO(png), max_width=min(6, width / 145))

    for row in rows:
        doc.add_heading(f"Soal {row.number} · {row.kind}", 2)
        for block in _question_blocks(row):
            add_block(block)
        for image in _images(row, source):
            add_picture(image)
        doc.add_heading(f"Jawaban {row.number}", 3)
        add_block(row.answer)
    if source and not all(row.clips for row in rows):
        for number, page in enumerate(source, 1):
            doc.add_page_break()
            doc.add_heading(f"PDF asli · Halaman {number}", 2)
            add_picture(_page_image(page))
    output = BytesIO()
    doc.save(output)
    return output


def render_report(exam, render, pdf_path=None):
    import fitz

    title = _text(exam.get("title")) or "Ujian"
    if pdf_path:
        try:
            source = fitz.open(pdf_path, filetype="pdf")
        except (fitz.FileDataError, fitz.FileNotFoundError) as exc:
            raise ValueError("PDF asli ujian tidak dapat dibaca.") from exc
        with source:
            if source.needs_pass or not source.is_pdf or not source.page_count:
                raise ValueError("PDF asli ujian tidak dapat dibaca.")
            output = render(title, _rows(exam, source, pdf_path), source)
    else:
        output = render(title, _rows(exam, None, None), None)
    return output


def _saved_zip(title, rows, source):
    # Export only the current saved key and exam content, never a pending
    # import, student answers, blank AI templates, or a share token.
    archive = BytesIO()
    cap = 48 * 1024 * 1024
    total = 0
    with ZipFile(archive, "w", ZIP_DEFLATED) as output:
        for name, render in (
            ("Soal_dan_Kunci_Tersimpan.xlsx", _xlsx),
            ("Soal_dan_Kunci_Tersimpan.pdf", _pdf),
        ):
            with render(title, rows, source) as document:
                data = document.getvalue()
                total += len(data)
                if total > cap:
                    raise ValueError("Paket ZIP terlalu besar. Unduh PDF atau XLSX secara terpisah.")
                output.writestr(name, data)
        output.writestr("Baca_Dulu.txt", "Paket ini berisi soal dan kunci jawaban yang sudah tersimpan. "
                       "Baris 'Belum diisi' memerlukan pemeriksaan guru. Bukan template untuk diimpor kembali.")
    archive.seek(0)
    return archive


def export(exam, format_name, pdf_path=None):
    render = {"md": _md, "qmd": _qmd, "xlsx": _xlsx, "pdf": _pdf, "docx": _docx, "zip": _saved_zip}[format_name]
    output = render_report(exam, render, pdf_path)
    output.seek(0)
    return output
