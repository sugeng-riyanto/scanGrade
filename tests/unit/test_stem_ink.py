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
    assert "insertStemDraft(i, notation, stemsOwnLine ===" in partial
    assert "insertStemHandwriting(i, $refs.notationPad, strokes" in partial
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


@pytest.mark.skipif(not NODE, reason="Node.js not installed")
def test_basic_chemistry_geometry_keeps_case_digits_and_ambiguity():
    code = r"""
    const assert = require('node:assert/strict');
    const {recognize, transcribe, component} = require(process.argv[1]);
    const H = [
        [[.55,.17],[.54,.28],[.55,.41],[.55,.53]],
        [[.84,.16],[.84,.29],[.83,.42],[.83,.54]],
        [[.55,.34],[.67,.35],[.83,.35]],
    ];
    const N = [
        [[.08,.54],[.08,.36],[.09,.16]],
        [[.09,.17],[.17,.24],[.27,.37],[.42,.52]],
        [[.42,.53],[.42,.33],[.43,.17]],
    ];
    const three = [
        [[.90,.46],[.95,.43],[1.02,.43],[1.06,.48],[1.01,.51],[.97,.52],
            [1.04,.54],[1.07,.59],[1.02,.63],[.96,.64],[.90,.62]],
    ];
    const two = [
        [[.91,.48],[.94,.45],[1.00,.44],[1.06,.47],[1.07,.50],[1.02,.54],[.96,.57],
            [.91,.62],[.90,.63],[1.08,.63]],
    ];
    const rounded = [[[1.37,.17],[1.27,.19],[1.21,.25],[1.18,.35],[1.21,.46],[1.27,.51],
        [1.40,.52],[1.47,.44],[1.50,.33],[1.47,.24],[1.40,.17],[1.37,.17]]];
    const narrow = [[[1.34,.16],[1.28,.20],[1.23,.29],[1.22,.38],[1.25,.47],[1.31,.53],
        [1.39,.51],[1.43,.45],[1.45,.35],[1.43,.24],[1.38,.17],[1.34,.16]]];
    const arrow = [
        [[.15,.36],[.35,.36],[.54,.35]],[[.42,.25],[.53,.35],[.42,.45]]
    ];
    const lift = (strokes, dy) => strokes.map(line => line.map(([x,y]) => [x,y+dy]));
    const shift = (strokes, dx) => strokes.map(line => line.map(([x,y]) => [x+dx,y]));
    const lowerH = [
        [[.30,.12],[.29,.28],[.28,.55]],
        [[.29,.38],[.33,.32],[.38,.29],[.45,.30],[.50,.36],[.50,.54]],
    ];
    const handwriting = strokes => strokes.map((line,k) => line.map(([x,y],i) =>
        [x + (y-.36)*.07 + Math.sin(i+k*2)*.004, .04 + y*.91 + Math.cos(i*1.5+k)*.003]).reverse()).reverse();
    for (const style of [strokes => strokes, handwriting]) {
        assert.equal(recognize(style(H)), 'H');
        assert.equal(recognize(style(N)), 'N');
        assert.equal(recognize(style(arrow)), '→');
        assert.ok(['h','□'].includes(recognize(style(lowerH))), 'a lowercase arch is not uppercase H');
        assert.equal(recognize(style(rounded)), '□', 'a round loop never chooses O or zero');
        assert.equal(recognize(style(narrow)), '□', 'a narrow loop remains ambiguous too');
        assert.deepEqual(transcribe(style([...N,...H,...three]), 'line'), {first:'NH₃',second:''});
        const incompleteReaction = [...N,...H,...three,...shift(arrow,1.05),...shift(N,1.60),...shift(two,1.20)];
        assert.equal(transcribe(style(incompleteReaction), 'line').first, 'NH₃→N₂',
            'recognize the supplied glyphs without balancing or adding products');
        assert.equal(transcribe(style([...H,...two,...rounded]), 'line').first, 'H₂□', 'no guessed oxygen');
        assert.equal(transcribe(style([...H,...lift(two,-.10)]), 'line').first, 'H2');
        assert.equal(transcribe(style([...H,...lift(two,-.35)]), 'line').first, 'H²');
        assert.equal(transcribe(style([...H,...lift(two,-.015)]), 'line').first, 'H□', 'a borderline offset is not decided by formula context');
    }
    const state = component({auto:false});
    state.strokes = [...H,...two,...rounded];
    state.toggleAutoDetect();
    assert.equal(state.draft,'H₂□');
    assert.equal(state.notation,'');
    state.editDraft();
    state.draft='H₂O';
    state.guessInk();
    assert.equal(state.notation,'H₂O');
    assert.equal(state.inserted,false);
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)


@pytest.mark.skipif(not NODE, reason="Node.js not installed")
def test_canvas_history_replays_pointer_strokes_and_undoes_clear_without_erasing_typed_text():
    code = r"""
    const assert = require('node:assert/strict');
    const {component} = require(process.argv[1]);
    const state = component({auto: false});
    const canvas = {width:864,height:288,setPointerCapture(){},
        getBoundingClientRect(){return {left:10,top:20,width:360,height:120};},
        getContext(){return {beginPath(){},moveTo(){},lineTo(){},stroke(){},clearRect(){}};}};
    state.$refs = {notationPad:canvas};
    const evt = x => ({pointerId:1,button:0,currentTarget:canvas,clientX:x,clientY:35});
    const stroke = x => {state.startInk(evt(x));state.moveInk(evt(x+12));state.endInk(evt(x+12));};
    const snapshot = () => JSON.stringify(state.strokes);
    stroke(20); const one = snapshot();
    stroke(70); const both = snapshot();
    state.undoInk(); assert.equal(snapshot(),one);
    state.redoInk(); assert.equal(snapshot(),both);
    state.draft = 'E = mc²'; state.editDraft(); state.inserted = true;
    state.clearInk(); assert.equal(state.strokes.length,0);
    assert.equal(state.draft,'E = mc²');
    assert.equal(state.inserted,true, 'same typed equation must not re-enable duplicate insertion');
    state.undoInk(); assert.equal(snapshot(),both);
    state.redoInk(); assert.equal(state.strokes.length,0);
    state.undoInk(); state.undoInk(); assert.equal(snapshot(),one);
    stroke(100); const branched = snapshot();
    assert.equal(state.futureInk.length,0);
    state.redoInk(); assert.equal(snapshot(),branched);
    state.startInk(evt(150));
    const active = snapshot();
    state.undoInk(); state.redoInk(); state.clearInk();
    assert.equal(snapshot(),active);
    state.endInk(evt(150));
    assert.equal(state.draft,'E = mc²');
    canvas.getClientRects = () => [1];
    const beforeKeys = snapshot();
    const key = (key, extra={}) => {
        let stopped = 0;
        state.canvasKey({key, target:canvas, currentTarget:canvas,
            preventDefault(){stopped++;}, stopPropagation(){stopped++;}, ...extra});
        return stopped;
    };
    assert.equal(key('z',{ctrlKey:true,target:{}}),0);
    assert.equal(key('z',{ctrlKey:true,isComposing:true}),0);
    assert.equal(key('z',{ctrlKey:true,altKey:true}),0);
    assert.equal(key('z'),0);
    assert.equal(snapshot(),beforeKeys);
    assert.equal(key('Delete'),2); assert.equal(state.strokes.length,0);
    assert.equal(key('z',{ctrlKey:true}),2); assert.equal(snapshot(),beforeKeys);
    assert.equal(key('y',{ctrlKey:true}),2); assert.equal(state.strokes.length,0);
    assert.equal(key('z',{metaKey:true}),2); assert.equal(snapshot(),beforeKeys);
    assert.equal(key('z',{metaKey:true,shiftKey:true}),2); assert.equal(state.strokes.length,0);
    canvas.getClientRects = () => [];
    assert.equal(key('z',{ctrlKey:true}),0); assert.equal(state.strokes.length,0);
    assert.equal(state.draft,'E = mc²');
    const auto = component(); auto.$refs = state.$refs;
    auto.startInk(evt(20)); auto.moveInk(evt(70)); auto.endInk(evt(70)); auto.guessInk();
    const autoDraft = auto.draft;
    assert.notEqual(autoDraft,'');
    auto.clearInk(); assert.equal(auto.draft,'');
    auto.undoInk(); assert.equal(auto.draft,autoDraft);
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)


