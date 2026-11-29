"""Check the real ZIP/XLSX handoff with mixed question types."""
from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from app.services import answer_key_exchange as exchange
from app.services import question_types as qt


def _exam():
    types = (qt.MCQ, qt.MCQ_MULTI, qt.MATCH, qt.COMPLEX_MULTIPLE_CHOICE,
             qt.ESSAY, qt.NUMERIC, qt.MATRIX, qt.DRAG_DROP, qt.TRUE_FALSE)
    return {
        "id": "exam-1",
        "total_questions": len(types),
        "question_types": dict(zip(map(str, range(len(types))), types)),
        "question_texts": {"0": "Pilih jawabannya."},
        "answer_key": {
            "2": {"pairs": [{"left": "1", "right": "A"}, {"left": "2", "right": "B"}],
                  "extra": ["C"]},
            "3": {"categories": ["Ya", "Tidak"], "statements": ["One", "Two"], "key": [0, 1]},
            "5": {"mode": "number", "value": 9, "tolerance": 0.25},
            "6": {"columns": ["Ya", "Tidak"], "mode": "single",
                  "rows": [{"text": "One", "key": [0]}]},
            "7": {"order": ["A", "A", "B"], "extra": ["C"]},
        },
    }


def _save(book):
    result = BytesIO()
    book.save(result)
    return result.getvalue()


def test_export_includes_original_pdf_and_import_preserves_question_structure(tmp_path):
    exam = _exam()
    pdf = tmp_path / "ujian.pdf"
    original_pdf = b"%PDF-1.7\nOriginal exam bytes"
    pdf.write_bytes(original_pdf)
    pdf.with_suffix(".md").write_text("# Markdown hasil unggahan", encoding="utf-8")
    with ZipFile(exchange.export_package(exam, pdf)) as package:
        assert package.read("Soal_Asli.pdf") == original_pdf
        assert b"Soal_Asli.pdf" in package.read("Prompt_AI.txt")
        assert package.read("Soal.md").decode() == "# Markdown hasil unggahan"
        assert "Pilih jawabannya." in package.read("Konteks.md").decode()
        assert package.read("Prompt_AI.txt").decode() == exchange.PROMPT
        book = load_workbook(BytesIO(package.read("Template_Kunci.xlsx")))
    sheet = book[exchange.SHEET]
    for row, answer in enumerate(("B", "A,C", "[3,1]", "[2,1]", "Jawaban acuan", 9.5,
                                  "[[2]]", "[4,2,1]", "SALAH"), 2):
        sheet.cell(row, 5, answer)

    answers, issues = exchange.read_import(_save(book), exam)
    assert not issues
    keys, rubrics, preview = exchange.changes(exam, answers)
    assert [number for number, _ in preview] == list(range(1, 10))
    assert rubrics == {"4": "Jawaban acuan"}
    assert keys["0"] == "B" and keys["1"] == ["A", "C"]
    assert qt.match_pairs(keys["2"]) == (("1", "C"), ("2", "A"))
    assert qt.pgk_key(keys["3"]) == (1, 0)
    assert qt.numeric_tolerance(keys["5"]) == 0.25
    assert qt.matrix_rows(keys["6"])[0]["key"] == [1]
    assert keys["8"] == "false"
    for index in ("2", "3", "6", "7"):
        qtype = exam["question_types"][index]
        assert qt.public_options(qtype, exam["answer_key"][index]) == qt.public_options(qtype, keys[index])


def test_import_rejects_wrong_revision_wrong_type_duplicate_and_formula():
    exam = _exam()
    with ZipFile(exchange.export_package(exam)) as package:
        assert "Soal_Asli.pdf" not in package.namelist()
        book = load_workbook(BytesIO(package.read("Template_Kunci.xlsx")))
    sheet = book[exchange.SHEET]
    sheet["E2"] = "=2+2"
    sheet["C3"] = qt.ESSAY
    sheet.append([cell.value for cell in sheet[4]])
    raw = _save(book)
    answers, issues = exchange.read_import(raw, exam)
    assert not answers
    assert len(issues) == 4
    assert all(word in " ".join(issues) for word in ("rumus", "tipe", "berulang"))

    exam["question_texts"]["0"] = "Soal telah diganti."
    answers, issues = exchange.read_import(raw, exam)
    assert not answers
    assert len(issues) == 10
    assert all("versi lain" in issue for issue in issues)


def test_english_package_returns_a_different_workbook_name_with_the_same_import_contract():
    exam = _exam()
    with ZipFile(exchange.export_package(exam, language="en")) as package:
        prompt = package.read("Prompt_AI.txt").decode()
        assert "Answer_Key_EN.xlsx" in prompt
        assert "in English" in prompt
        book = load_workbook(BytesIO(package.read("Answer_Key_Template.xlsx")))
    book[exchange.SHEET]["E2"] = "D"
    answers, issues = exchange.read_import(_save(book), exam)
    assert answers == {"0": "D"}
    assert not issues


def test_template_tracks_saved_order_and_all_editor_modes():
    exam = _exam()
    exam["question_types"].update({"9": qt.ORDER, "10": qt.NUMERIC,
                                   "11": qt.COMPLEX_MULTIPLE_CHOICE, "12": qt.MATRIX})
    exam["answer_key"].update({
        "9": {"order": ["A", "B"]},
        "10": {"mode": "text", "accepted": ["air"]},
        "11": {"select": "multi", "statements": ["One", "Two"], "key": [0]},
        "12": {"columns": ["A", "B"], "mode": "multi",
               "rows": [{"text": "One", "key": [0]}]},
    })
    exam["total_questions"] = 13
    types = exam["question_types"]
    types["0"], types["8"] = types["8"], types["0"]
    book = load_workbook(exchange.export_workbook(exam, "en"))
    rows = list(book[exchange.SHEET].values)
    assert rows[0][:5] == exchange.HEADERS
    assert [(row[1], row[2]) for row in rows[1:]] == [
        (index + 1, types[str(index)]) for index in range(13)]
    assert all(row[4] is None for row in rows[1:])
    assert "[[1],[2]]" in rows[7][3]
    assert "[[1],[2,3]]" in rows[13][3]
    assert '"chips": ["A", "B"]' in rows[10][5]
    assert '"mode": "text"' in rows[11][5]
    assert '"select": "multi"' in rows[12][5]

    sheet = book[exchange.SHEET]
    for number, answer in {1: "BENAR", 9: "B", 10: "[2,1]", 11: '["water"]',
                           12: "[2]", 13: "[[1,2]]"}.items():
        sheet.cell(number + 1, 5, answer)
    answers, issues = exchange.read_import(_save(book), exam)
    assert not issues
    assert set(answers) == {"0", "8", "9", "10", "11", "12"}
