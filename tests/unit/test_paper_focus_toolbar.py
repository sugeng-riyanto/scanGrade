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
    pupilTools: {allow_graphing:false, allow_stem_annotation:true, allow_original_ink:false},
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
    assert.equal(shelf.querySelectorAll('[title="Open the graph"]').length, 0);
    assert.equal(shelf.querySelectorAll('[title="Scientific calculator"]').length, 1);
    state.pupilTools.allow_graphing = true; state.antiCheat.allow_calculator = false; await tick();
    assert.equal(shelf.querySelectorAll('[title="Open the graph"]').length, 1);
    assert.equal(shelf.querySelectorAll('[title="Scientific calculator"]').length, 0);
    shelf.querySelector('[title="Straight line"]').click(); await tick();
    more.click(); await tick();
    assert.equal(shelf.style.display, 'none');
    assert.equal(state.essayCanvasMode[0], 'line');
    assert.equal(more.getAttribute('aria-expanded'), 'false');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@pytest.mark.skipif(not NODE, reason="requires Node")
def test_previous_and_next_are_synced_in_both_pagers_and_zoom_is_separate(app):
    if subprocess.run([NODE, "-e", "require.resolve('jsdom')"], cwd=ROOT, capture_output=True).returncode:
        pytest.skip("requires npm ci (jsdom)")
    html = _render_exam(app)
    chunks = []
    for label in ("Top page navigation", "Bottom page navigation"):
        at = html.index(label)
        start = html.index('<div class="paper-pager">', at)
        end = html.index('</div>', start) + len('</div>')
        chunks.append(html[start:end])
    top = html[html.index("Top page navigation"):html.index("</nav>", html.index("Top page navigation"))]
    assert top.index("paper-page-options") < top.index("stepAnnotationScale")
    settings = html.split('<details class="sg-sit-settings">', 1)[1].split('</details>', 1)[0]
    assert " open" not in html.split('<details class="sg-sit-settings"', 1)[1].split('>', 1)[0]
    for action in ("toggleDark()", "setExamTone", "setAlertVolume"):
        assert action in settings
    out = subprocess.run([NODE, "-e", PAGER_HARNESS], input="".join(chunks), cwd=ROOT,
                         encoding="utf-8", capture_output=True, timeout=15)
    assert out.returncode == 0, out.stderr


PAGER_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const html = fs.readFileSync(0, 'utf8');
const dom = new JSDOM('<div x-data="paper()">' + html + '</div>', {runScripts:'outside-only'});
const w = dom.window, d = w.document;
w.paper = () => ({
  t: (_id,en)=>en, page: 1, totalPages: 3, pageLabel: '',
  prevPage() { if(this.page > 1) this.page--; },
  nextPage() { if(this.page < this.totalPages) this.page++; },
});
const tick = () => new Promise(resolve => w.setTimeout(resolve, 0));
(async () => {
    const ready = new Promise(resolve=>d.addEventListener('alpine:initialized',resolve,{once:true}));
    w.eval(fs.readFileSync('app/static/vendor/alpine.min.js', 'utf8')); await ready;
    const [top,bottom]=d.querySelectorAll('.paper-pager');
    const pager = node => ({
        prev: node.querySelector('[\\@click="prevPage"]'), next: node.querySelector('[\\@click="nextPage"]'),
        label: node.querySelector('.paper-page-number')
    });
    const t=pager(top), b=pager(bottom);
    assert.ok(t.prev.disabled && b.prev.disabled);
    t.next.click(); await tick();
    assert.equal(b.label.textContent, 'Page 2 / 3');
    b.next.click(); await tick();
    assert.equal(t.label.textContent, 'Page 3 / 3');
    assert.ok(t.next.disabled && b.next.disabled);
    b.prev.click(); await tick();
    assert.equal(t.label.textContent, 'Page 2 / 3');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
