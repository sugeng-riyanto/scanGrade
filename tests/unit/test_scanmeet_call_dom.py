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
const dom = new JSDOM(`<html lang="en"><div data-sm-call data-ticket="/scanmeet/rooms/test/ticket" data-sdk="/static/vendor/livekit/pinned.js?v=1">
<button data-sm-join></button><button data-sm-leave hidden></button>
<button data-sm-call-camera hidden></button><button data-sm-call-mic hidden></button>
<input type="checkbox" data-sm-audio-only><input data-sm-call-csrf value="synthetic-test-token">
<select data-sm-camera-quality><option value='auto'>Auto</option><option value='hd'>HD</option></select>
<p data-sm-camera-resolution hidden></p><p data-sm-call-status></p><div data-sm-tracks></div></div></html>`, {runScripts:'outside-only',url:'https://scanmeet.invalid/'});
const w = dom.window;
const $ = (key) => w.document.querySelector('[data-sm-' + key + ']');
const wait = () => new Promise((resolve) => setImmediate(resolve));
let requests = 0, assetRequests = 0, disconnects = 0, active, rejectHd=false, holdHd;
const cameraChanges=[];
Object.defineProperty(w.navigator,'connection',{value:{saveData:true}});
const publication = (kind) => ({
  kind, isDesired: false, setSubscribed(on) {this.isDesired = on;}
});
const audio = publication('audio'), video = publication('video');
const events = Object.fromEntries(['TrackPublished', 'TrackSubscribed', 'TrackUnsubscribed',
'LocalTrackPublished','LocalTrackUnpublished','Reconnecting','Reconnected','Disconnected',
'AudioPlaybackStatusChanged'].map(x => [x,x]));
const sdk = {RoomEvent:events,Track:{Kind:{Audio:'audio',Video:'video'},Source:{Camera:'camera'}},Room:class {
  constructor() {
    this.handlers = {};
    this.remoteParticipants = new Map([['remote',{trackPublications:new Map([['a',audio],['v',video]])}]]);
    this.localParticipant = {
      isCameraEnabled:false, isMicrophoneEnabled:false, isScreenShareEnabled:false,
      async setCameraEnabled(value,capture,publish) {
        cameraChanges.push({value,capture,publish});
        if (rejectHd && capture) throw new w.DOMException('Unsupported frame size','OverconstrainedError');
        if (holdHd && capture) await holdHd;
        this.isCameraEnabled=value;
        this.cameraSize=value ? {width:capture?.resolution?.width ?? 640,height:capture?.resolution?.height ?? 360} : null;
      },
      getTrackPublication(source) {
        assert.equal(source,'camera');
        return this.cameraSize && {track:{mediaStreamTrack:{getSettings:()=>this.cameraSize}}};
      },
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
const append = w.document.head.append.bind(w.document.head);
w.document.head.append = (script) => {
  assert.equal(script.src,'https://scanmeet.invalid/static/vendor/livekit/pinned.js?v=1');
  assetRequests++;
  append(script);
  setImmediate(() => { w.LivekitClient=sdk; script.onload(); });
};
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
  assert.equal(assetRequests,0);
  assert.equal($('audio-only').checked,true);
  assert.equal($('camera-quality').disabled,true);
  $('join').click(); await wait(); await wait();
  assert.equal(requests,1);
  assert.equal($('leave').hidden,false);
  assert.equal(active.localParticipant.isMicrophoneEnabled,false);
  assert.equal(audio.isDesired,true);
  assert.equal(video.isDesired,false);
  $('audio-only').checked=false;
  $('audio-only').dispatchEvent(new w.Event('change')); await wait();
  assert.equal(video.isDesired,true);
  assert.equal($('camera-quality').disabled,false);
  assert.equal($('camera-quality').value,'auto');
  $('call-camera').click(); await wait();
  assert.equal(active.localParticipant.isCameraEnabled,true);
  assert.equal(cameraChanges.at(-1).capture,undefined);
  $('call-camera').click(); await wait();
  $('camera-quality').value='hd';
  $('call-camera').click(); await wait();
  assert.deepEqual(JSON.parse(JSON.stringify(cameraChanges.at(-1))),{
    value:true,capture:{resolution:{width:1280,height:720,frameRate:30}},publish:{simulcast:true}
  });
  assert.equal($('camera-resolution').textContent,'Camera source: 1280 × 720');
  assert.equal($('camera-quality').disabled,true);
  $('call-camera').click(); await wait();
  rejectHd=true;
  $('call-camera').click(); await wait();
  assert.equal(cameraChanges.at(-2).capture.resolution.height,720);
  assert.equal(cameraChanges.at(-1).capture,undefined);
  assert.equal($('camera-resolution').textContent,'Camera source: 640 × 360');
  assert.match($('call-status').textContent,/using automatic/);
  $('call-camera').click(); await wait();
  rejectHd=false;
  let release;
  holdHd=new Promise(r=>{release=r;});
  $('call-camera').click(); await wait();
  $('audio-only').checked=true;
  $('audio-only').dispatchEvent(new w.Event('change')); await wait();
  release(); await wait(); await wait();
  $('audio-only').dispatchEvent(new w.Event('change')); await wait();
  assert.equal(audio.isDesired,true);
  assert.equal(video.isDesired,false);
  assert.equal(active.localParticipant.isCameraEnabled,false);
  assert.equal($('camera-resolution').hidden,true);
  assert.equal($('camera-quality').disabled,true);
  active.emit('Reconnecting'); assert.match($('call-status').textContent,/Reconnecting/);
  active.emit('Reconnected'); assert.match($('call-status').textContent,/Reconnected/);
  assert.equal(requests,1);
  $('leave').click(); await wait();
  assert.equal(disconnects,1);
  assert.equal($('join').hidden,false);
  $('join').click(); await wait();
  assert.equal(requests,2);
  assert.equal(assetRequests,1);
  w.dispatchEvent(new w.Event('pagehide'));
  await wait();
  assert.equal(disconnects,2);
  w.close();
})().catch((err) => { console.error(err); process.exitCode=1; w.close(); });
"""
    result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
