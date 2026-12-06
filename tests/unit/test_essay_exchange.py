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
                                                        "score": 0, "comment": "",
                                                        "photos": [{"path": "private-photo.png",
                                                                    "revision": "rev",
                                                                    "transcript": "Raw OCR",
                                                                    "reviewed_transcript": "<script>安全</script>"}]}},
            ready_ids={paper["id"]},
        )
    assert 'id="essay-import"' in html
    assert 'x-text="t(&#34;Foto untuk soal ini&#34;, &#34;Photos for this question&#34;)"' in html
    assert 'data-score="50.0"' in html
    assert 'value="0" class="tap-44' in html
    assert "Teks jawaban" in html and "Sekolah" in html
    assert 'name="submission_id" value="all"' in html
    assert 'value="chi_sim"' in html and 'value="ara"' in html
    assert 'value="save_transcript"' in html and 'value="retry_ocr"' in html
    assert "&lt;script&gt;安全&lt;/script&gt;" in html
    assert "<script>安全</script>" not in html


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


def test_full_package_uses_teacher_weights_and_preserves_objective_scores():
    import json

    exam = dict(EXAM, answer_key={"1": "A"}, subject="Bahasa Arab", passing_score=75)
    paper = dict(PAPER, answers={"0": {"text": "العَرَبِيَّة"}, "1": "A"})
    rows = exchange.answer_rows(exam, [paper], "all", b"secret", [0, 1], full=True)
    with ZipFile(exchange.export_package(exam, [0, 1], rows, "# Soal", full=True)) as zipped:
        settings = json.loads(zipped.read("Pengaturan.json"))
        assert settings["total_points"] == 20
        assert settings["question_weights"]["1"] == 5
        assert "Kunci_Jawaban.md" in zipped.namelist()
        book = load_workbook(BytesIO(zipped.read("Template_Koreksi.xlsx")))
    answers = {row[1]: row for row in book["Jawaban"].iter_rows(min_row=2, values_only=True)}
    assert answers[1][2] == "العَرَبِيَّة"
    assert answers[1][5] == answers[2][5]
    assert answers[2][6] == 5
    for row in book["Saran_AI"].iter_rows(min_row=2):
        row[2].value = 12 if row[1].value == 1 else 0
        row[4].value = "Sertakan bukti dari bacaan."
        row[5].value = "TIDAK"
        row[6].value = "Progress"
        row[8].value = "PERTIMBANGKAN"
    stream = BytesIO()
    book.save(stream)
    accepted, rejected = exchange.read_import(stream.getvalue(), rows, "teacher", exam=exam)
    assert len(rejected) == 1
    assert accepted[0]["skor_saran"] == 12
    assert accepted[0]["alasan"].startswith("Progress")
    assert "PERTIMBANGKAN" in accepted[0]["anomaly"]
    changed = dict(exam, answer_key={"1": "B"})
    fresh = exchange.answer_rows(changed, [paper], "all", b"secret", [0, 1], full=True)
    assert not set(fresh).intersection(rows)


def test_teacher_can_edit_and_clear_published_decisions(app, monkeypatch):
    import inspect
    from types import SimpleNamespace

    from flask import g
    from app.routes import teacher

    paper = dict(PAPER, status="published", is_published=True)
    exam = dict(EXAM, answer_key={"1": "A"})

    class Database:
        def table(self, table):
            assert table == "submissions"
            return self

        def update(self, changes):
            self.changes = changes
            return self

        def eq(self, *_):
            return self

        def is_(self, *_):
            return self

        def execute(self):
            paper.update(self.changes)
            return SimpleNamespace(data=[paper])

    monkeypatch.setattr(teacher, "get_supabase", Database)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        exam, [], {"id": "class-a"}, [paper], None))
    monkeypatch.setattr(teacher.grading_assist, "record_score_change", lambda *_: None)
    route = inspect.unwrap(teacher.essay_review_mark)

    def save(question, **fields):
        with app.test_request_context(method="POST", data={
            "class_id": "class-a", "question": question, "submission_id": paper["id"], **fields,
        }):
            g.user_id = "teacher-a"
            assert route(EXAM["id"]).status_code == 302

    save("0", score="80", comment="Tambahkan kutipan.", category="Progress", remedial="YA")
    assert paper["final_score"] == 17
    assert paper["is_published"]
    assert paper["teacher_feedback"]["grading_decisions"]["0"]["remedial"] == "YA"
    save("1", score="100", comment="Pilihan tepat.", category="Perfect", remedial="TIDAK")
    assert paper["final_score"] == 17
    assert "1" not in paper["teacher_feedback"]["scores"]
    save("0", decision_action="clear")
    assert not paper["is_published"] and paper["final_score"] == 5
    assert "0" not in paper["teacher_feedback"]["grading_decisions"]
    assert paper["teacher_feedback"]["comments"]["1"] == "Pilihan tepat."


