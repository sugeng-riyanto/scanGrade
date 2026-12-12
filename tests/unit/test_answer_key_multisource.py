"""Real input formats and the exam-bound preview/apply handshake."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from types import SimpleNamespace
from zipfile import ZipFile

from flask import g
from itsdangerous import URLSafeTimedSerializer
from openpyxl import Workbook
from PIL import Image
import pytest

from app.services import answer_key_exchange as exchange
from app.services import answer_key_source_import as sources

EXAM = {"id": "exam", "title": "Fixture", "total_questions": 3,
        "question_types": {"0": "mcq", "1": "essay_text", "2": "mcq"},
        "updated_at": "2026-11-10T09:00:00Z", "answer_key": {"2": "D"}}


@pytest.mark.parametrize("name", ["kunci.md", "kunci.qmd"])
def test_literal_text_does_not_guess_from_questions_or_execute_quarto(name):
    raw = ("---\ntitle: Ujian\n---\n## Soal 1\nTeks soal\n### Jawaban 1\nB\n\n"
           "## Soal 2\n### Jawaban 2\n使用公式 $F=ma$ ، العربية.\n"
           "```{python}\nJawaban 3: A\n```\n").encode()
    result = sources.read_source(raw, name, EXAM)
    assert result.answers == {"0": "B", "1": "使用公式 $F=ma$ ، العربية."}
    assert result.evidence[2][0].startswith("Baris ")
    assert result.warnings and not result.issues
    assert exchange.changes(EXAM, result.answers)[0] == {"0": "B"}


def test_ambiguous_key_does_not_default_or_move_number():
    result = sources.read_source(
        "## Soal 1\nJawaban 2: Isi\nJawaban 2: Lain\nJawaban 8: A\n".encode(), "bad.md", EXAM)
    assert not result.answers
    assert len(result.issues) >= 3
    plain = sources.read_source(b"1. B\n2. Short statement", "bad.md", EXAM)
    assert plain.answers == {"0": "B"} and plain.issues


def test_docx_uses_only_numbered_key_text_and_two_column_table():
    from docx import Document
    doc = Document()
    doc.add_paragraph("Jawaban 1: C")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Nomor"
    table.cell(0, 1).text = "Kunci"
    table.cell(1, 0).text = "2"
    table.cell(1, 1).text = "光合作用"
    blob = BytesIO()
    doc.save(blob)
    result = sources.read_source(blob.getvalue(), "kunci.docx", EXAM)
    assert result.answers == {"0": "C", "1": "光合作用"}
    assert result.evidence[2][0] == "Tabel 2, baris 2"


def test_original_pdf_text_and_scanned_photo_have_source_location(monkeypatch):
    import fitz
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((70, 80), "Jawaban 1: B")
        original = doc.tobytes()
    digital = sources.read_source(original, "kunci.pdf", EXAM)
    assert digital.answers == {"0": "B"}
    assert digital.evidence[1][0] == "Halaman 1"
    monkeypatch.setattr(sources, "_ocr", lambda _img, language: "Jawaban 2: مرحبا" if language == "ara" else "")
    blob = BytesIO()
    Image.new("RGB", (20, 20), "white").save(blob, "PNG")
    photo = sources.read_source(blob.getvalue(), "kunci.png", EXAM, "ara")
    assert photo.evidence == {2: ("Foto (OCR)", "مرحبا")}
    assert photo.warnings


def test_xlsx_simple_headers_but_never_executable_formula():
    book = Workbook()
    book.active.append(("Nomor_Soal", "Kunci_Jawaban"))
    book.active.append((1, "C"))
    book.active.append((2, "=1+1"))
    blob = BytesIO()
    book.save(blob)
    result = sources.read_workbook_source(blob.getvalue(), EXAM)
    assert result.answers == {"0": "C"} and "rumus Excel" in result.issues[0]


@pytest.mark.parametrize("header", [("Nomor Soal", "Kunci Jawaban"), ("No.", "Kunci"), ("No. Soal", "Kunci")])
def test_xlsx_explicit_numbers_stored_as_text_are_not_dropped(header):
    book = Workbook()
    book.active.append(header)
    book.active.append((" 1 ", "C"))
    book.active.append(("02", "Synthetic geography rubric"))
    book.active.append((3, "B"))
    blob = BytesIO()
    book.save(blob)
    result = sources.read_workbook_source(blob.getvalue(), EXAM)
    assert result.answers == {"0": "C", "1": "Synthetic geography rubric", "2": "B"}
    assert not result.issues


def test_xlsx_number_normalization_keeps_formula_and_duplicate_guards():
    book = Workbook()
    book.active.append(("No.", "Kunci"))
    book.active.append((1, "C"))
    book.active.append(("01", "A"))
    book.active.append(("=1+1", "Synthetic rubric"))
    book.active.append(("3.0", "B"))
    blob = BytesIO()
    book.save(blob)
    result = sources.read_workbook_source(blob.getvalue(), EXAM)
    assert len(result.issues) == 3
    assert any("berulang" in issue for issue in result.issues)
    assert set(result.answers) == {"0"}


def test_xlsx_text_number_preview_produces_review_controls_without_writing(app):
    from app.routes import teacher
    book = Workbook()
    book.active.append(("No.", "Kunci"))
    book.active.append(("1", "C"))
    blob = BytesIO()
    book.save(blob)
    blob.seek(0)
    with app.test_request_context("/teacher/exams/exam/answer-keys", method="POST", data={
        "xlsx_action": "source_preview", "workbook": (blob, "synthetic-geography.xlsx"),
    }):
        g.user_id = "teacher"
        g.user_role = "guru"
        g.user_email, g.tz_offset, g.show = "t@example.test", 7, {}
        # A preview must work without any database writer.
        reply = teacher._answer_key_workbook_post(None, EXAM)
    assert 'name="include" value="0"' in reply
    assert 'name="ticket"' in reply
    assert 'name="source_reviewed"' in reply
    assert "synthetic-geography.xlsx" in reply


def test_new_preview_never_writes_and_apply_uses_only_checked_signed_answers(app, monkeypatch):
    from app.routes import teacher

    calls = []
    class DB:
        def table(self, name):
            assert name == "exams"
            return self
        def update(self, payload):
            calls.append(payload)
            return self
        def eq(self, *_):
            return self
        def execute(self):
            return SimpleNamespace(data=[{"id": "exam"}])

    db = DB()
    monkeypatch.setattr(teacher, "_refresh_after_key_change", lambda *_: None)
    with app.test_request_context("/teacher/exams/exam/answer-keys", method="POST", data={
        "xlsx_action": "source_preview", "workbook": (BytesIO(b"Jawaban 1: B\nJawaban 2: Model"), "key.md"),
    }):
        g.user_id = "teacher"
        g.user_role = "guru"
        g.user_email, g.tz_offset, g.show = "t@example.test", 7, {}
        reply = teacher._answer_key_workbook_post(db, EXAM)
    assert not calls and 'name="include" value="0"' in reply and 'key.md' in reply
    signer = URLSafeTimedSerializer(app.secret_key, salt="answer-key-source")
    answers = {"0": "B", "1": "Model"}
    token = signer.dumps([["teacher", exchange.revision(EXAM)], answers])

    def submit(fields, actor="teacher", exam=EXAM, receipt=token):
        with app.test_request_context(method="POST", data={
            "xlsx_action": "source_apply", "ticket": receipt, **fields,
        }):
            g.user_id = actor
            return teacher._answer_key_workbook_post(db, exam)

    submit({"include": "1"})  # missing human verification
    submit({"include": "2", "source_reviewed": "yes"})  # unsigned selection
    submit({"include": "0", "source_reviewed": "yes"}, actor="other")
    active = dict(EXAM, is_published=True, start_at=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat())
    submit({"include": "0", "source_reviewed": "yes"}, exam=active)
    assert not calls
    submit({"include": "0", "source_reviewed": "yes"})
    assert len(calls) == 1
    assert json.loads(calls[0]["answer_key"]) == {"0": "B", "2": "D"}
    assert "question_rubrics" not in calls[0]


def test_ai_zip_marks_teacher_key_and_missing_questions():
    with ZipFile(exchange.export_package(EXAM)) as zip_file:
        text = zip_file.read("Kunci_Guru_Tersimpan.md").decode()
        assert "Jawaban 3\nD" in text and "kunci tersimpan: 1, 2" in text
        assert b"acuan resmi" in zip_file.read("Prompt_AI.txt")


def test_scanned_pdf_reports_ocr_origin(monkeypatch):
    import fitz
    blob = BytesIO()
    Image.new("RGB", (80, 80), "white").save(blob, "PNG")
    with fitz.open() as doc:
        page = doc.new_page(width=300, height=400)
        page.insert_image(page.rect, stream=blob.getvalue())
        raw = doc.tobytes()
    monkeypatch.setattr(sources, "_ocr", lambda _image, _language: "Answer 1: C")
    report = sources.read_source(raw, "scan.pdf", EXAM, "eng")
    assert report.answers == {"0": "C"}
    assert report.evidence[1] == ("Halaman 1 (OCR)", "C")
    assert any("OCR" in warning for warning in report.warnings)


def test_answer_key_editor_token_lookup_uses_empty_list_for_unshared_exam():
    from app.services import answer_key_sharing

    class Database:
        def table(self, name):
            assert name == "answer_key_shares"
            return self

        def select(self, columns):
            assert columns == "token"
            return self

        def eq(self, key, value):
            assert (key, value) == ("exam_id", "private-exam")
            return self

        def limit(self, amount):
            assert amount == 1
            return self

        def execute(self):
            return SimpleNamespace(data=[])

    assert answer_key_sharing.token_for_exam(Database(), "private-exam") is None
