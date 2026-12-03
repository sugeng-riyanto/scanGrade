"""Reading mode leaves native scrolling alone; drawing is explicitly enabled."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
GRADE = ROOT / "app/templates/teacher/grade_detail.html"
NODE = shutil.which("node")


def test_both_teacher_canvas_variants_release_scroll():
    page = GRADE.read_text(encoding="utf-8")
    assert "mode: 'pan'" in page
    assert page.count(":class=\"{'is-annotating': mode !== 'pan'}\"") == 2
    assert page.count("mode === 'pan' || loadingOverlayPage === page ? {pointerEvents: 'none'} : {}") == 2
    assert ".full-canvas-wrap.is-annotating { touch-action: none; }" in page
    assert "touch-action: pan-y pinch-zoom" in page
    assert "addEventListener('touchcancel',onUp)" in page


@pytest.mark.skipif(not NODE, reason="requires Node")
def test_actual_pointer_handlers_are_idle_in_scroll_and_save_strokes_once():
    page = GRADE.read_text(encoding="utf-8")
    start = page.index("        setupEvents() {")
    end = page.index("        saveState()", start)
    program = r"""
const assert=require('node:assert/strict');
const handlers={};
let strokes=0, saves=0, boxes=0, captures=0;
const ctx={beginPath(){},moveTo(){},lineTo(){},stroke(){strokes++},arc(){},fill(){strokes++}};
const canvas={width:400,height:800,
  getBoundingClientRect(){return {left:0,top:0,width:400,height:800}},
  addEventListener(k,fn){handlers[k]=fn},
  setPointerCapture(){captures++}
};
const app={canvas,ctx,mode:'pan',page:1,loadingOverlayPage:null,
  addTeacherTextBox(){boxes++},saveState(){saves++},scheduleSave(){},
  closeAllTools(){this.toolsClosed=true},
""" + page[start:end] + r"""
};
const event=(pointerId, clientX=50)=>({pointerId,button:0,isPrimary:true,clientX,clientY:50});
app.setupEvents();
handlers.pointerdown(event(1)); handlers.pointermove(event(1,70)); handlers.pointerup(event(1));
assert.deepEqual([strokes,saves,boxes,captures],[0,0,0,0]);
assert.equal(handlers.wheel,undefined);
app.setMode('pen');
handlers.pointerdown(event(1)); handlers.pointermove(event(1,70));
handlers.pointercancel(event(1)); handlers.lostpointercapture(event(1));
assert.deepEqual([strokes,saves,captures],[1,1,1]);
app.setMode('pan');
handlers.pointerdown(event(2)); handlers.pointermove(event(2,70)); handlers.pointerup(event(2));
assert.equal(saves,1); assert.equal(app.toolsClosed,true);
app.setMode('text'); handlers.pointerdown(event(3)); assert.equal(boxes,1);
"""
    result = subprocess.run([NODE, "-"], input=program, capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr
