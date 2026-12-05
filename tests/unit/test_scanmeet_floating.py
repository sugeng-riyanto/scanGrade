"""The floating presentation is a local view, not a substitute media player."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_geometry_clamps_window_to_visual_viewport():
    js = ROOT / "app/static/js/scanmeet-floating.js"
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const {bound} = require(process.argv[1]);
for (const view of [{w:320,h:632,x:0,y:0},{w:390,h:680,x:0,y:0},
                    {w:768,h:900,x:0,y:0},{w:1366,h:900,x:0,y:0},
                    {w:230,h:160,x:30,y:180}]) {
  const wide = bound({w:2000,h:2000,x:99999,y:-100},view);
  assert(wide.x >= view.x+8 && wide.y >= view.y+8);
  assert(wide.x+wide.w <= view.x+view.w-8);
  assert(wide.y+wide.h <= view.y+view.h-8);
  assert.deepEqual(wide,bound(wide,view));
  const small=bound({w:1,h:1,x:view.x+8,y:view.y+8},view);
  assert.equal(small.w,Math.min(216,view.w-16));
  assert.equal(small.h,Math.min(158,view.h-16));
}
""", str(js)], timeout=10, check=True)


def test_window_controls_are_on_the_live_call_node():
    room = (ROOT / "app/templates/scanmeet/room.html").read_text(encoding="utf-8")
    code = (ROOT / "app/static/js/scanmeet-floating.js").read_text(encoding="utf-8")
    assert room.count("data-sm-call data-ticket") == 1
    for action in ("open", "move", "resize", "restore"):
        assert f"data-sm-window-{action}" in room
    assert "asset_v('js/scanmeet-floating.js')" in room
    for transport in ("fetch(", "getUserMedia(", "cloneNode("):
        assert transport not in code
