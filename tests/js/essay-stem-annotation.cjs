const fs = require('node:fs');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const template = fs.readFileSync('app/templates/student/take_exam.html', 'utf8');
const source = template.slice(template.indexOf('        stemDraftText(i, draft) {'), template.indexOf('        insertSymbol(i, text) {'));
const dom = new JSDOM('<main><div id="official-question">Original question</div></main>');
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
    const editor = {getClientRects: () => [1]};
    window.SGEssayEditor = {};
    ctx.essayTarget = () => ({el:editor});
    const entered = [];
    ctx.runEssayCommand = (question, fn) => {
        assert.equal(question,0);
        return fn(editor, {
            insertText: (el,line) => { assert.equal(el,editor); entered.push(line); return true; },
            lineBreak: el => { assert.equal(el,editor); entered.push('BR'); return true; },
        });
    };
    assert.equal(ctx.insertStemDraft(0, 'E=mc²\n\nΔH < 0'), true);
    assert.deepEqual(entered, ['E=mc²','BR','BR','ΔH < 0']);
    ctx.essayMode[0] = 'canvas';
    assert.equal(ctx.insertStemDraft(0, 'cannot be implicitly saved on the overlay'), false);
    ctx.submitted = true;
    assert.equal(ctx.insertStemAnnotation(0, 'do not edit submitted paper'), false);
    console.log('Student equation insertion ownership, escaping and line order passed');
} finally {
    dom.window.close();
}
