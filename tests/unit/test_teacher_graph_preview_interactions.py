"""The teacher preview's resize controls preserve bounds and graph aspect."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_preview_corners_hold_opposite_anchor_and_stay_on_paper():
    node = shutil.which("node")
    if not node:
        pytest.skip("node required to exercise canvas geometry")
    script = Path("app/static/js/exam-graph-objects.js").read_text("utf-8")
    test = """
const a = require('node:assert/strict');
const api = window.SGGraphObjects;
const original = {id:'sample', src:'fixture', x:.2, y:.2, w:.4, h:.25};
for (const corner of ['nw','ne','sw','se']) {
    const west = corner[1] === 'w', north = corner[0] === 'n';
    const bigger = api.resizeCornerFromPointer(original, (west ? -1 : 1) * 100,
        (north ? -1 : 1) * 50, 600, 1000, corner);
    a(bigger.w > original.w);
    a(Math.abs(bigger.w / bigger.h - original.w / original.h) < .002);
    a(Math.abs((west ? bigger.x + bigger.w : bigger.x) - (west ? .6 : .2)) < .0002);
    a(Math.abs((north ? bigger.y + bigger.h : bigger.y) - (north ? .45 : .2)) < .0002);
    const edge = api.resizeCorner(original, 100, corner);
    a(edge.x >= 0 && edge.y >= 0 && edge.x + edge.w <= 1.00001 && edge.y + edge.h <= 1.00001);
    const small = api.resizeCorner(original, -100, corner);
    a(small.w >= .045 && small.h >= .045);
}
a.equal(api.resizeCorner(original, 3, 'bad'), original);
a.equal(api.move(original, 3, -3).x, .6);
a.equal(api.move(original, 3, -3).y, 0);
a.equal(original.x, .2);
"""
    subprocess.run([node, "-e", "global.window = {};\n" + script + test], check=True)


def test_preview_only_handles_render_without_turning_panning_on_for_the_graph(app):
    from tests.unit.test_exam_preview import _render_paper

    preview = _render_paper(app, preview=True)
    pupil = _render_paper(app, preview=False)
    for corner in ("nw", "ne", "sw", "se"):
        assert f'data-corner="{corner}"' in preview
        assert f'data-corner="{corner}"' not in pupil
    for html in (preview, pupil):
        placement = html.split("async prepareGraphAnswer(", 1)[1].split("placeGraphAtDefault", 1)[0]
        assert placement.index("this.pendingGraph = {") < placement.index("this.annotationPanning = false;")
    assert "Graph is preview-only. Nothing is saved." in preview
