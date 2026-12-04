import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_chroma_key_removes_green_not_subject():
    script = r"""
const assert = require('node:assert/strict');
global.window = {};
require('./app/static/js/scanmeet-background.js');
const {greenAlpha} = window.ScanMeetBackground;
assert.equal(greenAlpha(22,178,57),0);
assert.equal(greenAlpha(237,84,60),255);
assert.equal(greenAlpha(230,224,221),255);
assert.equal(greenAlpha(10,50,10),255);
assert.ok(greenAlpha(42,85,47)>0 && greenAlpha(42,85,47)<255);
"""
    result = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_effect_camera_cannot_publish_before_processed_track_is_live():
    s = (ROOT / "app/static/js/scanmeet-call.js").read_text("utf-8")
    method = s[s.index("  async function cameraWithEffects("):s.index("  function bindToggle(")]
    assert (method.index("await track.setProcessor(processor)") <
            method.index("processor.processedTrack?.readyState") <
            method.index("await me.publishTrack(track"))
    assert "controls.audioOnly.checked)" in method
    error = method.split("} catch (error)", 1)[1]
    assert "track.stop()" in error
    assert "await processor.destroy()" in error
    assert "setCameraEnabled(true)" not in error
