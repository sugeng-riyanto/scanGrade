"""Status palette legibility is independent of the correctness of a response."""
from pathlib import Path
import re

SOURCE = (Path(__file__).resolve().parents[2] / "app/templates/student/take_exam.html").read_text(encoding="utf-8")


def _luminance(hex_color):
    values = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
    return sum(a * b for a, b in zip(linear, (.2126, .7152, .0722)))


def _ratio(a, b):
    low, high = sorted(map(_luminance, (a, b)))
    return (high + .05) / (low + .05)


def test_light_and_dark_palette_meet_text_and_border_contrast():
    light = SOURCE.split(".sg-exam {", 1)[1].split("}", 1)[0]
    dark = SOURCE.split(".dark .sg-exam {", 1)[1].split("}", 1)[0]
    values = dict(re.findall(r"--exam-([a-z-]+):\s*(#[0-9a-f]{6})", light))
    refs = dict(re.findall(r"--exam-([a-z-]+):\s*var\(--exam-([a-z-]+)\)", dark))
    assert set(refs) == {k for k in values if not k.startswith("dark-")}
    for props in (values, {name: values[ref] for name, ref in refs.items()}):
        for state in ("empty", "answered", "selected"):
            assert _ratio(props[f"{state}-fg"], props[f"{state}-bg"]) >= 4.5
            assert _ratio(props[f"{state}-border"], props[f"{state}-bg"]) >= 3
            assert _ratio(props["current-outline"], props[f"{state}-bg"]) >= 3


def test_question_state_has_a_symbol_and_accessible_status():
    grid = SOURCE.split('class="exam-question-grid', 1)[1].split('</button>', 1)[0]
    assert ':aria-current="currentQ === i' in grid
    assert "t('Belum dijawab','Unanswered')" in grid
    assert 'class="q-answer-mark"' in grid and 'aria-hidden="true">✓' in grid
    assert "answered[i] ? '' : 'hidden'" in grid
