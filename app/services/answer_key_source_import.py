"""Literal, scoped import of teacher-supplied keys; never infer an answer."""
from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath
import re
from zipfile import BadZipFile, ZipFile

from app.services import answer_key_exchange as exchange, question_types as qt

MAX_DOCUMENT_PAGES = 30
MAX_OCR_PAGES = 4
MAX_SOURCE_CHARS = 160_000
SUPPORTED = frozenset((".docx", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".md", ".qmd"))
LANGUAGES = frozenset(("ind", "eng", "ara", "chi_sim"))
# Markup belongs to the input; it is never rendered or executed by this importer.
LABEL = re.compile(r"^\s*(?:#{1,6}\s+)?(?:jawaban(?:\s+acuan)?|kunci(?:\s+jawaban)?|answer(?:\s+key)?)\s+(\d{1,4})\s*(?:[:.)：-]\s*|$)(.*)$", re.I)
NUMBERED = re.compile(r"^\s*(\d{1,4})\s*[.)：:]\s+(\S.*)$")
QUESTION = re.compile(r"^\s*(?:#{1,6}\s+)?(?:soal|question)\s+(\d{1,4})(?:\b|$)", re.I)
FENCE = re.compile(r"^\s*([\x60~]{3,})(.*)$")


@dataclass
class Extraction:
    answers: dict
    evidence: dict
    issues: list
    warnings: list


def _ocr(image, language):
    import pytesseract
    from PIL import ImageOps

    image = ImageOps.exif_transpose(image)
    image.thumbnail((2200, 2200))
    try:
        return pytesseract.image_to_string(image, lang=language, config="--psm 6", timeout=4)
    except (OSError, RuntimeError) as exc:
        raise ValueError("OCR tidak dapat membaca sumber atau paket bahasa belum terpasang.") from exc


def _document_lines(raw, extension, language):
    if not raw or len(raw) > exchange.MAX_UPLOAD:
        raise ValueError("Ukuran file sumber maksimal 5 MB.")
    warnings = []
    if extension in {".md", ".qmd"}:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeError as exc:
            raise ValueError("Gunakan teks UTF-8 untuk MD dan QMD.") from exc
        return [(f"Baris {i}", line) for i, line in enumerate(text.splitlines(), 1)], warnings
    if extension == ".docx":
        from docx import Document
        from docx.opc.exceptions import PackageNotFoundError
        from lxml.etree import XMLSyntaxError
        from docx.oxml.ns import qn
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        try:
            with ZipFile(BytesIO(raw)) as archive:
                entries = archive.infolist()
                if len(entries) > 1000 or sum(entry.file_size for entry in entries) > 32 * 1024 * 1024:
                    raise ValueError("Isi DOCX terlalu besar.")
            doc = Document(BytesIO(raw))
        except (BadZipFile, KeyError, OSError, ValueError, XMLSyntaxError, PackageNotFoundError) as exc:
            raise ValueError("DOCX tidak dapat dibuka atau isinya terlalu besar.") from exc
        lines = []
        for index, child in enumerate(doc.element.body.iterchildren(), 1):
            if child.tag == qn("w:p"):
                lines.extend((f"Bagian {index}", line) for line in Paragraph(child, doc).text.splitlines())
            if child.tag == qn("w:tbl"):
                for row_no, row in enumerate(Table(child, doc).rows, 1):
                    cells = [cell.text.strip() for cell in row.cells]
                    if len(cells) == 2 and cells[0].isdecimal():
                        text = f"Jawaban {cells[0]}: {cells[1]}"
                        lines.extend((f"Tabel {index}, baris {row_no}", line) for line in text.splitlines())
                    elif any(cells[1:]) and not (len(cells) == 2 and cells[0].casefold().replace("_", " ") in {"nomor", "nomor soal", "no", "no.", "question"}):
                        warnings.append(f"Tabel {index}, baris {row_no} tidak dikenali sebagai pasangan nomor dan jawaban.")
        if doc.element.body.xpath(".//m:oMath | .//w:drawing | .//w:object"):
            warnings.append("DOCX memiliki rumus Word, gambar atau objek yang tidak ikut diekstrak. Periksa sumber dan lengkapi manual.")
        return lines, warnings
    if extension == ".pdf":
        import fitz
        from PIL import Image

        try:
            with fitz.open(stream=raw, filetype="pdf") as doc:
                if doc.needs_pass or not 1 <= len(doc) <= MAX_DOCUMENT_PAGES:
                    raise ValueError("Gunakan PDF tanpa sandi dan maksimal 30 halaman.")
                lines, ocr_count = [], 0
                for i, page in enumerate(doc, 1):
                    text = page.get_text(sort=True)
                    label = f"Halaman {i}"
                    if not any(char.isalnum() for char in text):
                        if ocr_count >= MAX_OCR_PAGES:
                            raise ValueError("Maksimal empat halaman hasil scan per impor. Pecah PDF dan unggah bergantian.")
                        scale = min(2.0, 2100 / max(page.rect.width, page.rect.height, 1))
                        raster = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
                        text = _ocr(Image.frombytes("RGB", (raster.width, raster.height), raster.samples), language)
                        ocr_count += 1
                        label += " (OCR)"
                    if not text.strip():
                        warnings.append(f"{label}: tidak ada teks yang dapat dibaca.")
                    lines.extend((label, line) for line in text.splitlines())
                if ocr_count:
                    warnings.append("OCR dapat salah membaca huruf, angka, atau rumus. Cocokkan setiap kunci yang dipilih dengan PDF asli.")
                warnings.append("Tabel, diagram dan rumus PDF tidak selalu terambil lengkap. Periksa PDF asli.")
                return lines, warnings
        except (fitz.FileDataError, fitz.EmptyFileError, RuntimeError) as exc:
            raise ValueError("PDF tidak dapat dibaca.") from exc
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(BytesIO(raw)) as image:
            if (image.format not in {"PNG", "JPEG", "WEBP"} or image.width * image.height > 20_000_000
                    or getattr(image, "n_frames", 1) != 1):
                raise ValueError("Gunakan JPEG, PNG, atau WebP satu gambar, maksimal 20 megapiksel.")
            text = _ocr(image, language)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Foto tidak dapat dibaca.") from exc
    return [("Foto (OCR)", line) for line in text.splitlines()], [
        "OCR dapat salah membaca huruf, angka, atau rumus. Cocokkan setiap kunci yang dipilih dengan foto asli."
    ]


