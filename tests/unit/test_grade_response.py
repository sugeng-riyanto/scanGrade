"""The marking page must never treat HTML, malformed JSON or redirects as a saved mark."""
import shutil
import subprocess
from pathlib import Path

import pytest
from flask import Flask, abort

from app.handlers.error_handlers import register_error_handlers


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500])
def test_json_teacher_write_gets_json_even_without_accept(status):
    app = Flask(__name__)
    register_error_handlers(app)

    @app.post("/teacher/grade/paper/override")
    def fail():
        abort(status)

    result = app.test_client().post("/teacher/grade/paper/override", json={})
    assert result.status_code == status
    assert result.is_json
    assert result.json["success"] is False


def test_ordinary_navigation_keeps_html():
    app = Flask(__name__, template_folder=str(Path("app/templates").resolve()))
    # A normal browser without a JSON body still gets its login redirect.
    register_error_handlers(app)

    @app.get("/teacher/grade/paper")
    def fail():
        abort(401)

    result = app.test_client().get("/teacher/grade/paper", headers={"Accept": "text/html"})
    assert result.status_code == 302
    assert not result.is_json


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node")
def test_final_save_checks_response_and_preserves_edits():
    source = Path("app/templates/teacher/grade_detail.html").read_text(encoding="utf-8")
    method = source[source.index("async saveAll()"):source.index("        // Calculator functions")].strip().rstrip(",")
    parser = source[source.index("class GradeResponseError"):source.index("function setGradeSaveStatus")]
    program = r"""
const assert = require('node:assert/strict');
let gradingFinalizing = false, gradingConflict = false, gradingDirty = false,
    gradingRequest = null, gradingEdit = 1, autoSaveTimer = null, gradingRevision = 'old';
let message, next, sent;
const QUESTION_INSTANCES = {};
const document = {querySelectorAll() {return []}, getElementById() {return null}};
const collectFeedback = () => ({scores: {'0': 42}});
const setGradeSaveStatus = (text, retry) => {message = text; assert(!retry)};
const window = {location: {href: 'grade'}};
const fetch = async (_url, options) => {
    sent = options; if (next instanceof Error) throw next; return next;
};
function response(status, type, json, redirected = false) {
    return {status, ok: status >= 200 && status < 300, redirected,
            headers: {get() {return type}}, json: async () => {
                if (json instanceof Error) throw json; return json;
            }};
}
""" + parser + "\nconst ui = {" + method + "};\n" + r"""
(async () => {
    for (const bad of [
        response(502, 'text/html', new Error("Unexpected token '<'")),
        response(200, 'text/html', null, true),
        response(200, 'application/json', new Error("Unexpected token '<'")),
        response(200, 'application/json', {success: false}),
        response(403, 'application/json', {error:'FORBIDDEN', message:'Akses ditolak'}),
        new TypeError('Failed to fetch')
    ]) {
        next = bad;
        await ui.saveAll();
        assert.equal(gradingDirty, true);
        assert.equal(gradingFinalizing, false);
        assert.equal(window.location.href, 'grade');
        assert.match(message, /belum dikonfirmasi/);
        assert.doesNotMatch(message, /Unexpected token|DOCTYPE|Failed to fetch/);
        assert.equal(sent.headers.Accept, 'application/json');
        assert.deepEqual(JSON.parse(sent.body).teacher_feedback.scores, {'0':42});
    }
    next = response(409, 'text/html', null);
    await ui.saveAll();
    assert(gradingConflict);
    assert.match(message, /Salin perubahan/);
    assert(gradingDirty);
    gradingConflict = false;
    next = response(200, 'application/json; charset=utf-8', {success:true, revision:'new'});
    await ui.saveAll();
    assert(!gradingDirty);
    assert.match(window.location.href, /teacher\/results/);
})().catch(e => {console.error(e); process.exitCode = 1});
"""
    result = subprocess.run([shutil.which("node"), "-"], input=program,
                            capture_output=True, encoding="utf-8", timeout=12)
    assert result.returncode == 0, result.stderr
