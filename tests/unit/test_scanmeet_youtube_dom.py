"""Copying broadcast presets never initiates network traffic."""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_youtube_presets_copy_has_keyboard_fallback_and_no_network():
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and existing JSDOM dev dependency required")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const d = new JSDOM(`<html lang="id"><button data-sm-youtube-open aria-expanded="false"></button>
<details data-sm-youtube-settings><summary>Setelan</summary>
<button data-sm-youtube-copy data-width-height="1280 × 720" data-bitrate="4500"></button>
<button data-sm-youtube-copy data-width-height="854 × 480" data-bitrate="2200"></button>
<textarea data-sm-youtube-copy-text readonly hidden></textarea><p data-sm-youtube-status></p></details>
</html>`, {runScripts:'outside-only'});
const w=d.window, q=s=>w.document.querySelector(s);
const wait=()=>new Promise(r=>setImmediate(r));
const writes=[];
w.fetch=()=>{throw Error('menu must not use network');};
const clip={writeText:async value=>writes.push(value)};
Object.defineProperty(w.navigator,'clipboard',{value:clip});
w.eval(fs.readFileSync('app/static/js/scanmeet-youtube.js','utf8'));
(async()=>{
  q('[data-sm-youtube-open]').click();await wait();
  const pane=q('[data-sm-youtube-settings]');
  assert.equal(pane.open,true);
  assert.equal(w.document.activeElement,pane.querySelector('summary'));
  const buttons=pane.querySelectorAll('button');
  buttons[0].click();await wait();
  assert.match(writes[0],/1280 × 720, 30 fps/);assert.match(writes[0],/H\.264 CBR 4500 kbps/);
  assert.match(writes[0],/RTMPS/);assert.match(writes[0],/128 kbps, 44\.1 kHz/);
  clip.writeText=async()=>{throw Error('clipboard unavailable');};
  buttons[1].click();await wait();
  const fallback=q('[data-sm-youtube-copy-text]');
  assert.equal(fallback.hidden,false);assert.equal(fallback.readOnly,true);
  assert.match(fallback.value,/854 × 480, 30 fps/);assert.match(fallback.value,/2200 kbps/);
  assert.equal(w.document.activeElement,fallback);
  w.close();
})().catch(error=>{console.error(error);process.exitCode=1;w.close();});
"""
    result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
