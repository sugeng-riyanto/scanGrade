const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

const html = fs.readFileSync('app/templates/student/take_exam.html', 'utf8');
const source = fs.readFileSync('app/static/js/exam-graph-objects.js', 'utf8');
const desmosAdapter = fs.readFileSync('app/static/js/exam-graph.js', 'utf8');
const {window: w} = new JSDOM('<div id="ec-area-0"><button id="selection"></button></div><div id="desmos-host"></div>',
    {runScripts: 'outside-only', pretendToBeVisual: true, url: 'https://synthetic.invalid'});
const doc = w.document;
const jpeg = 'data:image/jpeg;base64,/9j/QA==';
const png = 'data:image/png;base64,AAAA';
const paint = [];
w.HTMLCanvasElement.prototype.getContext = () => ({
    fillRect() {},
    drawImage(...args) { paint.push(args); },
});
w.HTMLCanvasElement.prototype.toDataURL = kind => kind === 'image/jpeg' ? jpeg : png;
w.sgKind = type => type === 'essay' ? 'essay' : 'choice';
w.sgT = (_id, en) => en;
w.eval(source);

const graphMethods = html.slice(html.indexOf('        graphObjects(i,'), html.indexOf('        graphZoom(factor)'));
const answerMethods = html.slice(html.indexOf('        getAnswersLight(includeAllGraphPages'), html.indexOf('        syncToServer()'));
const recoveryMethods = html.slice(html.indexOf('        loadDraft()'), html.indexOf('        getAnswers()'));
const openGraphMethod = html.slice(html.indexOf('        async openGraph(force) {'),
    html.indexOf('        // ── The keyless plot'));
