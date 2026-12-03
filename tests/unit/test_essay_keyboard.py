"""Exercise the actual keyboard partial with Alpine, DOM selection and essay writes."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_essay_toolbar import _render_exam

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


def test_rendered_keyboard_exists_in_both_modes(app):
    html = _render_exam(app)
    assert html.count('x-data="window.SGEssayKeyboard.state()"') == 2
    assert html.count('x-effect="setAnswerInputLanguage(answerKeyboardPreset)"') == 2
    assert 'id="exam-answer-keyboard" x-model="answerKeyboardPreset"' in html
    assert html.count("t('Bahasa jawaban','Answer language')") == 2
    for code in ("id", "en", "ar", "zh-Hans", "ja", "ko"):
        assert html.count(f'<option value="{code}" lang="{code}"') == (2 if code in ("id", "en") else 3)
    assert html.count("""answerInputLanguage === 'ar' ? 'rtl' : 'auto'""") == 2
    assert html.index("js/essay-pinyin-data.js") < html.index("js/essay-keyboard.js")


@pytest.mark.skipif(not NODE, reason="requires Node")
def test_language_keyboard_writes_the_selected_essay_and_keeps_ime(app):
    available = subprocess.run(
        [NODE, "-e", "require.resolve('jsdom')"], cwd=ROOT, capture_output=True
    )
    if available.returncode:
        pytest.skip("requires npm ci (jsdom)")

    # Use the rendered partial and the exact paragraph data/lang/dir bindings
    # from the page. The test scope replaces the proctor/time and mail concerns,
    # not the keyboard or rich-editor commands.
    page = _render_exam(app)
    start = page.index('<div class="mb-3 rounded-xl border border-surface-200 bg-surface-50 p-2">')
    end = page.index('<details class="essay-format-tools">', start)
    partial = page[start:end].split("<!--", 1)[0].strip()
    start = page.index('contenteditable="true"\n', end)
    end = page.index(':aria-label=', start)
    editor_attrs = page[start:end]
    start = page.index('<select id="exam-answer-keyboard"')
    end = page.index('</select>', start) + len('</select>')
    preset_selector = page[start:end]

    markup = (
        '<div x-data="testExam()">' + preset_selector
        + "".join(
            '<section x-data="window.SGEssayKeyboard.state()" '
            'x-effect="setAnswerInputLanguage(answerKeyboardPreset)">'
            f'<div x-data="{{i: {i}}}">{partial}'
            f'<div data-para="{i}" {editor_attrs} '
            '@keydown.enter="onParagraphEnter(i, 0, $event)">abc</div>'
            '</div></section>'
            for i in range(2)
        )
        + "</div>"
    )
    process = subprocess.run(
        [NODE, "-e", HARNESS], input=markup, encoding="utf-8",
        capture_output=True, cwd=ROOT
    )
    assert process.returncode == 0, process.stderr or process.stdout


HARNESS = r"""
const { JSDOM } = require('jsdom');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const markup = fs.readFileSync(0, 'utf8');
const src = fs.readFileSync('app/templates/student/take_exam.html', 'utf8');
const dom = new JSDOM('<!doctype html><html lang="en"><body>' + markup + '</body></html>',
                      { pretendToBeVisual: true, runScripts: 'outside-only' });
