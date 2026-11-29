from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from app.services import essay_exchange as exchange

EXAM = {"id": "exam-a", "total_questions": 2, "total_points": 20,
        "question_types": {"0": "essay_text", "1": "mcq"},
        "question_weights": {"0": 15, "1": 5},
        "question_texts": {"0": "Jelaskan alasan tokoh."},
        "question_rubrics": {"0": "Poin penuh jika alasan disertai bukti."}}
PAPER = {"id": "attempt-a", "profiles": {"full_name": "Nama Pribadi"},
         "answers": {"0": {"text": "=2+2"}, "1": "A"}}


def test_export_roundtrip_is_anonymous_and_bound_to_class_and_answer():
    rows = exchange.answer_rows(EXAM, [PAPER], "class-a", b"test-key", [0])
    key = next(iter(rows))
    package = exchange.export_package(EXAM, [0], rows, "# Bacaan")
    with ZipFile(package) as archive:
        assert archive.read("Soal.md") == b"# Bacaan"
        book = load_workbook(BytesIO(archive.read("Template_Koreksi.xlsx")))
    assert book["Jawaban"]["A2"].value == key
    assert book["Jawaban"]["C2"].data_type == "s"
    assert book["Jawaban"]["C2"].value == "=2+2"
    assert key != PAPER["id"]
    output = book["Saran_AI"]
    output["C2"], output["D2"], output["E2"], output["F2"] = 7, "Rubrik", "Umpan balik", "TIDAK"
    blob = BytesIO()
    book.save(blob)
    accepted, issues = exchange.read_import(blob.getvalue(), rows, "teacher-a")
    assert not issues
    assert accepted[0]["attempt_id"] == PAPER["id"]
    assert accepted[0]["skor_saran"] == 7
    assert accepted[0]["alasan"] == "Umpan balik"
    other = exchange.answer_rows(EXAM, [PAPER], "class-b", b"test-key", [0])
    changed = dict(PAPER, answers={"0": {"text": "Perubahan"}})
    revised = exchange.answer_rows(EXAM, [changed], "class-a", b"test-key", [0])
    for invalid in (other, revised):
        accepted, issues = exchange.read_import(blob.getvalue(), invalid, "teacher-a")
        assert not accepted and issues


def test_publication_requires_the_teacher_to_mark_each_essay_and_accepts_zero():
    assert not exchange.ready_to_publish(EXAM, PAPER)
    ready = dict(PAPER, teacher_feedback={"scores": {"0": 0}})
    assert exchange.ready_to_publish(EXAM, ready)


def test_review_page_renders_import_and_publication_controls(app):
    from flask import g, render_template

    exam = dict(EXAM, title="Ujian Fisika")
    paper = dict(PAPER, is_published=False)
    selected = {"id": "class-a", "name": "8A"}
    with app.test_request_context("/teacher/exams/exam-a/essay-review?class_id=class-a"):
        g.user_id, g.user_name, g.user_role = "teacher", "Fixture", "guru"
        g.user_email, g.tz_offset, g.show = "fixture@example.test", 7, {}
        html = render_template(
            "teacher/essay_review.html", exam=exam, school={"name": "Sekolah"},
            classes=[selected], selected=selected, papers=[paper], indexes=[0],
            context=[{"index": 0, "text": "Soal", "rubric": "Rubrik", "page": "1"}],
            question="0", essay_indexes=[0], answer_count=1, pdf_available=True,
            imported={paper["id"]: {0: {"skor_saran": 5, "poin_maks": 10,
                                         "alasan": "Perjelas bukti", "anomaly": ""}}},
            prompt=exchange.PROMPT, work={paper["id"]: {"answer": "Teks jawaban",
                                                        "score": 0, "comment": ""}},
            ready_ids={paper["id"]},
        )
    assert 'id="essay-import"' in html
    assert 'data-score="50.0"' in html
    assert 'value="0" class="tap-44' in html
    assert "Teks jawaban" in html and "Sekolah" in html
    assert 'name="submission_id" value="all"' in html