def read_source(raw, filename, exam, language="ind"):
    extension = PurePath(filename).suffix.lower()
    if extension not in SUPPORTED:
        raise ValueError("Pilih DOCX, XLSX, PDF, JPEG, PNG, WebP, MD, atau QMD.")
    if language not in LANGUAGES:
        raise ValueError("Bahasa OCR tidak didukung.")
    lines, warnings = _document_lines(raw, extension, language)
    if sum(len(line) for _, line in lines) > MAX_SOURCE_CHARS or len(lines) > 6000:
        raise ValueError("Teks sumber terlalu panjang. Bagi file menjadi beberapa bagian.")
    types = exchange.question_types_for_exam(exam)
    old = exchange.mapping(exam.get("answer_key"))
    found, issues = [], []
    active = None
    question_number = None
    fence = None
    front_matter = False
    has_labels = any(LABEL.match(line) for _, line in lines)
    for position, (where, raw_line) in enumerate(lines):
        line = raw_line.strip()
        if extension in {".md", ".qmd"} and position == 0 and line == "---":
            front_matter = True
            continue
        if front_matter:
            if line in {"---", "..."}:
                front_matter = False
            continue
        fenced = FENCE.match(line)
        if fence:
            if active is not None and fence[1]:
                active[2].append(raw_line)
            if fenced and fenced[1][0] == fence[0][0] and len(fenced[1]) >= len(fence[0]) and not fenced[2].strip():
                fence = None
            continue
        if fenced:
            chart = bool(active is not None and fenced[2].strip() == "chart")
            fence = (fenced[1], chart)
            if chart:
                active[2].append(raw_line)
            elif active is not None:
                warnings.append(f"{where}: blok kode dilewati; periksa jawaban lengkap di sumber.")
            continue
        match = LABEL.match(line)
        if match:
            number = int(match[1])
            if question_number is not None and question_number != number:
                issues.append(f"{where}: label soal {question_number} tidak cocok dengan jawaban {number}.")
            active = [number, where, [match[2]]]
            found.append(active)
            continue
        if question := QUESTION.match(line):
            question_number = int(question[1])
            active = None
            continue
        short = NUMBERED.match(line) if not has_labels else None
        if short:
            found.append([int(short[1]), where, [short[2]]])
            active = None
            continue
        if active is not None:
            active[2].append(raw_line)
    if fence or front_matter:
        issues.append("Blok kode atau metadata tidak ditutup; periksa sumber sebelum mencoba lagi.")

    counts = Counter(number for number, _, _ in found)
    answers, evidence = {}, {}
    for number, where, body in found:
        text = "\n".join(body).strip()
        if counts[number] > 1:
            if counts[number] != -1:
                issues.append(f"Soal {number} tercantum lebih dari sekali.")
                counts[number] = -1
            continue
        if counts[number] == -1:
            continue
        if not 1 <= number <= len(types):
            issues.append(f"{where}: nomor {number} tidak ada di ujian.")
            continue
        if text.casefold() in {"belum diisi", "not set", "—"}:
            continue
        if not text or "\ufffd" in text or re.search(r"\(cid:\d+\)", text):
            issues.append(f"Soal {number}, {where}: isi kosong atau tidak terbaca.")
            continue
        index = str(number - 1)
        qtype = types[number - 1]
        if not has_labels and qt.is_essay(qtype):
            issues.append(f"Soal {number}, {where}: esai wajib menggunakan label Jawaban {number}: agar tidak tertukar dengan teks soal.")
            continue
        try:
            exchange._parse_answer(qtype, old.get(index), text)
        except ValueError as exc:
            issues.append(f"Soal {number}, {where}: {exc}")
            continue
        answers[index] = text
        evidence[number] = (where, text)
    if not found:
        issues.append("Tidak ada nomor jawaban yang dikenali. Contoh: «Jawaban 1: B».")
    return Extraction(answers, evidence, issues, list(dict.fromkeys(warnings))[:30])