def test_paper_package_keeps_multiple_original_photos_and_ocr(monkeypatch):
    from types import SimpleNamespace

    from PIL import Image
    from werkzeug.datastructures import FileStorage

    from app.services import paper_answer_images as photos

    class Bucket:
        files = {}

        def upload(self, path, raw, _):
            self.files[path] = raw

        def download(self, path):
            return self.files[path]

    bucket = Bucket()
    storage = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(photos.exam_media, "ensure_bucket", lambda _: None)
    monkeypatch.setattr("pytesseract.get_languages", lambda: ["eng", "ara"])
    seen = []

    def ocr(image, *, lang, timeout, config):
        assert config == "--psm 6"
        seen.append((image.mode, lang, timeout))
        return "العربية"

    monkeypatch.setattr("pytesseract.image_to_string", ocr)
    raw = BytesIO()
    Image.new("RGB", (100, 100), "white").save(raw, format="PNG")
    files = [
        FileStorage(BytesIO(raw.getvalue()), filename="pupil-name-page-1.png"),
        FileStorage(BytesIO(raw.getvalue()), filename="pupil-name-page-2.png"),
    ]
    exam = dict(EXAM, subject="Bahasa Arab", answer_key={"1": "A"})
    images = photos.store(storage, exam, PAPER["id"], 1, files)
    assert seen == [("L", "ara", 3), ("L", "ara", 3)]
    assert [image["ocr_language"] for image in images] == ["ara", "ara"]
    assert all(image["ocr_status"] == "draft" for image in images)
    paper = dict(PAPER, answers={"_paper_submission": True},
                 teacher_feedback={"paper_images": {"1": images}})
    assert not exchange.ready_to_publish(exam, paper)
    rows = exchange.answer_rows(exam, [paper], "all", b"secret", [1], full=True)
    key = next(iter(rows))
    with ZipFile(exchange.export_package(
        exam, [1], rows, "# Soal", full=True, storage=storage,
    )) as zipped:
        assert zipped.read(f"Jawaban/{key}/paper-1.png") == raw.getvalue()
        assert zipped.read(f"Jawaban/{key}/paper-2.png") == raw.getvalue()
        assert zipped.read(f"Jawaban/{key}/paper-ocr.md").decode().count("العربية") == 2
        assert all("pupil-name" not in name and PAPER["id"] not in name for name in zipped.namelist())
        workbook = load_workbook(BytesIO(zipped.read("Template_Koreksi.xlsx")))
        assert workbook["Jawaban"]["G2"].value is None
    for address, value in {"C2": 4, "F2": "TIDAK", "G2": "Progress"}.items():
        workbook["Saran_AI"][address] = value
    blob = BytesIO()
    workbook.save(blob)
    accepted, issues = exchange.read_import(blob.getvalue(), rows, "teacher", exam=exam)
    assert not issues and accepted[0]["skor_saran"] == 4
    assert accepted[0]["model"] is None
    latest = dict(paper, teacher_feedback={"paper_images": {"1": images[1:]}})
    assert key not in exchange.answer_rows(exam, [latest], "all", b"secret", [1], full=True)


