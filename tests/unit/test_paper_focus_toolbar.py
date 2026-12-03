"""The rendered question toolbar keeps advanced controls out of the reading flow."""
from pathlib import Path
import shutil
import subprocess

import pytest

from tests.unit.test_essay_toolbar import _render_exam

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="requires Node")
def test_more_tools_opens_without_changing_the_current_tool_or_calculator_rules(app):
    if subprocess.run([NODE, "-e", "require.resolve('jsdom')"], cwd=ROOT, capture_output=True).returncode:
        pytest.skip("requires npm ci (jsdom)")
    page = _render_exam(app)
    start = page.index('<div class="draw-toolbar paper-primary-tools')
    end = page.index('<div class="sg-box-toolbar"', start)
    html = page[start:end]
    assert page.count("totalPages>0 ? (pageLabel") == 0
    assert "showMathTools: false" in page
    out = subprocess.run([NODE, "-e", HARNESS], input=html, cwd=ROOT,
                         encoding="utf-8", capture_output=True, timeout=15)
    assert out.returncode == 0, out.stderr


HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const html = fs.readFileSync(0, 'utf8');
const dom = new JSDOM('<div id="exam" x-data="exam()">' + html + '</div>',
    {runScripts: 'outside-only', pretendToBeVisual: true});
const w = dom.window, d = w.document;
const t = (_id, en) => en;
w.exam = () => ({
    t, i: 0, antiCheat: {allow_calculator: false}, showMathTools: false,
    annotationPanning: false, essayCanvasMode: {0:'pen'}, essayCanvasColor: {0:'#101010'},
    essayLineWidth: {0:1}, canvasHistory: {0:[]}, showRuler: {}, showTriangle: {},
    showProtractor: {}, showGraph: false, showCalculator: false,
    qKind: () => 'essay',
    setEssayCanvasMode(i, mode) { this.essayCanvasMode[i] = mode; },
});
const tick = () => new Promise(resolve => w.setTimeout(resolve, 30));
(async () => {
    const ready = new Promise(resolve => d.addEventListener('alpine:initialized', resolve, {once:true}));
    w.eval(fs.readFileSync('app/static/vendor/alpine.min.js', 'utf8'));
    await ready;
    const state = w.Alpine.$data(d.querySelector('#exam'));
    const shelf = d.querySelector('.paper-tool-shelf');
    const more = d.querySelector('button[aria-controls="paper-tools-0"]');
    assert.equal(shelf.style.display, 'none');
    assert.equal(more.getAttribute('aria-expanded'), 'false');
    assert.equal(d.querySelector('.paper-primary-tools').querySelectorAll('button').length, 5);
    more.click(); await tick();
    assert.notEqual(shelf.style.display, 'none');
    assert.equal(more.getAttribute('aria-expanded'), 'true');
    assert.equal(shelf.querySelectorAll('[title="Open the graph"]').length, 0);
    state.antiCheat.allow_calculator = true; await tick();
    assert.equal(shelf.querySelectorAll('[title="Open the graph"]').length, 1);
    shelf.querySelector('[title="Straight line"]').click(); await tick();
    more.click(); await tick();
    assert.equal(shelf.style.display, 'none');
    assert.equal(state.essayCanvasMode[0], 'line');
    assert.equal(more.getAttribute('aria-expanded'), 'false');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