def read_workbook_source(raw, exam):
    """Accept a version-bound template or an explicitly headed two-column workbook."""
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    from xml.etree.ElementTree import ParseError

    if not raw or len(raw) > exchange.MAX_UPLOAD:
        raise ValueError("Ukuran XLSX maksimal 5 MB.")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 1000 or sum(entry.file_size for entry in entries) > 48 * 1024 * 1024:
                raise ValueError("Isi XLSX terlalu besar.")
        book = load_workbook(BytesIO(raw), read_only=True, keep_links=False)
    except (BadZipFile, OSError, InvalidFileException, KeyError, ParseError) as exc:
        raise ValueError("File XLSX tidak dapat dibaca.") from exc
    try:
        if exchange.SHEET in book.sheetnames:
            first = next(book[exchange.SHEET].iter_rows(max_col=len(exchange.HEADERS), values_only=True), ())
            if "ID_Soal" in first:
                answers, issues = exchange.read_import(raw, exam)
                return Extraction(answers, {int(i) + 1: ("Template XLSX", value)
                                            for i, value in answers.items()}, issues, [])
        if len(book.worksheets) != 1:
            raise ValueError("Workbook biasa harus memiliki satu sheet dengan kolom nomor soal dan kunci.")
        sheet = book.worksheets[0]
        header = None
        types = exchange.question_types_for_exam(exam)
        old = exchange.mapping(exam.get("answer_key"))
        answers, evidence, issues, seen = {}, {}, [], set()
        for row_no, row in enumerate(sheet.iter_rows(max_col=14), 1):
            if row_no > exchange.MAX_QUESTIONS + 4:
                raise ValueError("XLSX memuat terlalu banyak baris.")
            if header is None:
                titles = [str(cell.value or "").strip().casefold().replace("_", " ") for cell in row]
                nbr = [i for i, title in enumerate(titles) if title in {"nomor soal", "nomor", "no.", "no", "no soal", "no. soal", "question", "question number"}]
                ans = [i for i, title in enumerate(titles) if title in {"kunci jawaban", "kunci", "jawaban", "answer", "answer key", "kunci / jawaban acuan"}]
                if len(nbr) == len(ans) == 1:
                    header = (nbr[0], ans[0])
                elif row_no == 4:
                    raise ValueError("Header XLSX harus berisi kolom Nomor_Soal dan Kunci_Jawaban.")
                continue
            number, cell = row[header[0]], row[header[1]]
            if number.value is None and cell.value is None:
                continue
            # A teacher's ordinary workbook may format explicit numbers as text.
            # Do not infer numbering from row order or accept formulas/decimals.
            n = number.value
            if isinstance(n, str) and number.data_type not in ("f", "e"):
                n = n.strip()
                if re.fullmatch(r"[0-9]{1,4}", n):
                    n = int(n)
            if type(n) is not int or not 1 <= n <= len(types):
                issues.append(f"Baris {row_no}: nomor soal tidak cocok.")
                continue
            index = str(n - 1)
            if n in seen:
                issues.append(f"Soal {n}: nomor berulang.")
                continue
            seen.add(n)
            if cell.value in (None, ""):
                continue
            if cell.data_type in ("f", "e") or type(cell.value) not in (str, int, float):
                issues.append(f"Soal {n}: gunakan teks atau angka, bukan rumus Excel.")
                continue
            text = str(cell.value).strip()
            if not text or text in {"Belum diisi", "Not set"}:
                continue
            try:
                exchange._parse_answer(types[n - 1], old.get(index), text)
            except ValueError as exc:
                issues.append(f"Soal {n}, baris {row_no}: {exc}")
                continue
            answers[index] = text
            evidence[n] = (f"{sheet.title}, baris {row_no}", text)
        if header is None:
            raise ValueError("Header XLSX harus berisi kolom Nomor_Soal dan Kunci_Jawaban.")
        return Extraction(answers, evidence, issues, [])
    finally:
        book.close()