def test_paper_ocr_language_retry_and_review_preserve_originals(app, monkeypatch):
    from PIL import Image
    from types import SimpleNamespace
    from werkzeug.datastructures import FileStorage
    from app.services import paper_answer_images as photos

    source = BytesIO()
    Image.new("RGB", (100, 100), "white").save(source, format="PNG")
    raw = source.getvalue()

    class Bucket:
        files = {}

        def upload(self, path, data, _):
            self.files[path] = data

        def download(self, path):
            return self.files[path]

    bucket = Bucket()
    storage = SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket))
    monkeypatch.setattr(photos.exam_media, "ensure_bucket", lambda _: None)
    monkeypatch.setattr("pytesseract.get_languages", lambda: ["eng", "chi_sim", "ind"])
    calls = []

    def read_text(_image, *, lang, timeout, config=None):
        assert config == ("--psm 6" if lang == "chi_sim" else None)
        calls.append((lang, timeout))
        return "中文" if lang == "chi_sim" else "Bahasa"

    monkeypatch.setattr("pytesseract.image_to_string", read_text)
    exam = dict(EXAM, subject="Bahasa Arab")
    single, = photos.store(storage, exam, PAPER["id"], 1, [
        FileStorage(BytesIO(raw), filename="page.png")
    ], choice="chi_sim")
    assert calls == [("chi_sim", 3)]
    assert photos.effective_transcript(single) == "中文"
    reviewed = dict(single, reviewed_transcript="修訂文字 F = ma")
    retried = photos.retry(storage, exam, PAPER["id"], 1, reviewed, "ind")
    assert retried["transcript"] == "Bahasa"
    assert photos.effective_transcript(retried) == "修訂文字 F = ma"
    missing = photos.retry(storage, exam, PAPER["id"], 1, retried, "ara")
    assert missing["ocr_status"] == "language_unavailable"
    assert calls == [("chi_sim", 3), ("ind", 3)]
    assert photos.effective_transcript(missing) == "修訂文字 F = ma"
    assert photos.original(storage, exam["id"], PAPER["id"], 1, missing) == (raw, "image/png")

    paper = dict(PAPER, answers={"_paper_submission": True},
                 teacher_feedback={"paper_images": {"1": [missing]}})
    rows = exchange.answer_rows(exam, [paper], "all", b"secret", [1], full=True)
    key = next(iter(rows))
    with ZipFile(exchange.export_package(exam, [1], rows, "# Soal", full=True, storage=storage)) as zip_:
        assert zip_.read(f"Jawaban/{key}/paper-1.png") == raw
        transcript = zip_.read(f"Jawaban/{key}/paper-ocr.md").decode()
        assert "Teacher-reviewed transcript" in transcript and "修訂文字 F = ma" in transcript
        assert "Bahasa" not in transcript


def test_transcript_edit_requires_exact_scoped_photo_and_revision(app, monkeypatch):
    import inspect
    from types import SimpleNamespace
    from app.routes import teacher
    from app.services import paper_answer_images as photos

    photo = {"path": "paper-answers/exam-a/attempt-a/0/" + "f" * 32 + ".png",
             "transcript": "OCR draft", "ocr_language": "eng"}
    paper = dict(PAPER, status="submitted", teacher_feedback={"paper_images": {"0": [photo]},
                                                          "comments": {"0": "existing"}})

    class Query:
        def __init__(self):
            self.payloads = []
            self.filters = []
            self.applied = True

        def table(self, name):
            assert name == "submissions"
            return self

        def update(self, update):
            self.payloads.append(update)
            return self

        def eq(self, *args):
            self.filters.append(args)
            return self

        def execute(self):
            return SimpleNamespace(data=[paper] if self.applied else [])

    db = Query()
    monkeypatch.setattr(teacher, "get_supabase", lambda: db)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda _, exam, class_id: (
        EXAM, [], {"id": "class-a"} if class_id == "class-a" else None,
        [paper] if class_id == "class-a" else [], None))
    monkeypatch.setattr(photos, "discard", lambda _, items: not items or __import__("pytest").fail(
        "An edit must never delete an original photo"))
    route = inspect.unwrap(teacher.essay_review_photos)
    original = {"class_id": "class-a", "question": "0", "submission_id": PAPER["id"],
                "photo_ref": photo["path"], "photo_revision": photos.revision(photo),
                "photo_action": "save_transcript", "transcript": "مراجعة"}

    def edit(**override):
        with app.test_request_context(method="POST", data={**original, **override}):
            return route(EXAM["id"])

    assert edit(class_id="class-b")[1] == 404
    assert edit(photo_ref="wrong-photo")[1] == 404
    assert edit(photo_revision="stale")[1] == 409
    assert not db.payloads
    assert edit(transcript="x" * 12001)[1] == 422
    response = edit()
    assert response.status_code == 302
    assert db.payloads[-1]["teacher_feedback"]["paper_images"]["0"] == [
        dict(photo, reviewed_transcript="مراجعة")]
    assert db.payloads[-1]["teacher_feedback"]["comments"] == {"0": "existing"}
    assert any(name == "teacher_feedback" for name, _ in db.filters)
    db.applied = False
    assert edit()[1] == 409


