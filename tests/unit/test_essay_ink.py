"""Raw equation ink keeps its raster and plain-text placement separate."""
from base64 import b64encode
from io import BytesIO

from PIL import Image, PngImagePlugin

from app.services.essay_ink import (
    essay_ink_parts, essay_ink_plain_text, sanitize_essay_ink_answers,
)

ID = "a" * 32
MARKER = f"[[SGINK_{ID}]]"


def _sample(size=(20, 10), fmt="PNG", **kwargs):
    image = Image.new("RGB", size, "white")
    img = BytesIO()
    image.save(img, format=fmt, **kwargs)
    return "data:image/png;base64," + b64encode(img.getvalue()).decode("ascii")


def test_verified_raster_survives_roundtrip_inline_and_between_existing_newlines():
    src = _sample()
    for before, after in [("Sebelum ", " sesudah"), ("Baris awal\n\n", "\nBaris akhir")]:
        text = f"{before}{MARKER}{after}"
        answers = {"0": {"text": text, "paragraphs": [{"html": f"<p>{text}</p>"}],
                         "ink_inserts": {ID: src}, "pages": {"0": {"canvas": "unchanged"}}}}
        assert sanitize_essay_ink_answers(answers, '{"0":"essay_text"}') == answers
        stored = answers["0"]
        assert stored["text"] == text
        assert stored["pages"]["0"]["canvas"] == "unchanged"
        assert essay_ink_parts(stored, text) == [{"text": before}, {"src": src}, {"text": after}]
        assert essay_ink_plain_text(stored, text) == before + "[Tulisan tangan]" + after


def test_non_essay_orphan_svg_truncation_dimension_and_png_metadata_do_not_render():
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "not accepted")
    expected = _sample()
    payloads = [
        ("mcq", MARKER, expected), ("essay", "orphan", expected),
        ("essay", MARKER, "<img src=x onerror=alert(1)>"),
        ("essay", MARKER, "data:image/svg+xml;base64,PHN2Zy8+"),
        ("essay", MARKER, expected[:-12]), ("essay", MARKER, _sample((865, 13))),
        ("essay", MARKER, _sample(fmt="JPEG")), ("essay", MARKER, _sample(pnginfo=metadata)),
    ]
    for question_type, text, source in payloads:
        answer = {"text": text, "ink_inserts": {ID: source}, "paragraphs": ["never touched"]}
        assert essay_ink_parts(answer, text) == [{"text": text}] or question_type == "mcq"
        result = sanitize_essay_ink_answers({"0": answer}, {"0": question_type})["0"]
        assert result == {"text": text, "paragraphs": ["never touched"]}


def test_attempt_and_per_essay_limits_and_duplicate_presentation():
    src = _sample()
    records = {f"{i:032x}": src for i in range(7)}
    marker = lambda identifier: f"[[SGINK_{identifier}]]"
    text = " ".join(map(marker, records))
    answers = {str(n): {"text": text, "ink_inserts": dict(records)} for n in range(3)}
    sanitize_essay_ink_answers(answers, {q: "essay" for q in answers})
    assert [len(a.get("ink_inserts", {})) for a in answers.values()] == [6, 6, 0]
    token = marker(next(iter(records)))
    fragment = essay_ink_parts({"ink_inserts": records}, token * 3)
    assert fragment == [{"src": src}, {"text": token * 2}]