def test_import_preview_does_not_write_and_confirmation_cannot_be_reused_for_another_file(app, monkeypatch):
    import inspect
    from types import SimpleNamespace

    from flask import g
    from app.routes import teacher

    secret = app.secret_key.encode() if isinstance(app.secret_key, str) else app.secret_key
    rows = exchange.answer_rows(EXAM, [PAPER], "class-a", secret, [0])
    package = exchange.export_package(EXAM, [0], rows, "")
    with ZipFile(package) as archive:
        workbook = load_workbook(BytesIO(archive.read("Template_Koreksi.xlsx")))
    output = workbook["Saran_AI"]
    output["C2"], output["F2"] = 7, "TIDAK"

    def to_bytes():
        stream = BytesIO()
        workbook.save(stream)
        return stream.getvalue()

    original = to_bytes()
    writes = []

    class Database:
        def table(self, table):
            assert table == "ai_grading_suggestion"
            return self

        def upsert(self, data, **kwargs):
            assert kwargs["ignore_duplicates"]
            writes.extend(data)
            self.data = data
            return self

        def execute(self):
            return SimpleNamespace(data=self.data)

    monkeypatch.setattr(teacher, "get_supabase", Database)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        EXAM, [], {"id": "class-a"}, [PAPER], None))
    route = inspect.unwrap(teacher.essay_review_import)

    def post(raw, receipt=""):
        with app.test_request_context(method="POST", data={
            "class_id": "class-a", "xlsx": (BytesIO(raw), "results.xlsx"), "confirm": receipt,
        }):
            g.user_id = "teacher-a"
            return app.make_response(route("exam-a"))

    preview = post(original).get_json()
    assert preview["valid"] == 1 and not writes
    output["C2"] = 8
    assert post(to_bytes(), preview["confirm"]).status_code == 409
    assert not writes
    assert post(original, preview["confirm"]).get_json()["saved"] == 1
    assert writes[0]["skor_saran"] == 7


def test_publish_only_releases_ready_papers_in_the_selected_class(app, monkeypatch):
    import inspect
    from types import SimpleNamespace

    from flask import g
    from app.routes import teacher

    marked = dict(PAPER, student_id="student-a", status="graded", is_published=False,
                  teacher_feedback={"scores": {"0": 80}})
    waiting = dict(PAPER, id="attempt-b", student_id="student-b", status="submitted")
    writes, invalidated = [], []

    class Database:
        def table(self, table):
            assert table == "submissions"
            return self

        def update(self, value):
            self.change = value
            self.filters = {}
            return self

        def eq(self, key, value):
            self.filters[key] = value
            return self

        def execute(self):
            writes.append((self.filters, self.change))
            return SimpleNamespace(data=[{"id": self.filters["id"]}])

    monkeypatch.setattr(teacher, "get_supabase", Database)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        EXAM, [], {"id": "class-a"}, [marked, waiting], None))
    monkeypatch.setattr(teacher, "cache_delete", invalidated.append)
    monkeypatch.setattr(teacher, "_invalidate_teacher_dashboard", lambda: None)
    with app.test_request_context(method="POST", data={
        "class_id": "class-a", "submission_id": "all",
    }):
        g.user_id = "teacher-a"
        response = inspect.unwrap(teacher.essay_review_publish)("exam-a")
        assert response.status_code == 302
    assert len(writes) == 1
    assert writes[0][0]["id"] == "attempt-a"
    assert writes[0][1]["is_published"] and writes[0][1]["status"] == "published"
    assert invalidated == ["dash:student-a"]


def test_canvas_only_answer_is_linked_to_an_anonymous_image_in_the_zip(tmp_path):
    from base64 import b64encode
    from PIL import Image

    image = BytesIO()
    Image.new("RGB", (20, 10), "white").save(image, "PNG")
    raw = image.getvalue()
    canvas = "data:image/png;base64," + b64encode(raw).decode()
    paper = dict(PAPER, answers={"0": {"pages": {"0": {"canvas": canvas}}}})
    rows = exchange.answer_rows(EXAM, [paper], "class-a", b"test-key", [0])
    key = next(iter(rows))
    pdf = tmp_path / "exam.pdf"
    pdf.write_bytes(b"%PDF-fixture")
    with ZipFile(exchange.export_package(EXAM, [0], rows, "# Bacaan", pdf)) as package:
        assert package.read("Soal_Asli.pdf") == b"%PDF-fixture"
        assert b"Grade each essay" in package.read("Grading_Prompt_EN.md")
        assert b"Nilai esai" in package.read("Prompt_Koreksi.md")
        book = load_workbook(BytesIO(package.read("Template_Koreksi.xlsx")))
        filename = book["Jawaban"]["E2"].value
        assert filename == f"Jawaban/{key}/0.png"
        assert package.read(filename) == raw
        assert PAPER["id"] not in filename
        assert book["Saran_AI"]["A2"].value == key

    with ZipFile(exchange.export_package(EXAM, [0], {}, "# Bacaan", pdf)) as package:
        book = load_workbook(BytesIO(package.read("Template_Koreksi.xlsx")))
        assert book["Konteks"].max_row == 2
        assert book["Jawaban"].max_row == 1