def test_whole_pupil_packet_is_exported_once_and_bound_to_order_and_pupil(tmp_path, monkeypatch):
    from app.services import paper_answer_images as photos

    pages = [{"path": f"private/{i}.png", "transcript": f"Halaman {i}"} for i in (1, 2, 3)]
    first = dict(PAPER, answers={"_paper_submission": True},
                 teacher_feedback={"paper_images": {"-1": pages}})
    second = dict(first, id="attempt-b",
                  teacher_feedback={"paper_images": {"-1": [{"path": "private/b.png"}]}})
    exam = dict(EXAM, answer_key={"0": "Bukti teks", "1": "A"})
    seen = []

    def attach(_, _exam, pupil, index, packet):
        assert index == photos.PAPER_PACKET
        seen.append(pupil)
        for number, photo in enumerate(packet, 1):
            yield f"paper-{number}.png", photo["path"].encode()

    monkeypatch.setattr(photos, "attachments", attach)
    pdf = tmp_path / "source.pdf"
    import fitz
    with fitz.open() as document:
        document.new_page()
        document.save(pdf)
    rows = exchange.answer_rows(exam, [first, second], "class-a", b"secret", [0, 1], full=True)
    with exchange.export_package(exam, [0, 1], rows, "# Soal", pdf, full=True, storage=object()) as package:
        with ZipFile(package) as zipped:
            assert zipped.read("Soal_Asli.pdf") == pdf.read_bytes()
            assert b"Poin penuh jika alasan disertai bukti." in zipped.read("Kunci_Jawaban.md")
            assert b"### Jawaban 2\n\nA" in zipped.read("Kunci_Jawaban.md")
            assert len([n for n in zipped.namelist() if n.endswith(".png")]) == 4
            book = load_workbook(BytesIO(zipped.read("Template_Koreksi.xlsx")))
    assert sorted(seen) == ["attempt-a", "attempt-b"]
    references = {}
    for key, question, _answer, _maximum, attachments, alias, score in list(book["Jawaban"].values)[1:]:
        refs = attachments.splitlines()
        pupil = rows[key][0]["id"]
        references.setdefault(pupil, []).append(refs)
        assert all(ref.startswith(f"Lembar_Peserta/{alias}/") for ref in refs)
        assert question in (1, 2) and score is None
    assert references["attempt-a"][0] == references["attempt-a"][1]
    assert len(references["attempt-a"][0]) == 4  # 3 pages and one OCR document
    assert len(references["attempt-b"][0]) == 2
    assert not set(references["attempt-a"][0]) & set(references["attempt-b"][0])
    row = book["Saran_AI"][2]
    for i, value in {2: 1, 3: "Kurang bukti spesifik", 4: "Tambahkan kutipan", 5: "TIDAK"}.items():
        row[i].value = value
    xlsx = BytesIO()
    book.save(xlsx)
    imported, issues = exchange.read_import(xlsx.getvalue(), rows, "teacher", exam=exam)
    assert not issues and len(imported) == 1 and imported[0]["anomaly"] == "Kurang bukti spesifik"
    reordering = dict(first, teacher_feedback={"paper_images": {"-1": pages[::-1]}})
    ink_change = dict(first, teacher_feedback={"paper_images": {"-1": [
        dict(pages[0], teacher_ink=[[[1, 2], [200, 500]]]), *pages[1:]]}})
    before = exchange.answer_rows(exam, [first], "class-a", b"secret", [0, 1], full=True)
    moved = exchange.answer_rows(exam, [reordering], "class-a", b"secret", [0, 1], full=True)
    annotated = exchange.answer_rows(exam, [ink_change], "class-a", b"secret", [0, 1], full=True)
    assert before.keys() == annotated.keys()
    assert not set(before).intersection(moved)


