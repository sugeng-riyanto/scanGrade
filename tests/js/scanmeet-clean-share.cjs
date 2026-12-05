/* Exact rendered template and app JS; transport is intentionally synthetic. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const html = fs.readFileSync(0, 'utf8');
const code = fs.readFileSync(process.argv[2], 'utf8');
const fixture = new JSDOM(html, {url: 'https://scanmeet.example.test', runScripts:'outside-only', pretendToBeVisual:true});
const w = fixture.window, d = w.document;
const query = key => d.querySelector('[data-sm-' + key + ']');
const media = query('share-media'), panel = query('clean-shell'), fallbackClose = query('clean-close');
const open = query('view-full'), audio = query('audio-tracks'), leave = query('leave');
let fullscreen = null;
Object.defineProperty(d, 'fullscreenElement', {get: () => fullscreen});
d.exitFullscreen = async () => { fullscreen = null; d.dispatchEvent(new w.Event('fullscreenchange')); };
w.matchMedia = () => ({matches:false,addEventListener(){}});
w.fetch = async () => ({ok:true,json:async()=>({url:'wss://data.example.test',token:'synthetic'})});
const shareTrack = {kind:'video',attach:()=>d.createElement('video'),detach(){}};
const audioTrack = {kind:'audio',attach:()=>d.createElement('audio'),detach(){}};
const sharePub = {source:'screen_share',kind:'video',track:shareTrack,trackSid:'share',isMuted:false,setSubscribed(){}};
const audioPub = {source:'microphone',kind:'audio',track:audioTrack,trackSid:'audio',isMuted:false,setSubscribed(){}};
const remote = {identity:'private-presenter',name:'Synthetic presenter',trackPublications:new Map([['share',sharePub],['audio',audioPub]])};
let room;
class Room {
  constructor(){
    room=this; this.events=new Map(); this.remoteParticipants=new Map([['remote',remote]]);
    this.localParticipant={trackPublications:new Map(),isCameraEnabled:false,isMicrophoneEnabled:false,isScreenShareEnabled:false};
  }
  on(event,cb){this.events.set(event,cb);return this;}
  async connect(){}
  async startAudio(){}
  async disconnect(){this.events.get('Disconnected')?.();}
}
w.LivekitClient={Room,RoomEvent:new Proxy({}, {get:(_,key)=>key}),
  Track:{Kind:{Video:'video',Audio:'audio'},Source:{Camera:'camera',ScreenShare:'screen_share'}}};
w.eval(code);
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
const key = (target, value) => target.dispatchEvent(new w.KeyboardEvent('keydown',{key:value,bubbles:true,cancelable:true}));
(async()=>{
  assert(open.hidden);
  open.click(); await tick(); assert.equal(fullscreen,null);
  query('join').click(); await tick();
  const video=media.querySelector('video'), remoteAudio=audio.querySelector('audio');
  assert(video && remoteAudio && !open.hidden && !leave.hidden);
  media.requestFullscreen=async () => { fullscreen=media;d.dispatchEvent(new w.Event('fullscreenchange')); };
  open.click(); await tick();
  assert.equal(fullscreen,media);
  assert.deepEqual([...media.children],[video]);
  for (const key of ['lesson-dock','share-caption','view-tools','clean-close','leave','audio-tracks']) {
    assert(query(key) && !media.contains(query(key)), key);
  }
  assert.equal(open.getAttribute('aria-pressed'),'true');
  assert.equal(audio.querySelector('audio'),remoteAudio);
  assert.equal(d.activeElement,media);
  await d.exitFullscreen(); await tick();
  assert.equal(d.activeElement,open);
  assert.equal(media.querySelector('video'),video);
  assert.equal(open.getAttribute('aria-pressed'),'false');

  media.requestFullscreen=async () => { throw new Error('Fullscreen unavailable'); };
  open.click(); await tick();
  assert.equal(panel.dataset.cleanFallback,'true');
  assert.equal(panel.getAttribute('aria-modal'),'true');
  assert(!fallbackClose.hidden);
  assert.equal(d.activeElement,fallbackClose);
  key(fallbackClose,'Tab');
  assert.equal(d.activeElement,fallbackClose);
  key(fallbackClose,'Escape'); await tick();
  assert.equal(panel.dataset.cleanFallback,undefined);
  assert(fallbackClose.hidden);
  assert.equal(d.activeElement,open);
  assert.equal(media.querySelector('video'),video);
  assert.equal(audio.querySelector('audio'),remoteAudio);

  // An ended share closes fallback without disconnecting or selecting another
  // source on behalf of a manual recorder.
  open.click(); await tick();
  sharePub.isMuted=true;room.events.get('TrackMuted')();await tick();
  assert.equal(panel.dataset.cleanFallback,undefined);
  assert(open.hidden && fallbackClose.hidden && !leave.hidden);
  assert.equal(d.activeElement,query('view-tools').querySelector('summary'));
  assert.equal(audio.querySelector('audio'),remoteAudio);

  // The same must be true for an actual fullscreen entry, not just fallback.
  sharePub.isMuted=false;room.events.get('TrackUnmuted')();await tick();
  media.requestFullscreen=async () => {fullscreen=media;d.dispatchEvent(new w.Event('fullscreenchange'));};
  open.click();await tick();assert.equal(fullscreen,media);
  sharePub.isMuted=true;room.events.get('TrackMuted')();await tick();
  assert.equal(fullscreen,null);
  assert(open.hidden && !leave.hidden);
  assert.equal(d.activeElement,query('view-tools').querySelector('summary'));
  console.log('PASS clean native target and fallback, original track/audio, focus and share-end cleanup');
})().catch(err=>{ console.error(err);process.exitCode=1; }).finally(()=>w.close());
