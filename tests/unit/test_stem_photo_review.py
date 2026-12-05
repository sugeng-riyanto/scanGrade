from pathlib import Path

from flask import render_template_string

from app.services.essay_exchange import PROMPT, PROMPT_EN
from app.services.stem_photo_review import formula_lines


def test_literals_are_not_corrected_or_rewritten():
    transcript = "heading\n  F = ma  \nV = IR\n2H₂ + O₂ → 2H₂O\nx² + 1 = 0\nx ="
    assert formula_lines(transcript, "Physics") == [
        {"line": 2, "text": "  F = ma  "},
        {"line": 3, "text": "V = IR"},
        {"line": 4, "text": "2H₂ + O₂ → 2H₂O"},
        {"line": 5, "text": "x² + 1 = 0"},
    ]


def test_plain_compound_is_not_inferred_without_chemistry_context():
    assert formula_lines("Na2SO4\nCO\nNothing legible", "Physics") == []
    for subject in ["Chemistry", "Kimia", "高中化学"]:
        assert formula_lines("Na2SO4\nCO\nNothing legible", subject) == [
            {"line": 1, "text": "Na2SO4"},
        ]
    # The OCR engine may lose the arrow or misread letters; do not repair it.
    raw_ocr = "2H2 + O2 - 2H20"
    assert formula_lines(raw_ocr, "Chemistry") == [{"line": 1, "text": raw_ocr}]
    assert formula_lines(None) == []
    assert len(formula_lines("x = 1\n" * 100)) == 8


def test_teacher_template_shows_question_only_for_question_photo_and_escapes_ocr(app):
    template = Path("app/templates/teacher/essay_review.html").read_text()
    fragment = template.split("{% if photo.get('stem_lines') %}", 1)[1].split(
        '<label class="block text-sm font-bold">', 1)[0]
    fragment = "{% if photo.get('stem_lines') %}" + fragment
    photo = {"stem_lines": formula_lines("<script>x = 1</script>")}
    with app.app_context():
        selected = render_template_string(fragment, photo=photo, stem_subject="Physics", question="2")
        packet = render_template_string(fragment, photo=photo, exam={"subject": "Physics"}, question="")
        empty = render_template_string(fragment, photo={}, exam={}, question="2")
    assert "Question context" in selected and "3 · Physics" in selected
    assert "Full paper photo" in packet and "Question context" not in packet
    assert "<script>" not in selected and "&lt;script&gt;" in selected
    assert "data-stem-photo-draft" not in empty


def test_bilingual_zip_prompts_forbid_guessing_from_key():
    assert "Jangan membetulkan atau melengkapi jawaban memakai kunci." in PROMPT
    assert "Never repair or fill in a pupil answer using the key." in PROMPT_EN
    assert all("Perlu_Tinjau = YA" in prompt for prompt in (PROMPT, PROMPT_EN))