def test_packet_photo_crud_and_autosave_keep_grade_and_verified_revision(app, monkeypatch):
    import inspect
    import json
    from types import SimpleNamespace

    from flask import g
    from app.routes import teacher
    from app.services import paper_answer_images as photos

    pages = [{"path": path} for path in ("page1.png", "page2.png", "page3.png")]
    pupil = dict(PAPER, status="submitted", is_published=False, final_score=None,
                 teacher_feedback={"paper_images": {"-1": pages}, "scores": {"0": 0}})
    removed = []

    class DB:
        def table(self, _):
            return self
        def update(self, changes):
            self.changes = changes
            return self
        def eq(self, *_):
            return self
        def execute(self):
            pupil.update(self.changes)
            return SimpleNamespace(data=[pupil])

    monkeypatch.setattr(teacher, "get_supabase", DB)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        EXAM, [], {"id": "class-a"}, [pupil], None))
    monkeypatch.setattr(photos, "discard", lambda _, old: removed.extend(old))
    monkeypatch.setattr(photos, "store", lambda *args: [{"path": "new.png"}])

    def request(route, *, accept=None, **data):
        headers = {"Accept": accept} if accept else {}
        with app.test_request_context(method="POST", headers=headers, data={
            "class_id": "class-a", "submission_id": pupil["id"], "question": "", **data,
        }):
            g.user_id = "teacher"
            return app.make_response(inspect.unwrap(route)(EXAM["id"]))

    revision = exchange.grading_revision(pupil["teacher_feedback"])
    fields = {"photo_ink": json.dumps({"path": pages[1]["path"], "strokes": [[[0, 4], [600, 700]]]}),
              "autosave": "1", "ink_only": "1", "revision": revision}
    assert request(teacher.essay_review_mark, **fields).json["saved"]
    assert pupil["teacher_feedback"]["scores"] == {"0": 0}
    assert pupil["status"] == "submitted" and pupil["final_score"] is None and not pupil["is_published"]
    assert request(teacher.essay_review_mark, **fields).status_code == 409
    before = photos.records(pupil["teacher_feedback"], -1)[1]
    assert before["teacher_ink"] == [[[0, 4], [600, 700]]]
    page = {"photo_ref": before["path"], "photo_revision": photos.revision(before)}
    assert request(teacher.essay_review_photos, photo_action="move_up", **page).status_code == 302
    assert photos.records(pupil["teacher_feedback"], -1)[0]["teacher_ink"] == before["teacher_ink"]
    assert request(teacher.essay_review_photos, photo_action="replace", photos=(BytesIO(b"test"), "new.png"),
                   **page).status_code == 302
    assert removed == [before]
    assert photos.records(pupil["teacher_feedback"], -1)[0] == {"path": "new.png"}
    assert request(teacher.essay_review_photos, photo_action="remove", **page).status_code == 404
    assert request(teacher.essay_review_photos, photo_action="remove", photo_ref="new.png",
                   photo_revision=photos.revision({"path": "new.png"})).status_code == 302
    assert [p["path"] for p in photos.records(pupil["teacher_feedback"], -1)] == ["page1.png", "page3.png"]
    monkeypatch.setattr(photos, "store", lambda *args: [
        {"path": "page4.png", "ocr_status": "draft", "transcript": "F = ma"},
        {"path": "page5.png", "ocr_status": "language_unavailable", "transcript": ""},
    ])
    response = request(teacher.essay_review_photos, photo_action="upload", accept="application/json",
                       photos=[(BytesIO(b"synthetic"), "page4.png"), (BytesIO(b"synthetic"), "page5.png")])
    assert response.status_code == 200 and response.json == {"saved": 2, "total": 4, "ocr_drafts": 1}
    assert "no-store" in response.headers["Cache-Control"]
    assert [p["path"] for p in photos.records(pupil["teacher_feedback"], -1)] == [
        "page1.png", "page3.png", "page4.png", "page5.png"]
    assert pupil["teacher_feedback"]["scores"] == {"0": 0}


def test_photo_ink_rejects_wrong_page_and_unbounded_coordinates():
    import pytest
    import json
    from app.services import paper_answer_images as photos
    for candidate in (
        {"path": "other.png", "strokes": []},
        {"path": "page.png", "strokes": [[[1001, 2]]]},
        {"path": "page.png", "strokes": [[[True, 2]]]},
        {"path": "page.png", "strokes": [[[5, 2]]] * 61},
    ):
        with pytest.raises(ValueError):
            photos.apply_teacher_ink([{"path": "page.png"}], [json.dumps(candidate)])


def test_ai_autofill_separates_validated_fields_from_discrepancy():
    assert exchange.editable_ai_fields({
        "status": "done", "alasan": "Progress\nPerjelas alasan.",
        "anomaly": "Bukti belum ada\nJawaban acuan · Rujukan\nRemedial · PERTIMBANGKAN\nTarget latihan · Tulis bukti\nPeriksa satuan",
    }) == {"comment": "Perjelas alasan.", "category": "Progress",
           "remedial": "PERTIMBANGKAN", "practice": "Tulis bukti\nPeriksa satuan"}
    assert exchange.editable_ai_fields({"status": "failed", "error_message": "Perlu tinjau."}) == {}


