"""An autosave is acknowledged only after its guarded write really succeeded."""
import inspect
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

from flask import g
import pytest

from app.services import essay_exchange, exam_scoring, grading_assist


def test_teacher_detail_draft_recomputes_score_and_preserves_photos(app, monkeypatch):
    from app.routes import api

    original_photo = {"path": "paper.png", "teacher_ink": [[[3, 3]]], "transcript": "x" * 100_000}
    paper = {"id": "paper", "exam_id": "exam", "status": "submitted", "is_published": False,
             "answers": {"0": "A"}, "penalty": 0,
             "teacher_feedback": {"paper_images": {"-1": [original_photo]}}}
    exam = {"id": "exam", "teacher_id": "teacher", "school_id": "school",
            "question_types": {"0": "mcq", "1": "essay_text"},
            "total_points": 10, "total_questions": 2,
            "answer_key": {"0": "A"}, "question_weights": {"0": 4, "1": 6}}
    audit = []
    written = []

    class DB:
        def table(self, table):
            self.source, self.change, self.filters = table, None, []
            return self
        def select(self, _):
            return self
        def update(self, change):
            self.change = change
            return self
        def eq(self, key, value):
            self.filters.append((key, value))
            return self
        def is_(self, key, value):
            return self.eq(key, value)
        def single(self):
            return self
        def maybe_single(self):
            return self
        def execute(self):
            return SimpleNamespace(data=paper if self.source == "submissions" else exam)
        def rpc(self, name, body):
            assert name == "essay_feedback_compare_and_save"
            assert body["p_draft"] is True
            assert body["p_submission"] == "paper" and body["p_exam"] == "exam"
            assert body["p_expected"] == paper["teacher_feedback"]
            assert (body["p_status"], body["p_penalty"], body["p_published"]) == ("submitted", 0, False)
            written.append(body["p_change"])
            paper.update(body["p_change"])
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=True))

    monkeypatch.setattr(api, "get_supabase", DB)
    monkeypatch.setattr(exam_scoring, "load_parts", lambda *_: (exam, exam_scoring.exam_parts(exam)))
    monkeypatch.setattr(grading_assist, "record_score_change", lambda *args: audit.append(args[2:]))
    route = inspect.unwrap(api.grade_auto_save)
    prior = essay_exchange.grading_revision(paper["teacher_feedback"])

    def save(revision, teacher, grade):
        with app.test_request_context(method="POST", json={"revision": revision, "teacher_feedback": {
            "scores": {"1": grade}, "comments": {"1": "Cek satuan"}, "overlay_pages": {"1": {}},
        }}):
            g.user_id, g.user_role, g.user_school_id = teacher, "guru", "school"
            return app.make_response(route("paper"))

    assert save(prior, "different-teacher", 0).status_code == 403
    assert save(prior, "teacher", 110).status_code == 422
    accepted = save(prior, "teacher", 0)
    assert accepted.json["saved"] and accepted.json["revision"] != prior
    assert paper["final_score"] == 4 and paper["teacher_feedback"]["scores"] == {"1": 0}
    assert paper["teacher_feedback"]["paper_images"]["-1"] == [original_photo]
    assert paper["status"] == "submitted" and not paper["is_published"]
    assert save(prior, "teacher", 90).status_code == 409
    assert len(written) == len(audit) == 1
    paper["is_published"] = True
    assert save(accepted.json["revision"], "teacher", 90).status_code == 409


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node")
def test_draft_indicator_does_not_claim_success_for_rejection_or_newer_edit():
    source = Path("app/templates/teacher/grade_detail.html").read_text(encoding="utf-8")
    funcs = source[source.index("function setGradeSaveStatus"):source.index("// The running total")]
    program = r"""
const assert = require('node:assert/strict');
let autoSaveTimer = null, gradingRevision = 'start', gradePublished = false, gradingDirty = false,
    gradingEdit = 0, gradingConflict = false, gradingRequest = null, gradingFinalizing = false;
const status = {}, retry = {}, events = {};
let response, messages = [];
const window = {addEventListener(type, cb) { events[type] = cb }};
const document = {getElementById(id) { return id.endsWith('retry') ? retry : status },
                  querySelectorAll() { return [] }};
const collectFeedback = () => ({scores: {'1': gradingEdit}});
const fetch = (_url, opt) => { messages.push(JSON.parse(opt.body));
                              return new Promise(resolve => { response = resolve }); };
""" + funcs + r"""
(async () => {
  queueGradeSave();
  const first = doAutoSave();
  assert.equal(gradePublished, false);
  assert.match(status.textContent, /Menyimpan/);
  response({ok: false, redirected: false, status: 500});
  await first;
  assert.equal(retry.hidden, false);
  assert.equal(gradingDirty, true);
  const second = doAutoSave();
  queueGradeSave();
  assert.equal(doAutoSave(), second);
  response({ok: true, redirected: false, status: 200, json: async () => ({saved: true, revision: 'old-edit'})});
  await second;
  assert.equal(gradingDirty, true);
  assert.doesNotMatch(status.textContent, /anotasi tersimpan/);
  const third = doAutoSave();
  assert.equal(messages[2].revision, 'old-edit');
  response({ok: true, redirected: false, status: 200, json: async () => ({saved: true, revision: 'fresh-edit'})});
  await third;
  assert.match(status.textContent, /anotasi tersimpan/);
  assert.equal(gradingDirty, false);
  clearTimeout(autoSaveTimer);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([shutil.which("node"), "-"], input=program,
                            capture_output=True, encoding="utf-8", timeout=12)
    assert result.returncode == 0, result.stderr
