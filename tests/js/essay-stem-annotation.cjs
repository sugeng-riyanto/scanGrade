const fs = require('node:fs');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const template = fs.readFileSync('app/templates/student/take_exam.html', 'utf8');
const source = template.slice(template.indexOf('        stemDraftText(i, draft) {'), template.indexOf('        insertSymbol(i, text) {'));
const dom = new JSDOM('<main><div id="official-question">Original question</div><div id="answer" contenteditable="true">Awal</div></main>', {runScripts:'outside-only'});
const document = dom.window.document;
const window = dom.window;
const methods = eval('({' + source + '})');
const originalQuestion = Object.freeze({text:'Original question'});
const questions = Object.freeze([originalQuestion]);
let saved = 0;
const ctx = {
    ...methods, currentQ: 0, page: 2, textBoxes: {}, questions, essayMode: [],
    paperBlocked: false, submitted: false, qKind: () => 'essay', isCanvasEssay: () => false,
    addTextBoxAt: (question,x,y,focus) => {
        assert.equal(question,0);
        assert.equal(focus,false);
        ctx.textBoxes[question] = {1:[{}]};
        return 0;
    },
    onTextBoxInput: question => { assert.equal(question,0); saved += 1; },
};
try {
    assert.equal(ctx.insertStemAnnotation(1, 'not my current question'), false);
    assert.equal(ctx.insertStemAnnotation(0, 'E=□'), false);
    assert.deepEqual(ctx.textBoxes, {});
    assert.equal(ctx.insertStemAnnotation(0, 'E=mc²\nΔH < 0\n<img src=x onerror=alert(1)>'), true);
    assert.equal(saved, 1);
    assert.deepEqual(ctx.textBoxes[0][1], [{
        text:'E=mc²\nΔH < 0\n<img src=x onerror=alert(1)>',
        html:'E=mc²<br>ΔH &lt; 0<br>&lt;img src=x onerror=alert(1)&gt;'
    }]);
    assert.equal(document.getElementById('official-question').textContent, originalQuestion.text);
    const editor = document.getElementById('answer');
    editor.getClientRects = () => [1]; // JSDOM has no layout.
    window.eval(fs.readFileSync('app/static/js/essay-ink.js', 'utf8'));
    let remembered = false;
    window.SGEssayEditor = {remember: el => { assert.equal(el,editor); remembered = true; }};
    ctx.essayTarget = () => ({el:editor,pIdx:0});
    ctx.onParagraphInput = (q,p,el) => {
        assert.deepEqual([q,p,el],[0,0,editor]);
        saved += 1;
    };
    const caret = document.createRange();
    caret.selectNodeContents(editor);
    caret.collapse(false);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(caret);
    assert.equal(ctx.insertStemDraft(0, 'E=mc²\n\nΔH < 0', true), true);
    assert.equal(editor.innerHTML, 'Awal<br>E=mc²<br><br>ΔH &lt; 0');
    assert.equal(remembered, true);
    assert.equal(saved, 2);
    ctx.essayMode[0] = 'canvas';
    assert.equal(ctx.insertStemDraft(0, 'cannot be implicitly saved on the overlay'), false);
    ctx.submitted = true;
    assert.equal(ctx.insertStemAnnotation(0, 'do not edit submitted paper'), false);
    console.log('Student equation insertion ownership, escaping and line order passed');
} finally {
    dom.window.close();
}
