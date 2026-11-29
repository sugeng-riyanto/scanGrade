import fitz
import pytest
from docx import Document
from openpyxl import load_workbook

from app.services import answer_key_report


def test_all_saved_formats_include_questions_and_current_keys(tmp_path):
    exam = {
        "title": "Ujian IPA",
        "total_questions": 4,
        "question_types": '{"0":"mcq","1":"essay","2":"match","3":"essay"}',
        "question_texts": {"0": "Pilih jawaban", "1": "Jelaskan prosesnya", "2": "Pasangkan"},
        "answer_key": {"0": "C", "2": {"pairs": [{"left": "Benda", "right": "Padat"}]}},
        "question_rubrics": {"1": "=jawaban acuan"},
        "question_pages": {"3": 0},
    }
    source = tmp_path / "paper.pdf"
    with fitz.open() as original:
        original.new_page().insert_text((50, 50), "Soal 4 pada gambar PDF")
        original.save(source)

    xlsx = load_workbook(answer_key_report.export(exam, "xlsx", source))
    sheet = xlsx["Soal dan Jawaban"]
    assert sheet["C3"].value == "Pilih jawaban"
    assert sheet["E3"].value == "C"
    assert sheet["E4"].value == "=jawaban acuan" and sheet["E4"].data_type == "s"
    assert sheet["E5"].value == "Benda → Padat"
    assert sheet["E6"].value == "Belum diisi"
    assert sheet["F6"].value == "PDF asli, halaman 1"
    assert len(xlsx["PDF asli"]._images) == 1

    doc = Document(answer_key_report.export(exam, "docx", source))
    assert any("=jawaban acuan" in paragraph.text for paragraph in doc.paragraphs)
    assert len(doc.inline_shapes) == 1

    data = answer_key_report.export(exam, "pdf", source).getvalue()
    with fitz.open(stream=data, filetype="pdf") as pdf:
        assert "=jawaban acuan" in pdf[0].get_text()
        assert "Soal 4 pada gambar PDF" in pdf[-1].get_text()


@pytest.mark.parametrize("format_name", answer_key_report.MIME_TYPES)
def test_requires_at_least_one_saved_key(format_name):
    with pytest.raises(ValueError, match="Simpan minimal satu"):
        answer_key_report.export({"total_questions": 1}, format_name)


def test_pdf_questions_and_answers_are_interleaved_in_all_formats(tmp_path):
    exam = {
        "title": "Physics",
        "total_questions": 2,
        "question_types": {"0": "essay", "1": "essay"},
        "question_rubrics": {"0": "First saved answer", "1": "Second saved answer"},
        "question_pages": {"0": 0, "1": 0},
    }
    source = tmp_path / "paper.pdf"
    with fitz.open() as original:
        page = original.new_page()
        page.insert_text((50, 75), "1 (a) First question")
        page.insert_text((50, 210), "2 (a) Second question")
        original.save(source)
    source.with_suffix(".md").write_text(
        "1 (a) First question\n\n2 (a) Second question\n", encoding="utf-8")
    markers = ("First question", "First saved answer", "Second question", "Second saved answer")

    md = answer_key_report.export(exam, "md", source).read().decode()
    assert [md.index(text) for text in markers] == sorted(md.index(text) for text in markers)
    assert "### Jawaban 1" in md and "### Jawaban 2" in md

    data = answer_key_report.export(exam, "pdf", source).read()
    with fitz.open(stream=data, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
        assert [text.index(marker) for marker in markers] == sorted(text.index(marker) for marker in markers)
        assert sum(len(page.get_images()) for page in pdf) == 2

    doc = Document(answer_key_report.export(exam, "docx", source))
    text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
    assert [text.index(marker) for marker in markers] == sorted(text.index(marker) for marker in markers)
    assert len(doc.inline_shapes) == 2

    sheet = load_workbook(answer_key_report.export(exam, "xlsx", source)).active
    assert [sheet[cell].value for cell in ("C3", "E3", "C4", "E4")] == [
        "1 (a) First question", "First saved answer", "2 (a) Second question", "Second saved answer"]
