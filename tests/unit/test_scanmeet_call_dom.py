from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_meeting_controls_preserve_admission_and_reduce_video_subscriptions():
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and existing JSDOM dev dependency required")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const dom = new JSDOM(`<html lang="en"><div data-sm-call data-ticket="/scanmeet/rooms/test/ticket">
<button data-sm-join></button><button data-sm-leave hidden></button>
<button data-sm-call-camera hidden></button><button data-sm-call-mic hidden></button>
<input type="checkbox" data-sm-audio-only><input data-sm-call-csrf value="synthetic-test-token">
<p data-sm-call-status></p><div data-sm-tracks></div></div></html>`, {runScripts:'outside-only'});
const w = dom.window;
const $ = (key) => w.document.querySelector('[data-sm-' + key + ']');
const wait = () => new Promise((resolve) => setImmediate(resolve));
let requests = 0, disconnects = 0, active;
const publication = (kind) => ({
  kind, isDesired: false, setSubscribed(on) {this.isDesired = on;}
});
const audio = publication('audio'), video = publication('video');
const events = Object.fromEntries(['TrackPublished', 'TrackSubscribed', 'TrackUnsubscribed',
'LocalTrackPublished','LocalTrackUnpublished','Reconnecting','Reconnected','Disconnected',
'AudioPlaybackStatusChanged'].map(x => [x,x]));
w.LivekitClient = {RoomEvent:events,Track:{Kind:{Audio:'audio',Video:'video'}},Room:class {
  constructor() {
    this.handlers = {};
    this.remoteParticipants = new Map([['remote',{trackPublications:new Map([['a',audio],['v',video]])}]]);
    this.localParticipant = {
      isCameraEnabled:false, isMicrophoneEnabled:false, isScreenShareEnabled:false,
      async setCameraEnabled(value) { this.isCameraEnabled=value; },
      async setMicrophoneEnabled(value) { this.isMicrophoneEnabled=value; }
    };
    active = this;
  }
  on(event, fn) {this.handlers[event] = fn;}
  emit(event) {this.handlers[event]?.();}
  async connect(url, token, options) {
    assert.equal(url,'wss://isolated.invalid'); assert.equal(token,'synthetic-only');
    assert.equal(options.autoSubscribe,false);
  }
  async disconnect() {disconnects++; this.emit('Disconnected');}
}};
w.fetch = async (url, opts) => {
  requests++;
  assert.equal(url,'/scanmeet/rooms/test/ticket');
  assert.equal(opts.method,'POST'); assert.equal(opts.cache,'no-store');
  assert.equal(opts.headers['X-CSRF-Token'],'synthetic-test-token');
  return {ok:true,json:async()=>({url:'wss://isolated.invalid',token:'synthetic-only'})};
};
w.eval(fs.readFileSync('app/static/js/scanmeet-call.js','utf8'));
(async () => {
  assert.equal(requests,0);
  $('join').click(); await wait();
  assert.equal(requests,1);
  assert.equal($('leave').hidden,false);
  assert.equal(active.localParticipant.isMicrophoneEnabled,false);
  assert.equal(audio.isDesired,true);
  assert.equal(video.isDesired,true);
  $('call-camera').click(); await wait();
  assert.equal(active.localParticipant.isCameraEnabled,true);
  $('audio-only').checked=true;
  $('audio-only').dispatchEvent(new w.Event('change')); await wait();
  assert.equal(audio.isDesired,true);
  assert.equal(video.isDesired,false);
  assert.equal(active.localParticipant.isCameraEnabled,false);
  active.emit('Reconnecting'); assert.match($('call-status').textContent,/Reconnecting/);
  active.emit('Reconnected'); assert.match($('call-status').textContent,/Reconnected/);
  assert.equal(requests,1);
  $('leave').click(); await wait();
  assert.equal(disconnects,1);
  assert.equal($('join').hidden,false);
  $('join').click(); await wait();
  assert.equal(requests,2);
  w.dispatchEvent(new w.Event('pagehide'));
  await wait();
  assert.equal(disconnects,2);
  w.close();
})().catch((err) => { console.error(err); process.exitCode=1; w.close(); });
"""
    result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
