from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_checkout_camera_preview_is_local_and_releases_late_permission():
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and existing JSDOM dev dependency required")
    result = subprocess.run([node, "-e", r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const dom = new JSDOM(`<html lang="id"><div data-scanmeet-lobby>
<video hidden></video><button data-sm-camera></button><button data-sm-mic></button>
<button data-sm-stop></button><button data-sm-copy></button><p data-sm-device-status></p>
<p data-sm-copy-status></p></div></html>`, {
  runScripts:'outside-only',
  url:'https://example.test/scanmeet/rooms/entry?unneeded=1#discard'
});
const {window:w} = dom;
const click = (s) => w.document.querySelector(s).click();
const video = w.document.querySelector('video');
const flush = () => new Promise((resolve)=>setImmediate(resolve));
let resolveMedia;
let input;
let stops = 0;
let copied;
const media = {getTracks:()=>[{stop:()=>{ stops += 1; }}]};
Object.defineProperty(w.navigator,'mediaDevices',{value:{
  getUserMedia: (opts) => { input = opts; return new Promise((resolve)=>{ resolveMedia=resolve; }); }
}});
Object.defineProperty(w.navigator,'clipboard',{value:{writeText:async(text)=>{copied=text;}}});
w.eval(fs.readFileSync('app/static/js/scanmeet-lobby.js','utf8'));
(async () => {
  assert.equal(input,undefined);
  click('[data-sm-camera]');
  assert.equal(input.audio,false);
  assert.equal(input.video,true);
  click('[data-sm-stop]');
  resolveMedia(media);
  await flush();
  assert.equal(stops,1);
  assert.equal(video.hidden,true);
  click('[data-sm-camera]');
  resolveMedia(media);
  await flush();
  assert.equal(video.hidden,false);
  w.dispatchEvent(new w.Event('pagehide'));
  assert.equal(video.hidden,true);
  assert.equal(stops,2);
  click('[data-sm-mic]');
  assert.equal(input.video,false);
  assert.equal(input.audio,true);
  resolveMedia(media);
  await flush();
  assert.equal(video.hidden,true);
  click('[data-sm-stop]');
  assert.equal(stops,3);
  click('[data-sm-copy]');
  await flush();
  assert.equal(copied,'https://example.test/scanmeet/rooms/entry');
  w.close();
})().catch((e)=>{ console.error(e); process.exitCode=1; w.close(); });
"""], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