const methods = w.eval('({' + graphMethods + answerMethods + recoveryMethods + openGraphMethod + '})');
w.sgLS = prefix => prefix + 'synthetic_exam__pupil';
w.sgSetDraftRev = () => {};
let saves = 0, writes = 0;
const raster = doc.createElement('canvas');
raster.width = 800;
raster.height = 500;
const ink = doc.createElement('canvas');
ink.width = 1000;
ink.height = 1200;
const active = Object.assign(methods, {
    currentQ: 0, page: 1, totalPages: 2, isEssayCurrent: true, paperBlocked: false,
    submitted: false, previewMode: false, annotationPanning: true, questions: [{type: 'essay', origIdx: 1}],
    answersText: {0: 'Keep my paragraph'}, canvasData: {0: {0: png}},
    hasDrawn: {0: {0: true}}, textBoxes: {0: {0: []}}, paragraphs: {},
    graphLayers: {}, graphComposite: {}, graphHistories: {}, canvasRestoring: {},
    canvasDirty: {}, answered: {}, canvasDraw: {0: {el: ink}},
    graphApi: {snapshot: async () => raster}, closeGraph() {},
    markDirty() { this.dirty = true; },
    _saveCurrentPage() {},
    saveToLocal() { saves += 1; },
    syncToServer() { writes += 1; },
    setSyncLabel() {},
});
const first = () => active.graphObjects(0)[0];
function key(value) {
    return {key: value, preventDefault() {}, stopPropagation() {}};
}
(async () => {
    assert.equal(active.annotationPanning, true, 'opening the pupil exam keeps Scroll');
    await active.prepareGraphAnswer(); // the actual graph dialog action
    assert.equal(active.annotationPanning, false, 'explicit insertion exits Scroll so placement is not inert');
    assert.equal(active.graphAnswerStatus(0), 'place');
    active.placeGraphAtDefault(0);
    const original = {...first()};
    assert.equal(typeof original.id, 'string');
    assert.equal(original.x, .22);
    assert.equal(active.selectedGraph(0).id, original.id);
    assert.equal(active.answerCanvas(0, 0), png);
    assert.equal(paint.at(-1)[0], ink, 'the composed PNG paints ink above the graph');

    const area = doc.getElementById('ec-area-0');
    area.getBoundingClientRect = () => ({width: 500, height: 600});
    const holder = doc.getElementById('selection');
    active.startGraphPointer(0, original.id,
        {pointerId: 7, currentTarget: holder, button: 0, clientX: 10, clientY: 20, stopPropagation() {}}, 'move');
    for (const type of ['pointermove', 'pointerup']) {
        const event = new w.Event(type);
        Object.assign(event, {pointerId: 7, clientX: 60, clientY: 20});
        holder.dispatchEvent(event);
    }
    assert.equal(first().x, .32, 'pointer uses normalized paper coordinates');
    active.graphObjectKey(0, original.id, key('ArrowUp'));
    assert.equal(first().y, .255);
    active.scaleGraph(0, 1.1);
    assert.ok(first().w > original.w);
    await active.stepGraph(0, 'undo');
    assert.equal(first().w, original.w);
    await active.stepGraph(0, 'redo');
    assert.ok(first().w > original.w);

    const draft = active.getAnswersLight()[1].pages[0];
    assert.equal(draft.graph_objects[0].id, original.id);
    assert.equal(draft.canvas, png);
    assert.equal(draft.graph_ink, png);
    active.canvasDirty = {};
    assert.equal(active.getAnswersLight()[1].pages[0], undefined, 'unchanged images stay out of light sync');
    assert.equal(active.getAnswersWithCanvas()[1].pages[0].graph_objects.length, 1);

    active.page = 2;
    active.resetGraphEditing();
    assert.equal(active.graphObjects(0).length, 0);
    assert.equal(active.graphCanUndo(0), false);
    active.page = 1;
    active.annotationPanning = true;
    active.selectGraph(0, original.id);
    assert.equal(active.annotationPanning, false, 'selecting an existing graph enables mouse/touch editing');
    active.paperBlocked = true;
    active.deleteGraph(0);
    assert.equal(active.graphObjects(0).length, 1);
    active.paperBlocked = false;
    active.graphObjectKey(0, original.id, key('Delete'));
    assert.equal(active.graphObjects(0).length, 0);
    const cleared = active.getAnswersLight()[1].pages[0];
    assert.equal(cleared.graph_objects.length, 0);
    assert.equal(cleared.canvas, png, 'deleting a graph leaves separate ink');
    assert.equal(active.answered[0], true);
    await active.stepGraph(0, 'undo');
    assert.equal(first().id, original.id);
    assert.ok(saves >= 7 && writes >= 7);
    const savedAnswer = active.getAnswersWithCanvas();
    w.SG_RECOVERY_ANSWERS = savedAnswer;
    active.canvasData = {};
    active.graphComposite = {};
    active.graphLayers = {};
    active.graphHistories = {};
    active.loadDraft();
    assert.equal(active.graphObjects(0)[0].id, original.id);
    assert.equal(active.canvasData[0][0], png, 'recovered pen bitmap remains separate');
    assert.equal(active.graphComposite[0][0], png, 'legacy teacher composite recovered');
    assert.equal(active.graphHistory(0).undo.length, 0, 'undo history stays local to a browser session');

    // Drive the configured branch and production screenshot adapter while the
    // vendor API is already provided by a faithful local stub. No remote script.
    const host = doc.getElementById('desmos-host');
    const screenshot = 'data:image/png;base64,dGVzdC1zY3JlZW5zaG90';
    let mounted = 0, screenshots = 0;
    class SnapshotImage {
        width = 800;
        height = 500;
        set src(value) {
            assert.equal(value, screenshot);
            w.queueMicrotask(() => this.onload());
        }
    }
    w.Image = SnapshotImage;
    w.Desmos = {
        GraphingCalculator(el, options) {
            assert.equal(el, host);
            assert.equal(options.expressions, true);
            mounted++;
            return {
                resize() {},
                destroy() {},
                asyncScreenshot(options, callback) {
                    assert.equal(options.width, 800);
                    assert.equal(options.height, 500);
                    assert.equal(options.showLabels, true);
                    screenshots++;
                    w.queueMicrotask(() => callback(screenshot));
                },
            };
        },
    };
    w.eval(desmosAdapter);
    active.$refs = {graphHost: host};
    active.graphApi = null;
    active.graphKey = 'unit-test-configured-branch';
    active.setGraphMessage = () => {};
    await active.openGraph();
    assert.equal(active.graphMode, 'desmos');
    assert.equal(active.graphState, 'ready');
    assert.equal(mounted, 1);
    assert.equal(doc.querySelectorAll('script[src]').length, 0);
    await active.prepareGraphAnswer();
    assert.equal(screenshots, 1);
    assert.equal(active.pendingGraph.source.width, 800);
    assert.equal(active.pendingGraph.source.height, 500);
    assert.ok(paint.some(call => call[0] instanceof SnapshotImage));

    active.placeGraphAtDefault(0);
    const [prior, desmos] = active.graphObjects(0);
    assert.equal(prior.id, original.id);
    assert.notEqual(prior.id, desmos.id);
    assert.equal(desmos.src, jpeg);
    assert.equal(active.getAnswersWithCanvas()[1].pages[0].graph_objects[1].id, desmos.id);
    active.nudgeGraph(0, .025, 0);
    assert.equal(active.graphObjects(0)[1].x, .245);
    await active.stepGraph(0, 'undo');
    assert.equal(active.graphObjects(0)[1].x, .22);
    active.graphApi.destroy();
    console.log('Graph layer canvas entry points and persisted answer payload passed');
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => w.close());