def test_student_paragraph_and_canvas_export_use_same_scoped_database_answer():
    import json
    from base64 import b64encode
    from PIL import Image
    raw = BytesIO()
    Image.new("RGB", (12, 8), "red").save(raw, format="PNG")
    png = "data:image/png;base64," + b64encode(raw.getvalue()).decode()
    entry = {"type": "essay", "text": "Mandarin: 水\n\nArabic: العربية",
             "paragraphs": [{"text": "Mandarin: 水"}, {"text": "Arabic: العربية"}],
             "pages": {"2": {"canvas": png, "textBoxes": [{"text": "Gaya", "x_pct": 0.3, "y_pct": 0.4}]}},
             }
    row = dict(PAPER, answers={"0": entry})
    exam = dict(EXAM, answer_key={"1": "A"})
    rows = exchange.answer_rows(exam, [row], "class-a", b"secret", [0], full=True)
    key = next(iter(rows))
    with exchange.export_package(exam, [0], rows, "# Soal", full=True) as package, ZipFile(package) as zip_file:
        assert zip_file.read(f"Jawaban/{key}/2.png") == raw.getvalue()
        manifest = json.loads(zip_file.read(f"Jawaban/{key}/jawaban-lengkap.json"))
        workbook = load_workbook(BytesIO(zip_file.read("Template_Koreksi.xlsx")))
    assert manifest["answer_text"] == workbook["Jawaban"]["C2"].value == "Mandarin: 水\n\nArabic: العربية\n\nGaya"
    assert manifest["canvas_files"] == {"2": f"Jawaban/{key}/2.png"}
    assert manifest["pages_zero_based"] == {"2": [{"text": "Gaya", "x_pct": 0.3, "y_pct": 0.4}]}
    assert "jawaban-lengkap.json" in workbook["Jawaban"]["E2"].value


def test_adding_paper_keeps_whole_pupil_view(app, monkeypatch):
    """Choosing a pupil in photo mode must not jump into question-zero mode."""
    import inspect
    from types import SimpleNamespace
    from app.routes import teacher

    class Result:
        def table(self, _):
            return self

        def upsert(self, payload, **_):
            assert payload["answers"] == {"_paper_submission": True}
            return self

        def execute(self):
            return SimpleNamespace(data=[{"id": "new-paper"}])

    monkeypatch.setattr(teacher, "get_supabase", Result)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        EXAM, [], {"id": "class-a", "pupils": ["pupil"]}, [], None))
    endpoint = inspect.unwrap(teacher.essay_review_add_paper)
    with app.test_request_context(method="POST", data={
        "class_id": "class-a", "student_id": "pupil", "question": "",
    }):
        reply = endpoint(EXAM["id"])
    assert reply.status_code == 302
    assert reply.location.endswith("#paper-new-paper") and "question=0" not in reply.location


def test_photo_storage_failure_gives_safe_actionable_error(monkeypatch):
    from types import SimpleNamespace
    from PIL import Image
    from werkzeug.datastructures import FileStorage
    import pytest
    from app.services import paper_answer_images as photos

    def offline(_):
        raise OSError("internal storage address")

    monkeypatch.setattr(photos.exam_media, "ensure_bucket", offline)
    monkeypatch.setattr(photos, "_available_languages", lambda: set())
    raw = BytesIO()
    Image.new("RGB", (20, 20)).save(raw, "PNG")
    with pytest.raises(ValueError, match="Foto belum tersimpan") as exc:
        photos.store(SimpleNamespace(), EXAM, PAPER["id"], -1,
                     [FileStorage(BytesIO(raw.getvalue()), filename="photo.png")])
    assert "internal storage address" not in str(exc.value)


