/* Pass an exact render of room.html (host or participant) on stdin. LiveKit and all media are synthetic. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const app = fs.readFileSync(process.argv[2], 'utf8');
const html = fs.readFileSync(0,'utf8');
const {window:w} = new JSDOM(html,{url:'https://scanmeet.example.test',runScripts:'outside-only',pretendToBeVisual:true});
const d=w.document, q=key=>d.querySelector('[data-sm-'+key+']');
const expectedHost=process.argv[3] !== 'audience';
const entry=q('preview-entry'), panel=q('preview-panel'), toggle=q('preview-toggle'), shareMount=q('share-media');
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
const key=(target,value)=>target.dispatchEvent(new w.KeyboardEvent('keydown',{key:value,bubbles:true,cancelable:true}));
const pointer=(target,type,x,y,id=1)=> {
  const e=new w.MouseEvent(type,{clientX:x,clientY:y,bubbles:true,cancelable:true});
  Object.defineProperties(e,{pointerId:{value:id},pointerType:{value:'touch'}});
  target.dispatchEvent(e);
};
Object.defineProperty(w,'innerWidth',{value:390,writable:true});
Object.defineProperty(w,'innerHeight',{value:740,writable:true});
w.matchMedia=()=>({matches:false,addEventListener(){}});
w.fetch=async()=>({ok:true,json:async()=>({url:'wss://media.example.test',token:'synthetic'})});
w.MediaStream=class {
  constructor(tracks){this.tracks=tracks;}
  getVideoTracks(){return this.tracks.filter(t=>t.kind==='video');}
  getAudioTracks(){return this.tracks.filter(t=>t.kind==='audio');}
};
w.HTMLMediaElement.prototype.play=async()=>{};
const makePub=(source,kind) => {
  const sourceTrack=new w.EventTarget();
  Object.assign(sourceTrack,{kind,readyState:'live',enabled:true,muted:false, getSettings:()=>({displaySurface:'monitor'})});
  sourceTrack.stop=()=>{throw Error('Must not stop the live source');};
  return {source,kind,trackSid:source,isMuted:false,setSubscribed(){},track:{kind,mediaStreamTrack:sourceTrack,
    attach:()=>d.createElement(kind),detach(){}}};
};
const localShare=makePub('screen_share','video'), localMic=makePub('microphone','audio'), localCam=makePub('camera','video');
const remoteShare=makePub('screen_share','video');
let room;
class Room {
  constructor(){
    room=this; this.events=new Map(); this.remoteParticipants=new Map([
      ['remote',{identity:'another-person',name:'Synthetic participant',trackPublications:new Map([['remote-share',remoteShare]])}],
    ]);
    this.localParticipant={trackPublications:new Map(),getTrackPublication(source){return this.trackPublications.get(source);}};
    this.localParticipant.setScreenShareEnabled=()=>{throw Error('Must not request a new capture');};
  }
  on(event,cb){this.events.set(event,cb);return this;}
  async connect(){}
  async disconnect(){this.emit('Disconnected');}
  emit(event,...args){this.events.get(event)?.(...args);}
}
w.LivekitClient={Room,RoomEvent:new Proxy({},{get:(_,k)=>k}),Track:{
  Kind:{Video:'video',Audio:'audio'},Source:{ScreenShare:'screen_share',Camera:'camera',Microphone:'microphone'},
}};
function publish(pub){room.localParticipant.trackPublications.set(pub.source,pub);room.emit('LocalTrackPublished',pub);}
function unpublish(pub){room.localParticipant.trackPublications.delete(pub.source);room.emit('LocalTrackUnpublished',pub);}
if(panel) panel.getBoundingClientRect=()=>({left:70,top:420,width:300,height:310});
w.eval(app);
(async()=>{
  assert.equal(Boolean(entry),expectedHost,'role-gated markup');
  q('join').click();await tick();
  if(!expectedHost){
    publish(localShare);await tick();
    assert.equal(q('preview-panel'),null);
    console.log('PASS no presenter controls in audience role even with a mocked local share');
    return;
  }
  assert(entry.hidden && panel.hidden,'remote shares do not start a local preview');
  publish(localShare);publish(localMic);await tick();
  assert(!entry.hidden && panel.hidden,'monitor shares are opt-in, closed by default');
  assert(entry.querySelector('p')?.getAttribute('x-text')?.includes('entire screen'));
  toggle.click();await tick();
  const video=panel.querySelector('video');
  assert(video.muted && video.defaultMuted && video.playsInline);
  assert.equal(video.srcObject.getVideoTracks().length,1);
  assert.equal(video.srcObject.getVideoTracks()[0],localShare.track.mediaStreamTrack);
  assert.equal(video.srcObject.getAudioTracks().length,0);
  assert(!shareMount.contains(panel) && !shareMount.contains(entry),'clean fullscreen cannot contain preview');
  assert.equal(q('preview-mic').dataset.state,'active');
  assert.equal(q('preview-camera').dataset.state,'off');
  publish(localCam);await tick();assert.equal(q('preview-camera').dataset.state,'active');
  localMic.isMuted=true;room.emit('TrackMuted');await tick();assert.equal(q('preview-mic').dataset.state,'off');
  const cameraSource=localCam.track.mediaStreamTrack;
  cameraSource.muted=true;cameraSource.dispatchEvent(new w.Event('mute'));
  assert.equal(q('preview-camera').dataset.state,'paused');
  cameraSource.readyState='ended';cameraSource.dispatchEvent(new w.Event('ended'));
  assert.equal(q('preview-camera').dataset.state,'unavailable');
  pointer(q('preview-move'),'pointerdown',90,450);
  pointer(q('preview-move'),'pointermove',-600,-600);
  pointer(q('preview-move'),'pointerup',-600,-600);
  assert.equal(panel.style.left,'8px');assert.equal(panel.style.top,'8px');
  pointer(q('preview-resize'),'pointerdown',160,540);
  pointer(q('preview-resize'),'pointermove',900,540);
  pointer(q('preview-resize'),'pointerup',900,540);
  assert.equal(panel.style.width,'374px');
  q('preview-shrink').click();assert.equal(panel.style.width,'334px');
  key(q('preview-move'),'ArrowRight');assert.equal(panel.style.left,'24px');
  w.innerWidth=320;w.dispatchEvent(new w.Event('resize'));
  assert.equal(panel.style.width,'304px');assert.equal(panel.style.left,'8px');
  key(q('preview-hide'),'Escape');assert(panel.hidden);
  assert.equal(d.activeElement,toggle);assert.equal(video.srcObject,null);
  toggle.click();await tick();
  room.emit('Reconnecting');assert.equal(panel.querySelector('video'),null);
  room.emit('Reconnected');assert(panel.querySelector('video'));
  unpublish(localShare);await tick();assert(entry.hidden && panel.hidden);
  publish(localShare);await tick();assert(!entry.hidden && panel.hidden);
  toggle.click();await tick();
  q('view-full').click();await tick();
  assert(entry.hidden && panel.hidden,'clean fallback hides preview and its launcher');
  q('clean-close').click();await tick();assert(!entry.hidden && panel.hidden);
  room.emit('Disconnected');
  assert(entry.hidden && panel.hidden && !panel.querySelector('video'));
  console.log('PASS presenter local video/no audio, status, role, pointer movement/resize, controls, clean capture and disconnect');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>w.close());
