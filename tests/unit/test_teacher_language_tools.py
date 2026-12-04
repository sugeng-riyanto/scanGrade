"""Teacher multilingual input leaves assessment formats and text intact."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import shutil
import subprocess

import pytest
from openpyxl import load_workbook

from app.services import answer_key_exchange as keys


@pytest.mark.parametrize(("lang", "expect"), [
    ("ar", "in Arabic (العربية)"),
    ("zh-Hans", "in Simplified Chinese (简体中文), not just Pinyin"),
    ("ja", "in Japanese (日本語)"),
    ("ko", "in Korean (한국어)"),
    ("source", "in the language and script required by each question"),
])
def test_export_language_only_changes_essay_instruction(lang, expect):
    exam = dict(id="demo", title="السؤال · 问题", total_questions=1,
                question_types={"0": "essay"}, question_texts={"0": "اكتب 中文"},
                answer_key={"0": "نعم · 汉字"})
    with ZipFile(keys.export_package(exam, language=lang)) as z:
        prompt = z.read("Prompt_AI.txt").decode()
        assert expect in prompt and "BENAR for true or SALAH for false" in prompt
        assert "اكتب 中文" in z.read("Konteks.md").decode()
        wb = load_workbook(BytesIO(z.read(keys.TEMPLATE_NAMES[lang])))
        assert tuple(row.value for row in wb[keys.SHEET][1][:len(keys.HEADERS)]) == keys.HEADERS
        assert wb[keys.SHEET]["E2"].number_format == "@"
        wb.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_dialog_changes_only_the_selected_field_and_emits_edit_events(app):
    root = Path(__file__).resolve().parents[2]
    if subprocess.run(["node", "-e", "require.resolve('jsdom')"], cwd=root, capture_output=True).returncode:
        pytest.skip("requires npm ci (jsdom)")
    run = subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const fs = require('node:fs');
const w = new JSDOM('<form><label>A<textarea data-sg-language-field dir="auto">abc</textarea></label><label>B<input data-sg-language-field data-sg-language-change dir="auto" value="未"></label></form>',{runScripts:'outside-only'}).window;
const d = w.document;
w.HTMLDialogElement.prototype.showModal = function(){this.open = true};
w.HTMLDialogElement.prototype.close = function(){this.open = false; this.dispatchEvent(new w.Event('close'));};
for (const name of ['essay-pinyin-data','essay-keyboard','teacher-language-tools'])
    w.eval(fs.readFileSync('app/static/js/'+name+'.js','utf8'));
const [a,b] = d.querySelectorAll('[data-sg-language-field]');
const [aKey,bKey] = d.querySelectorAll('.sg-language-trigger');
const panel = d.querySelector('dialog');
const language = panel.querySelector('select');
const counts = {input:0,change:0,submit:0};
for(const key of Object.keys(counts)) d.querySelector('form').addEventListener(key,()=>counts[key]++);
const click = text => [...panel.querySelectorAll('button')].find(el=>el.textContent===text).click();
a.setSelectionRange(1,2);
aKey.click(); click('م');
assert.equal(a.value,'abc'); // no edit before Apply.
click('Terapkan ke kolom');
assert.equal(a.value,'aمc');
assert.equal(b.value,'未');
assert.deepEqual(counts,{input:1,change:0,submit:0});
b.setSelectionRange(0,1);
bKey.click();
language.value='zh-Hans';
language.dispatchEvent(new w.Event('change'));
const pinyin=panel.querySelector('input[lang="zh-Latn"]');
pinyin.value='ni';
pinyin.dispatchEvent(new w.Event('input'));
click('你');
click('Batal');
assert.equal(b.value,'未');
bKey.click();
pinyin.value='ni';
pinyin.dispatchEvent(new w.Event('input'));
click('你');
click('Terapkan ke kolom');
assert.equal(b.value,'你');
assert.deepEqual(counts,{input:2,change:1,submit:0});
bKey.click();
const field = panel.querySelector('#sg-teacher-language-single');
field.value='한국어 · 日本語 · עברית';
b.value='more recent server value';
click('Terapkan ke kolom');
assert.equal(b.value,'more recent server value');
assert.equal(panel.open,true);
"""], cwd=root, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