def test_zip_transfer_disposes_each_spool_and_exports_again(app, monkeypatch):
    import inspect
    from tempfile import SpooledTemporaryFile

    from app.routes import teacher

    monkeypatch.setattr(teacher, "get_supabase", object)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        EXAM, [], {"id": "class-a"}, [], None))
    monkeypatch.setattr(exchange, "MAX_INLINE_DOWNLOAD", 2)
    spools = []

    def package(*_, **__):
        file = SpooledTemporaryFile(max_size=1)
        file.write(b"abc")
        file.seek(0)
        spools.append(file)
        return file

    monkeypatch.setattr(exchange, "export_package", package)
    route = inspect.unwrap(teacher.essay_review_package)
    with app.test_request_context(query_string={"class_id": "class-a", "inline_transfer": "1"}):
        denied = app.make_response(route("exam-a"))
        assert denied.status_code == 413 and spools[0].closed
    for _ in range(2):
        with app.test_request_context(query_string={"class_id": "class-a"}):
            response = app.make_response(route("exam-a"))
            assert response.content_length == 3
            assert response.cache_control.no_store
            iterator, _, _ = response.get_wsgi_response({"REQUEST_METHOD": "GET"})
            try:
                assert b"".join(iterator) == b"abc"
            finally:
                iterator.close()
            assert spools[-1].closed
    with app.test_request_context(query_string={"class_id": "class-a"}):
        response = app.make_response(route("exam-a"))
        iterator, _, _ = response.get_wsgi_response({"REQUEST_METHOD": "GET"})
        iterator.close()  # client disconnected before any iteration
        assert spools[-1].closed
    assert len(spools) == 4


def test_stable_package_ids_across_class_views_and_legacy_duplicate_detection():
    exam = dict(EXAM, subject="Matematika")
    stable = exchange.answer_rows(exam, [PAPER], "all", b"secret", [0],
                                  full=True, stable_scope=True)
    same = exchange.answer_rows(exam, [PAPER], "class-a", b"secret", [0],
                                full=True, stable_scope=True)
    assert stable.keys() == same.keys()
    assert not exchange.answer_rows(exam, [], "class-b", b"secret", [0],
                                    full=True, stable_scope=True)
    changed = dict(PAPER, answers={"0": {"text": "Jawaban baru"}})
    assert stable.keys().isdisjoint(exchange.answer_rows(
        exam, [changed], "class-a", b"secret", [0], full=True, stable_scope=True))
    old = exchange.answer_rows(exam, [PAPER], "all", b"secret", [0], full=True)
    with ZipFile(exchange.export_package(exam, [0], stable, "", full=True)) as package:
        book = load_workbook(BytesIO(package.read("Template_Koreksi.xlsx")))
    output = book["Saran_AI"]
    output["C2"], output["F2"] = 7, "TIDAK"
    stream = BytesIO()
    book.save(stream)
    accepted, issues = exchange.read_import(stream.getvalue(), {**stable, **old}, "teacher")
    assert len(accepted) == 1 and not issues
    output.append([next(iter(old)), 1, 8, "Rubrik", "Umpan balik", "TIDAK"])
    stream = BytesIO()
    book.save(stream)
    accepted, issues = exchange.read_import(stream.getvalue(), {**stable, **old}, "teacher")
    assert not accepted and len(issues) == 2


def test_large_package_batch_covers_each_authorized_paper_once(app, monkeypatch):
    import inspect
    from tempfile import SpooledTemporaryFile
    from app.routes import teacher

    papers = [dict(PAPER, id=f"attempt-{i}") for i in reversed(range(5))]
    monkeypatch.setattr(teacher, "get_supabase", object)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        EXAM, [], {"id": "all"}, papers, None))
    seen = []

    def package(exam, indexes, rows, *args, **kwargs):
        seen.append({row[0]["id"] for row in rows.values()})
        file = SpooledTemporaryFile()
        file.write(b"zip")
        file.seek(0)
        return file

    monkeypatch.setattr(exchange, "export_package", package)
    route = inspect.unwrap(teacher.essay_review_package)
    for part in (1, 2, 3):
        with app.test_request_context(query_string={"class_id": "all", "batch": part}):
            response = app.make_response(route("exam-a"))
            assert response.status_code == 200
            assert f"_Bagian_{part}.zip" in response.headers["Content-Disposition"]
            response.close()
    assert seen == [{"attempt-0", "attempt-1"}, {"attempt-2", "attempt-3"}, {"attempt-4"}]
    with app.test_request_context(query_string={"class_id": "all", "batch": 4}):
        assert app.make_response(route("exam-a")).status_code == 422


