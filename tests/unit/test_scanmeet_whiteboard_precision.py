import shutil
import subprocess
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("role,edit", [("host", True), ("cohost", True), ("participant", False), ("audience", False)])
def test_precision_toolbar_role(role, edit):
    env = Environment(loader=FileSystemLoader(ROOT / "app/templates"))
    env.globals.update(url_for=lambda *a, **k: "/whiteboard", csrf_token=lambda: "fixture")
    html = env.get_template("scanmeet/_room_whiteboard.html").render(role=role, room={"id": "fixture"})
    for attr in ('data-board-tool="pen"', 'data-board-tool="pencil"', "data-board-stylus",
                 "data-board-undo", "data-board-publish", "data-board-csrf", "data-publish="):
        assert (attr in html) is edit
    assert ("data-board-zoom " in html) is not edit
    assert "data-board-surface" in html


def test_precision_pointer_events():
    if not shutil.which("node"):
        pytest.skip("Node unavailable")
    subprocess.run(["node", str(Path(__file__).with_name("scanmeet_whiteboard_pointer.cjs")),
                    str(ROOT / "app/static/js/scanmeet-board.js")], check=True)
