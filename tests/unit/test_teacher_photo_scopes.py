"""The paper review must distinguish persisted photo scopes from camera drafts."""
import inspect
from types import SimpleNamespace

from flask import Flask

from app.routes import teacher
from app.services import paper_answer_images as images


def test_count_tracks_groups_and_scope_revision_tracks_order():
    whole = [{"path": "packet-a"}, {"path": "packet-b"}]
    feedback = {"paper_images": {"-1": whole, "0": [{"path": "q1"}], "1": [],
                                 "2": [{"path": "q3"}], "8": [{"path": "out-of-range"}]}}
    assert images.scope_counts(feedback, range(3)) == {-1: 2, 0: 1, 2: 1}
    assert images.scope_counts({"paper_images": {"0": [{"path": "question only"}]}},
                              range(2)) == {0: 1}
    assert images.scope_revision(whole) != images.scope_revision(whole[::-1])
    assert images.scope_revision(whole) != images.scope_revision(whole[:1])


def test_clear_rejects_unseen_packet_changes_and_keeps_question_photos(monkeypatch):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "fixture-only"
    app.register_blueprint(teacher.teacher_bp, url_prefix="/teacher")
    whole = [{"path": "paper-a"}, {"path": "paper-b"}]
    question = [{"path": "only-question"}]
    pupil = {"id": "sub-1", "status": "submitted",
             "teacher_feedback": {"paper_images": {"-1": whole, "0": question}}}
    discards = []
    updates = []

    class DB:
        def table(self, name):
            assert name == "submissions"
            return self

        def update(self, data):
            self.data = data
            return self

        def eq(self, *_):
            return self

        def execute(self):
            updates.append(self.data)
            pupil.update(self.data)
            return SimpleNamespace(data=[pupil])

    monkeypatch.setattr(teacher, "get_supabase", DB)
    monkeypatch.setattr(teacher, "_essay_exchange_scope", lambda *_: (
        {"id": "exam-1", "total_questions": 1}, [], {"id": "class-1"}, [pupil], None))
    monkeypatch.setattr(images, "discard", lambda _, old: discards.extend(old))

    def clear(revision):
        with app.test_request_context(method="POST", data={
            "class_id": "class-1", "submission_id": pupil["id"], "question": "",
            "photo_action": "clear", "photo_scope_revision": revision,
        }):
            return app.make_response(inspect.unwrap(teacher.essay_review_photos)("exam-1"))

    assert clear(images.scope_revision(whole[:1])).status_code == 409
    assert clear("").status_code == 409
    assert not updates and not discards
    assert clear(images.scope_revision(whole)).status_code == 302
    assert pupil["teacher_feedback"]["paper_images"] == {"0": question}
    assert discards == whole


def test_zero_packet_count_links_to_saved_question_photos():
    from pathlib import Path
    from jinja2 import Environment

    template = (Path(__file__).resolve().parents[2] /
                "app/templates/teacher/essay_review.html").read_text(encoding="utf-8")
    start = template.index('                        <div class="sg-photo-heading">')
    end = template.index('                        <div class="sg-photo-pickers">', start)
    page = Environment(autoescape=True).from_string(template[start:end]).render(
        question="", server_id=True, exam={"id": "a"}, selected={"id": "c"},
        paper={"id": "s", "profiles": {"full_name": "Synthetic pupil"}},
        entry={"photos": [], "other_photo_scopes": [{"question": 0, "number": 1, "count": 2}]},
        url_for=lambda _route, **q: f"/teacher/review?question={q['question']}#{q['_anchor']}",
    )
    assert "Foto lembar utuh" in page
    assert 'data-photo-saved-number>0</span> / 6' in page
    assert "question=0#paper-s" in page and "(2)" in page


def test_pupil_photo_badge_distinguishes_all_scopes_from_current_scope():
    from pathlib import Path
    from jinja2 import Environment

    template = (Path(__file__).resolve().parents[2] /
                "app/templates/teacher/essay_review.html").read_text(encoding="utf-8")
    start = template.index('        {% for paper in papers %}')
    end = template.index('                <div class="flex flex-wrap gap-2 items-center">', start)
    context = {
        "work": {"a": {"photo_total": 4}, "b": {"photo_total": 0}},
        "papers": [{"id": "a", "profiles": {"full_name": "A"}},
                   {"id": "b", "profiles": {"full_name": "B"}}],
        "server_id": True,
    }
    page = Environment(autoescape=True).from_string(template[start:end] + "{% endfor %}").render(**context)
    assert 'data-pupil-photo-badge data-total="4">' in page
    assert 'data-pupil-photo-badge data-total="0" hidden' in page
    start = template.index('                        {% for pupil in papers %}')
    end = template.index('                        {% endfor %}', start) + len('                        {% endfor %}')
    picker = Environment(autoescape=True).from_string(template[start:end]).render(**context)
    assert '· 📷 4' in picker and '📷 0' not in picker


def test_next_steps_appear_only_when_selected_answers_can_be_exported():
    from pathlib import Path
    from jinja2 import Environment

    template = (Path(__file__).resolve().parents[2] /
                "app/templates/teacher/essay_review.html").read_text(encoding="utf-8")
    start = template.index("    {% if answer_count %}\n    <section")
    end = template.index('    <details id="grading-package"', start)
    guide = Environment(autoescape=True).from_string(template[start:end])
    assert not guide.render(answer_count=0).strip()
    ready = guide.render(answer_count=3, server_id=True)
    assert 'href="#grading-package"' in ready
    for feature in ("foto asli", "Saran_AI", "Periksa XLSX", "tidak mengirim berkas otomatis"):
        assert feature in ready
