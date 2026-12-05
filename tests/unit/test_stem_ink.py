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
    const {component, recognize, transcribe} = require(process.argv[1]);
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
    const shift = (glyph, x, y=0) => glyph.map(stroke => stroke.map(([sx,sy]) => [x+sx/25,y+sy/25]));
    const state = component();
    state.strokes = [...shift(two,.1), ...shift(plus,.65), ...shift(one,1.2), ...shift(equals,1.45)];
    state.guessInk();
    assert.equal(state.draft, '2+1=');
    assert.equal(state.notation, '2+1=', 'does not complete or solve the equation');
    state.editDraft();
    state.draft = '2 + 1 = 3';
    state.strokes.push(...shift(plus,2));
    state.guessInk();
    assert.equal(state.draft, '2 + 1 = 3', 'do not overwrite a corrected draft');
    state.useGuess();
    assert.equal(state.draft, '2+1=+');
    const fraction = [...shift(two,.35,.01), [[.20,.45],[.90,.45]], ...shift(one,.40,.50)];
    assert.deepEqual(transcribe(fraction, 'fraction'), {first:'2',second:'1'});
    assert.deepEqual(transcribe(shift(two,.35), 'fraction'), {first:'□',second:'□'});
    state.structure = 'fraction';
    state.strokes = fraction;
    state.guessInk();
    assert.equal(state.notation, '(2) / (1)');
    state.manual = true;
    state.second = '□';
    assert.equal(state.notation, '');
    state.second = 'x+1';
    assert.equal(state.notation, '(2) / (x+1)');
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)


@pytest.mark.skipif(not NODE, reason="Node.js not installed")
def test_handwritten_stem_transcription_uses_geometry_not_formula_completion():
    code = r"""
    const assert = require('node:assert/strict');
    const {transcribe, component} = require(process.argv[1]);
    // Synthetic strokes, deliberately slanted and split where hands lift.
    const E = [[[.13,.25],[.13,.47],[.15,.65],[.23,.74],[.34,.73],[.55,.59]],
        [[.10,.26],[.28,.23],[.43,.16]],[[.15,.58],[.26,.46],[.37,.44]]];
    const equals = [[[.68,.42],[.84,.40],[1.01,.39]],[[.73,.57],[.82,.54],[.95,.55]]];
    const m = [[[1.23,.61],[1.25,.33]],[[1.24,.42],[1.29,.35],[1.33,.38],[1.35,.55],
        [1.38,.39],[1.43,.34],[1.48,.38],[1.51,.61]]];
    const c = [[[1.85,.34],[1.77,.33],[1.68,.36],[1.60,.43],[1.58,.50],[1.62,.56],
        [1.72,.60],[1.89,.60]]];
    const two = [[[1.98,.23],[1.98,.20],[2.02,.21],[2.03,.24],[2.00,.29],[1.97,.38],
        [2.07,.35],[2.16,.33]]];
    const strokes = [...E,...equals,...m,...c,...two];
    assert.equal(transcribe(strokes,'line').first, 'E=mc²');
    assert.equal(transcribe([...m,...c,...two],'line').first, 'mc²');
    assert.equal(transcribe([...c,...two.map(s => s.map(([x,y]) => [x,y+.23]))],'line').first,'c2');
    assert.equal(transcribe(strokes.slice(0,-1),'line').first,'E=mc');
    assert.equal(transcribe([...c,[[2.01,.25]]],'line').first,'c□');
    const state = component();
    state.strokes = strokes;
    state.guessInk();
    assert.equal(state.draft,'E=mc²');
    assert.equal(state.inserted,false);
    state.editDraft();
    state.draft = 'E = mc^2';
    state.guessInk();
    assert.equal(state.draft,'E = mc^2');
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)


def test_controls_use_current_essay_writer_and_are_local():
    form = (ROOT / "app/templates/student/take_exam.html").read_text(encoding="utf-8")
    partial = (ROOT / "app/templates/student/_stem_ink.html").read_text(encoding="utf-8")
    assert "include \"student/_stem_ink.html\"" in form
    assert "asset_v('js/stem-ink.js')" in form
    assert "insertStemDraft(i, notation)" in partial
    assert "qKind(i) === 'essay'" in partial
    assert partial.count("<canvas ") == 1
    assert "insertStemAnnotation(i, notation)" in partial
    assert "data-stem-auto-detect" in partial and 'sgStemInk({ auto: false })' in partial
    assert partial.index("data-stem-annotation-draft") < partial.index("data-stem-draft-controls")
    assert "recognitionTimer !== null || pointer !== null" in partial
    assert "this.currentQ !== i" in form
    assert "this.onTextBoxInput(i);" in form
    assert "escaped.append(document.createTextNode(line));" in form
    assert "fetch(" not in JS.read_text(encoding="utf-8")


@pytest.mark.skipif(not NODE, reason="Node.js not installed")
def test_multiline_auto_detect_is_opt_in_and_keeps_each_row():
    code = r"""
    const assert = require('node:assert/strict');
    const {component, transcribe} = require(process.argv[1]);
    const top = [[[.1,.12],[.26,.12]]];
    const middle = [[[.1,.45],[.22,.45]],[[.1,.50],[.22,.50]]];
    const bottom = [[[.2,.77],[.2,.91]]];
    const strokes = [...bottom, ...top, ...middle]; // handwriting order can differ from page order
    assert.deepEqual(transcribe(strokes, 'multiline'), {first:'−\n=\n1',second:''});
    assert.equal(transcribe([...bottom,...top], 'multiline').first, '−\n1');
    assert.equal(transcribe([[[.1,.30],[.12,.39]]], 'multiline').first, '□\n□');

    const state = component({auto:false});
    state.structure = 'multiline';
    state.strokes = strokes;
    state.guessInk();
    assert.equal(state.draft,'');
    assert.equal(state.recognitionTimer,null);
    state.toggleAutoDetect();
    assert.equal(state.notation,'−\n=\n1');
    assert.equal(state.inserted,false);
    state.editDraft();
    state.draft = '2H₂ + O₂ → 2H₂O\nΔH < 0';
    state.guessInk();
    assert.equal(state.notation,'2H₂ + O₂ → 2H₂O\nΔH < 0');
    state.recognitionTimer = setTimeout(() => { throw Error('paused recognition ran'); }, 10);
    state.toggleAutoDetect();
    assert.equal(state.recognitionTimer,null);
    assert.equal(state.notation,'2H₂ + O₂ → 2H₂O\nΔH < 0');
    state.draft = '2H₂ + □\nΔH < 0';
    assert.equal(state.notation,'');
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)