def test_native_package_exceeds_previous_128mb_attachment_cap(monkeypatch):
    from app.services import paper_answer_images as photos

    # 17 original 8 MiB pages distributed across three pupils. Reusing a
    # synthetic object avoids allocating 136 MiB of test data in memory.
    image = b"\xff\xd8\xff" + b"x" * (8 * 1024 * 1024 - 3)
    papers = []
    for number in range(3):
        count = 6 if number < 2 else 5
        packet = [{"path": f"{number}/{i}.jpg"} for i in range(count)]
        papers.append(dict(PAPER, id=f"attempt-{number}",
                           teacher_feedback={"paper_images": {"-1": packet}}))

    def attachments(_storage, _exam, _pupil, _scope, packet):
        for index, _ in enumerate(packet, 1):
            yield f"paper-{index}.jpg", image

    monkeypatch.setattr(photos, "attachments", attachments)
    rows = exchange.answer_rows(EXAM, papers, "all", b"secret", [0],
                                full=True, stable_scope=True)
    with exchange.export_package(EXAM, [0], rows, "", full=True, storage=object()) as package:
        with ZipFile(package) as zipped:
            original_sizes = [info.file_size for info in zipped.infolist()
                              if info.filename.endswith(".jpg")]
            assert len(original_sizes) == 17
            assert sum(original_sizes) > 128 * 1024 * 1024
            assert all(size == len(image) for size in original_sizes)
            book = load_workbook(BytesIO(zipped.read("Template_Koreksi.xlsx")))
            assert book["Saran_AI"].max_row == 4
            assert tuple(cell.value for cell in book["Saran_AI"][1]) == (
                exchange.HEADERS + exchange.FEEDBACK_HEADERS)


def test_automatic_bundle_keeps_small_zip_flat_and_splits_large_by_complete_pupil(monkeypatch):
    from random import Random
    from app.services import paper_answer_images as photos

    random = Random(12)
    payloads = {f"{n}/{i}.jpg": random.randbytes(190_000)
                for n in range(3) for i in range(2)}
    papers = [dict(PAPER, id=f"attempt-{n}", teacher_feedback={"paper_images": {
        "-1": [{"path": f"{n}/{i}.jpg"} for i in range(2)]}}) for n in range(3)]
    calls = []

    def attachments(_storage, _exam, pupil, _scope, packet):
        calls.append(pupil)
        for n, photo in enumerate(packet, 1):
            yield f"paper-{n}.jpg", payloads[photo["path"]]

    monkeypatch.setattr(photos, "attachments", attachments)

    def rows_for(cohort):
        return exchange.answer_rows(EXAM, cohort, "all", b"secret", [0, 1],
                                    full=True, stable_scope=True)

    monkeypatch.setattr(exchange, "PREFERRED_PART_BYTES", 2_000_000)
    with exchange.export_bundle(EXAM, [0, 1], papers, "Questions", None,
                                rows_for=rows_for, storage=object()) as flat:
        with ZipFile(flat) as source:
            assert "Template_Koreksi.xlsx" in source.namelist()
            assert not any(n.endswith(".zip") for n in source.namelist())
            flat_files = {n: source.read(n) for n in source.namelist()
                          if n != "Template_Koreksi.xlsx"}
            original = load_workbook(BytesIO(source.read("Template_Koreksi.xlsx")))
            expected = {r[0]: r for r in list(original["Jawaban"].values)[1:]}
    calls.clear()
    monkeypatch.setattr(exchange, "PREFERRED_PART_BYTES", 820_000)
    with exchange.export_bundle(EXAM, [0, 1], papers, "Questions", None,
                                rows_for=rows_for, storage=object()) as bundle:
        with ZipFile(bundle) as outer:
            parts = [name for name in outer.namelist() if name.endswith(".zip")]
            assert len(parts) == 2
            seen, pupils = set(), set()
            for name in parts:
                with ZipFile(BytesIO(outer.read(name))) as inner:
                    book = load_workbook(BytesIO(inner.read("Template_Koreksi.xlsx")))
                    rows = list(book["Jawaban"].values)[1:]
                    ids = {row[0] for row in rows}
                    aliases = {row[5] for row in rows}
                    assert not ids & seen and not aliases & pupils
                    seen.update(ids)
                    pupils.update(aliases)
                    assert all(expected[r[0]] == r for r in rows)
                    assert {r[0] for r in list(book["Saran_AI"].values)[1:]} == ids
                    for row in rows:
                        assert all(inner.read(path) == flat_files[path]
                                   for path in row[4].splitlines())
                    for common in ("Soal.md", "Kunci_Jawaban.md", "Pengaturan.json",
                                   "Prompt_Koreksi.md", "Grading_Prompt_EN.md"):
                        assert inner.read(common) == flat_files[common]
                    assert all(sum(row[5] == alias for row in rows) == 2 for alias in aliases)
            assert seen == set(expected)
    assert len(calls) == len(papers)  # each pupil's original fetched once
