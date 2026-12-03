"""Run the shipped local recognizer, not a second implementation."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "app/static/js/stem-ink.js"
NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="Node.js not installed")
def test_written_equation_is_a_correctable_draft_only():
    code = r"""
    const assert = require('node:assert/strict');
    const {component, recognize} = require(process.argv[1]);
    const two = [[[1,2],[4,0],[7,0],[9,1],[9,3],[6,5],[1,7],[0,8],[9,8]]];
    const plus = [[[0,5],[9,5]],[[5,0],[5,9]]];
    const equals = [[[0,3],[9,3]],[[0,6],[9,6]]];
    const one = [[[5,2],[5,8]]];
    const triangle = [[[5,1],[0,9],[9,9],[5,1]]];
    const divide = [[[1,5],[8,5]],[[4,1],[5,1]],[[4,9],[5,9]]];
    assert.equal(recognize(triangle), 'Δ');
    assert.equal(recognize(divide), '÷');
    assert.equal(recognize([[[1,5],[4,5],[8,5]]]), '−');
    assert.equal(recognize([[[0,0]]]), '□');
    assert.equal(recognize([[[0,1],[9,8]],[[9,1],[0,8]]]), '□');
    assert.equal(recognize(plus.map(s => s.slice().reverse().map(([x,y]) => [3*x+4,3*y+4])).reverse()), '+');
    const state = component();
    [two, plus, one, equals].forEach((strokes, i) => state.cells[i] = strokes);
    state.guessLine();
    assert.equal(state.draft, '2+1=');
    state.manual = true;
    state.draft = '2 + 1 = 3';
    state.cells[4] = plus;
    state.guessLine();
    assert.equal(state.draft, '2 + 1 = 3');
    state.useGuess();
    assert.equal(state.draft, '2+1=+');
    state.cells = Array.from({length: 12}, () => []);
    state.structure = 'fraction';
    state.cells[0] = two;
    state.cells[6] = one;
    state.guessLine();
    assert.equal(state.notation, '(2) / (1)');
    state.manual = true;
    state.second = '□';
    assert.equal(state.notation, '');
    state.second = 'x+1';
    assert.equal(state.notation, '(2) / (x+1)');
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)


def test_controls_use_current_essay_writer_and_are_local():
    form = (ROOT / "app/templates/student/take_exam.html").read_text(encoding="utf-8")
    partial = (ROOT / "app/templates/student/_stem_ink.html").read_text(encoding="utf-8")
    assert "include \"student/_stem_ink.html\"" in form
    assert "asset_v('js/stem-ink.js')" in form
    assert "insertStemDraft(i, notation)" in partial
    assert "qKind(i) === 'essay'" in partial
    assert "this.currentQ !== i" in form
    assert "this.onTextBoxInput(i);" in form
    assert "escaped.textContent = text;" in form
    assert "fetch(" not in JS.read_text(encoding="utf-8")
