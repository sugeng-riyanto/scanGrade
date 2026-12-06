"""The HSK practice entry point is independent of assessment pages."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_practice_route_is_public_and_not_an_assessment(app):
    with app.test_client() as client:
        response = client.get("/latihan/mandarin")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        for text in (
            'value="0">Pra-HSK', 'value="5">HSK 5', "hsk-practice.js",
            "essay-pinyin-data.js", "bukan daftar lengkap", "hsk-practice.tsv",
        ):
            assert text in html
        assert "take_exam" not in html
        assert client.post("/latihan/mandarin").status_code in (400, 403, 405)
        assert client.get("/static/examples/hsk-practice.tsv").status_code == 200


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_local_import_and_search():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const hsk = require('./app/static/js/hsk-practice.js');
for (let level = 0; level <= 5; level++) {
    assert.equal(hsk.lookup(hsk.samples, level, '').length, 6);
}
assert.equal(hsk.normalize("NǏ hǎo"), "nihao");
assert.equal(hsk.normalize("NÜ3"), "nv");
assert.equal(hsk.normalize("lu:4"), "lv");
// Windows Git may already have checked out the sample with CRLF. Canonicalize
// before producing either fixture so we actually test LF and CRLF, not CRCRLF.
const sample = fs.readFileSync('app/static/examples/hsk-practice.tsv', 'utf8');
const lf = sample.replace(/\r?\n/g, '\n');
const rows = hsk.parseTsv(lf);
assert.deepEqual(hsk.parseTsv('\uFEFF' + lf.replace(/\n/g, '\r\n')), rows);
assert.deepEqual(hsk.parseTsv(sample), rows);
assert.equal(rows.length, 6);
assert.equal(hsk.lookup(rows, 1, 'NIHAO')[0].word, '你好');
assert.equal(hsk.lookup(rows, 1, 'HALO')[0].word, '你好');
assert.equal(hsk.lookup(rows, 0, '你好').length, 0);
assert.throws(() => hsk.parseTsv("a\tb\nc\td"));
const header = 'level\thanzi\tpinyin\tmeaning\n';
assert.throws(() => hsk.parseTsv(header + '6\t你\tni\tkamu'));
assert.throws(() => hsk.parseTsv(header + '0\t<div>\tni\tkamu'));
assert.throws(() => hsk.parseTsv(header + '0\t你\tni\tkamu\n0\t你\tni\tkamu'));
"""], cwd=Path(__file__).resolve().parents[2], check=True)
