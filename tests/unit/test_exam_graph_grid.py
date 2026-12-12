"""Scientific graph paper, metadata, and the portable chart in both paper roles."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "tests/js/exam-graph-grid.cjs"


def render_paper(app, *, preview, calculator):
    from flask import g

    ctx = {
        "exam": {"id": "synthetic", "title": "Synthetic physics paper", "total_questions": 2,
                 "duration_minutes": 60, "question_types": {"0": "choice", "1": "essay"},
                 "pdf_page_urls": [], "allow_calculator": calculator},
        "anti_cheat_config": '{"anti_cheat_enabled": true}',
        "exam_started_at": None, "recovery_code": "", "question_options": {},
        "graph_fit_policy": {"linear": False, "quadratic": False},
        "deadline": None, "deadline_reason": "preview", "seconds_left": None,
        "window_end": None, "away_grace_seconds": 15, "away_grace_chances": 2,
        "rotation_grace_seconds": 1, "student_name": "Synthetic", "student_class_label": "",
        "student_key": "actor", "media_used": {},
    }
    if preview:
        ctx["preview"] = True
    with app.test_request_context("/teacher/exams/synthetic/preview/paper" if preview else "/student/exams/synthetic"):
        g.user_id, g.user_name, g.user_role = "actor", "Synthetic", "guru" if preview else "murid"
        g.tz_offset, g.show = 7, {}
        return app.jinja_env.get_template("student/take_exam.html").render(**ctx)


def test_graph_labels_do_not_enable_disallowed_calculators(app):
    for preview in (False, True):
        assert 'data-fit-title type="text"' not in render_paper(app, preview=preview, calculator=False)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_readable_major_minor_intervals():
    subprocess.run(["node", str(RUNNER), "engine"], check=True, cwd=ROOT, timeout=10)


@pytest.mark.skipif(not shutil.which("node") or not (ROOT / "node_modules/jsdom").is_dir(),
                    reason="Node and jsdom required")
@pytest.mark.parametrize("preview", [True, False])
def test_title_axes_grid_and_snapshot_on_rendered_paper(app, preview):
    html = render_paper(app, preview=preview, calculator=True)
    assert "data-fit-title" in html
    assert "data-fit-native-title" in html
    assert ("data-fit-paste" in html) is preview
    subprocess.run(["node", str(RUNNER), "paper"], input=html, encoding="utf-8",
                   check=True, cwd=ROOT, timeout=15)