const w = dom.window, d = w.document;
for (const path of ['js/essay-pinyin-data.js', 'js/essay-editor.js', 'js/essay-keyboard.js']) {
    w.eval(fs.readFileSync('app/static/' + path, 'utf8'));
}
const method = name => {
    const start = src.indexOf('        ' + name + '(');
    const open = src.indexOf('{', start);
    let depth = 0;
    for (let i = open; i < src.length; i++) {
        if (src[i] === '{') depth++;
        if (src[i] === '}' && --depth === 0) return src.slice(start, i + 1);
    }
    throw new Error(name);
};
const saved = [];
const root = {
    t: (_id, en) => en,
    answerKeyboardPreset: '',
    currentPara: (i) => ({ el: d.querySelector('[data-para="' + i + '"]'), pIdx: 0 }),
    onParagraphInput: (i, p, el) => saved.push([i, p, w.SGEssayEditor.textOf(el)]),
    refreshListState: () => {},
    ...w.eval('({' + ['essayTarget', 'runEssayCommand', 'insertSymbol', 'onParagraphEnter']
        .map(method).join(',') + '})')
};
w.testExam = () => root;
const q0 = d.querySelectorAll('section')[0], q1 = d.querySelectorAll('section')[1];
const a0 = q0.querySelector('[data-para]'), a1 = q1.querySelector('[data-para]');
for (const el of [a0, a1]) Object.defineProperty(el, 'isContentEditable', { get: () => true });
const selector = q0.querySelector('select');
const tick = () => new Promise(resolve => w.requestAnimationFrame(resolve));
async function waitForKeyboard() {
    const board = q0.querySelector('[role=group]');
    for (let i = 0; i < 15; i++) {
        if (w.getComputedStyle(board).display !== 'none') return;
        await tick();
    }
    throw new Error('The answer keyboard never became visible');
}
const button = text => [...q0.querySelectorAll('button')].find(b => b.textContent.trim() === text);
function caret(el, offset) {
    el.focus();
    const range = d.createRange();
    range.setStart(el.firstChild, offset);
    range.collapse(true);
    const selection = w.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    w.SGEssayEditor.remember(el);
}
const go = async lang => {
    selector.value = lang;
    selector.dispatchEvent(new w.Event('change', { bubbles: true }));
    await tick();
};
const touch = el => el.dispatchEvent(new w.MouseEvent('click', { bubbles: true, detail: 1 }));
const keyboard = el => el.dispatchEvent(new w.MouseEvent('click', { bubbles: true, detail: 0 }));
(async () => {
    // Wait for the single auto-start from the vendored script; do not start twice.
    const initialized = new Promise(resolve => d.addEventListener('alpine:initialized', resolve, { once: true }));
    w.eval(fs.readFileSync('app/static/vendor/alpine.min.js', 'utf8'));
    await initialized;
    const preset = d.querySelector('#exam-answer-keyboard');
    const choosePreset = async value => {
        preset.value = value;
        preset.dispatchEvent(new w.Event('change', { bubbles: true }));
        await tick();
    };
    await choosePreset('ar');
    assert.equal(a0.getAttribute('dir'), 'rtl');
    assert.equal(a1.getAttribute('dir'), 'rtl', 'opening choice applies to both essays');
    await go('');
    assert.equal(a0.getAttribute('dir'), 'auto');
    assert.equal(a0.getAttribute('lang'), 'en');
    assert.equal(q0.querySelector('[aria-expanded]').getAttribute('aria-expanded'), 'false');
    await tick();
    assert.equal(q0.querySelector('[role=group]').style.display, 'none');
    assert.equal(a1.getAttribute('dir'), 'rtl', 'per-answer override does not change a different answer');
    assert.equal(saved.length, 0, 'keyboard changes do not modify or autosave the answer');
    await choosePreset('');
    await go('ar');
    await waitForKeyboard();
    assert.equal(a0.getAttribute('dir'), 'rtl');
    assert.equal(a0.getAttribute('lang'), 'ar');
    assert.equal(a1.getAttribute('dir'), 'auto');
    assert.equal(a1.getAttribute('lang'), 'en');
    caret(a0, 1);
    selector.focus();
    touch(button('س'));
    assert.equal(a0.textContent, 'aسbc');
    assert.deepEqual(saved.at(-1), [0, 0, 'aسbc']);
    assert.equal(a1.textContent, 'abc');
    const bksp = button('Backspace');
    bksp.focus();
    keyboard(bksp);
    assert.equal(a0.textContent, 'abc');
    assert.ok(d.activeElement === bksp, d.activeElement.outerHTML.slice(0, 180));

    await go('zh-Hans');
    assert.equal(a0.getAttribute('dir'), 'auto');
    assert.equal(a0.getAttribute('lang'), 'zh-Hans');
    caret(a0, 1);
    touch(button('n'));
    touch(button('i'));
    await tick();
    assert.equal(a0.textContent, 'abc', 'Pinyin does not enter the graded answer');
    const ni = button('你');
    assert.ok(ni, 'ni is mapped offline to at least 你');
    ni.focus();
    keyboard(ni);
    await tick();
    assert.equal(a0.textContent, 'a你bc');
    assert.ok(d.activeElement === q0.querySelector('[data-essay-pinyin]'), d.activeElement.outerHTML.slice(0, 180));
    assert.deepEqual(saved.at(-1), [0, 0, 'a你bc']);
    assert.equal(a1.textContent, 'abc');
    assert.equal(saved.some(row => row[0] === 1), false);

    const nativeEnter = new w.KeyboardEvent('keydown', {
        key: 'Enter', isComposing: true, bubbles: true, cancelable: true,
    });
    a0.dispatchEvent(nativeEnter);
    assert.equal(nativeEnter.defaultPrevented, false, 'native IME may commit via Enter');
    assert.equal(a0.textContent, 'a你bc');
    const pinyinImeEnter = new w.KeyboardEvent('keydown', {
        key: 'Enter', isComposing: true, bubbles: true, cancelable: true,
    });
    q0.querySelector('[data-essay-pinyin]').dispatchEvent(pinyinImeEnter);
    assert.equal(pinyinImeEnter.defaultPrevented, false);

    await go('id');
    assert.equal(a0.getAttribute('lang'), 'id');
    touch(button('Uppercase'));
    await tick();
    assert.ok(button('Q'));

    // Restore selection via the real page when the first node has been split by insertion.
    a0.textContent = 'Aس\u0651🙂';
    caret(a0, a0.textContent.length);
    touch(button('Backspace'));
    assert.equal(a0.textContent, 'Aس\u0651');
    touch(button('Backspace'));
    assert.equal(a0.textContent, 'A');

    // Both additional modes follow the pre-start choice, not an OS switch.
    await choosePreset('ja');
    assert.equal(a0.getAttribute('lang'), 'ja');
    assert.equal(a1.getAttribute('lang'), 'ja');
    caret(a0, 1);
    touch(button('か'));
    assert.equal(a0.textContent, 'Aか');
    touch(button('カタカナ'));
    await tick();
    touch(button('カ'));
    assert.equal(a0.textContent, 'Aかカ');
    a0.textContent = 'A';
    await choosePreset('ko');
    assert.equal(a0.getAttribute('lang'), 'ko');
    assert.equal(a1.getAttribute('lang'), 'ko');
    const savedBeforeDraft = saved.length;
    caret(a0, 1);
    for (const key of 'ㅎㅏㄴㄱㅜㄱㅇㅓ') touch(button(key));
    await tick();
    assert.equal(q0.querySelector('[data-essay-hangul]').textContent, '한국어');
    assert.equal(a0.textContent, 'A');
    assert.equal(saved.length, savedBeforeDraft, 'Hangul scratch composition is not an answer yet');
    touch(button('Backspace'));
    touch(button('ㅏ'));
    await tick();
    assert.equal(q0.querySelector('[data-essay-hangul]').textContent, '한국아');
    touch(button('Backspace'));
    touch(button('ㅓ'));
    await tick();
    touch(button('Insert Hangul'));
    assert.deepEqual(saved.at(-1), [0, 0, 'A한국어']);
    assert.equal(a1.textContent, 'abc');
    const state = w.SGEssayKeyboard.state();
    for (const [keys, word] of [['ㄱㅗㅏ', '과'], ['ㄱㅏㅂㅅ', '값'], ['ㄱㅏㅂㅅㅣ', '갑시']]) {
        state.answerHangulKeys = keys;
        assert.equal(state.answerHangulText(), word);
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
