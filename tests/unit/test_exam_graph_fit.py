"""Data-fit math, template gates and Desmos bridge with synthetic measurements."""
import shutil
import subprocess
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
import pytest


ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "app/templates/student/take_exam.html"
RUNNER = ROOT / "tests/js/exam-graph-fit.cjs"


def render(*, preview, linear=False, quadratic=False, extra=None):
    env = Environment(loader=FileSystemLoader(ROOT / "app/templates"), autoescape=True)
    env.globals["asset_v"] = lambda asset: "/static/" + asset
    return env.get_template("teacher/_exam_data_fit.html").render(
        graph_fit_policy={"linear": linear, "quadratic": quadratic, **(extra or {})}, preview=preview)


def test_fit_tools_require_independent_graph_permission():
    source = MAIN.read_text(encoding="utf-8")
    assert "{% if pupil_tools.allow_graphing and (preview or graph_fit_policy is defined) %}" in source
    assert "{% include 'teacher/_exam_data_fit.html' %}" in source
    assert "async prepareGraphAnswer(sourceOverride)" in source
    assert "sourceOverride() : this.graphApi.snapshot()" in source
    assert 'data-fit-paste' not in render(preview=False)
    assert 'data-fit-paste' in render(preview=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_fit_engine():
    subprocess.run(["node", str(RUNNER), "engine"], check=True, cwd=ROOT, timeout=10)


@pytest.mark.skipif(not shutil.which("node") or not (ROOT / "node_modules/jsdom").is_dir(),
                    reason="Node.js and jsdom required")
@pytest.mark.parametrize("variant,preview,linear,quadratic", [
    ("both", True, True, True),
    ("linear", True, True, False),
    ("quadratic", True, False, True),
    ("none", True, False, False),
    ("student", False, False, False),
    ("cubic", True, False, False),
    ("exponential", True, False, False),
    ("logarithmic", True, False, False),
    ("power", True, False, False),
    ("inverse", True, False, False),
])
def test_configured_and_keyless_fit_panel(variant, preview, linear, quadratic):
    subprocess.run(["node", str(RUNNER), variant], input=render(preview=preview, linear=linear, quadratic=quadratic, extra={variant: True} if variant not in {"none","student","both"} else {}),
                   encoding="utf-8", check=True, cwd=ROOT, timeout=15)