@pytest.mark.skipif(not NODE, reason="Node.js not installed")
def test_three_lane_near_touching_equations_remain_editable_literal_transcriptions():
    code = r"""
    const assert = require('node:assert/strict');
    const {component,transcribe,recognize} = require(process.argv[1]);
    // Independently sketched polylines; no real student image or sample input.
    const draw=(glyph,x,y,w,h)=>glyph.map(s=>s.map(([u,v])=>[x+u*w,y+v*h]));
    const two=[[[0,.22],[.14,.05],[.43,0],[.78,.04],[.94,.20],[.83,.38],[.56,.57],[.19,.83],[.04,.98],[.60,1],[1,.95]]];
    const x=[[[0,0],[.42,.40],[.81,.83],[1,1]],[[.94,.05],[.65,.48],[.30,.78],[.12,.99]]];
    const plus=[[[0,.52],[.50,.53],[1,.47]],[[.48,0],[.50,.42],[.55,1]]];
    const one=[[[.0,.23],[.64,0],[.73,.37],[.80,.73],[.83,1]]];
    const E=[[[.04,0],[.03,.45],[0,1]],[[.04,.04],[.56,.01],[1,0]],[[.02,.48],[.50,.48],[.85,.44]],[[.02,.96],[.50,.95],[1,1]]];
    const equals=[[[0,.04],[.50,.01],[1,0]],[[.08,1],[.60,.99],[1,.94]]];
    const m=[[[0,1],[.01,.11],[.12,.03],[.25,0],[.40,.10],[.48,.46],[.49,.98],[.49,.47],[.58,.11],[.74,.02],[.88,.09],[.97,.42],[1,.98]]];
    const c=[[[1,.13],[.77,.00],[.44,.03],[.18,.20],[.04,.44],[0,.64],[.14,.86],[.44,1],[.78,.96],[.96,.81]]];
    const rows=[
    [...draw(two,.08,.07,.11,.12),...draw(x,.192,.10,.048,.089),...draw(plus,.242,.104,.082,.083),...draw(one,.327,.072,.044,.119)],
    [...draw(x,.09,.480,.06,.088),...draw(two,.145,.435,.044,.052)],
    [...draw(E,.08,.742,.105,.114),...draw(equals,.188,.779,.073,.033),...draw(m,.263,.772,.097,.085),...draw(c,.363,.781,.061,.075),...draw(two,.420,.754,.034,.043)]
    ];
    const expected = '2x+1\nx²\nE=mc²';
    assert.equal(transcribe(rows.flat(),'multiline').first,expected);
    assert.equal(transcribe(rows.map((r,i)=>i === 2 ? r.slice(0,-1) : r).flat(),'multiline').first,
        '2x+1\nx²\nE=mc', 'do not add the missing raised digit from a known equation');
    const shiftedRow = dy => rows.flatMap((row, i) => i ? row :
        row.map(stroke => stroke.map(([x,y]) => [x,y+dy])));
    assert.equal(transcribe(shiftedRow(.16),'multiline').first,expected,
        'a shallow overhang stays with the same equation, without clipping ink');
    assert(transcribe(shiftedRow(.215),'multiline').first.includes('□'),
        'substantial overlaps are not assigned to a row confidently');
    let exact = 0;
    for (const size of [.65,.8,1,1.20]) for (const tilt of [-.10,-.04,.04,.10])
    for (const aspect of [.72,.90,1.10]) for (const drift of [-.025,0,.025]) {
        const styled = rows.flatMap((row,index) => row.map((stroke,j) => stroke.map(([x,y],i) => {
            const center = (index+.5)/3;
            return [.06+x*size*aspect+tilt*(y-center)*size+.0008*Math.cos(i+j),
                center+(y-center)*size+drift+.001*Math.sin(i+j)];
        })));
        const actual = transcribe(styled,'multiline').first;
        if (actual === expected) exact++;
        else assert(actual.includes('□'), 'a varied style should not silently turn an equals-sign into an arrow');
    }
    assert(exact >= 30, 'conservative rejection must not erase all normal recognition');
    const pi = [[[2,2],[9,2]],[[4,2],[3,8]],[[7,2],[7,8]]];
    assert.equal(recognize(pi),'π','a true pi is not a four-stroke open E');
    const w = 390, h = 130;
    const canvas = {width:864,height:288,setPointerCapture(){},
        getBoundingClientRect(){return {left:20,top:45,width:w,height:h};},
        getContext(){return {beginPath(){},moveTo(){},lineTo(){},stroke(){},clearRect(){}};}};
    for (const scale of [.72,.86,1,1.18]) for (const jitter of [0,.001]) {
        const styled = rows.flatMap((row,l) => row.map((stroke,j)=>stroke.map(([x,y],i)=>{
            const center=(l+.5)/3;
            return [.035+x*scale+(y-center)*.025+Math.sin(i+j)*jitter,
                center+(y-center)*scale+Math.cos(i+j)*jitter];
        }).reverse()).reverse());
        const state = component({auto:false});
        state.$refs={notationPad:canvas};
        state.structure='multiline';
        const pointer=([x,y])=>({pointerId:7,button:0,currentTarget:canvas,
            clientX:20+x*w/3,clientY:45+y*h});
        for (const stroke of styled) {
            state.startInk(pointer(stroke[0]));
            for (const p of stroke.slice(1)) state.moveInk(pointer(p));
            state.endInk(pointer(stroke.at(-1)));
        }
        state.toggleAutoDetect();
        assert.equal(state.notation,expected,`scale ${scale}, jitter ${jitter}`);
    }
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)


@pytest.mark.skipif(not NODE, reason="Node.js not installed")
def test_fraction_preserves_positioned_digits_on_both_rows():
    code = r"""
    const assert = require('node:assert/strict');
    const {component, transcribe} = require(process.argv[1]);
    const draw = (glyph, x, y, w, h) => glyph.map(s => s.map(([u,v]) => [x+u*w,y+v*h]));
    const x = [[[0,0],[.42,.40],[.81,.83],[1,1]],[[.94,.05],[.65,.48],[.30,.78],[.12,.99]]];
    const two = [[[0,.22],[.14,.05],[.43,0],[.78,.04],[.94,.20],[.83,.38],[.56,.57],
        [.19,.83],[.04,.98],[.60,1],[1,.95]]];
    const numerator = [...draw(x,.20,.235,.08,.115), ...draw(two,.29,.175,.06,.067)];
    const bar = [[.12,.45],[.50,.45]];
    const denominator = y => [...draw(x,.20,.59,.08,.115), ...draw(two,.29,y,.055,.07)];
    const fraction = y => [...numerator,bar,...denominator(y)];
    assert.deepEqual(transcribe(fraction(.54),'fraction'), {first:'x²',second:'x²'});
    assert.deepEqual(transcribe(fraction(.67),'fraction'), {first:'x²',second:'x₂'});
    assert.deepEqual(transcribe(fraction(.64),'fraction'), {first:'x²',second:'x2'});
    assert.deepEqual(transcribe(fraction(.59),'fraction'), {first:'x²',second:'x□'});
    const state = component();
    state.structure = 'fraction';
    state.strokes = fraction(.59);
    state.guessInk();
    assert.equal(state.notation, '', 'ambiguous digit placement is not insertable');
    state.editDraft();
    state.second = 'x²';
    assert.equal(state.notation, '(x²) / (x²)', 'manual correction enables an explicit insert');
    """
    subprocess.run([NODE, "-e", code, str(JS)], check=True)
