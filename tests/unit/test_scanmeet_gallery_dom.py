"""Forty admitted synthetic attendees, rendered media and subscription bounds."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("moderation, personal", [(False, False), (True, False), (True, True)],
                         ids=["participant", "host-controls", "personal-layout"])
def test_scanmeet_gallery_pages_and_on_page_video_subscriptions(moderation, personal):
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and existing JSDOM dev dependency required")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const showControls = process.argv[1] === '1';
const personal = process.argv[2] === '1';
const view = '<div data-sm-view><div data-sm-view-tools hidden><select data-sm-view-mode>'
 + '<option value="auto">Auto</option><option value="gallery">Gallery</option><option value="split">Split</option><option value="share">Share</option></select>'
 + '<select data-sm-camera-fit><option value="contain">Fit</option><option value="cover">Fill</option></select>'
 + '<button data-sm-view-full hidden></button><button data-sm-view-unpin hidden></button><p data-sm-view-status></p></div>'
 + '<section data-sm-speaker hidden><h3 data-sm-speaker-caption></h3><div data-sm-speaker-media></div></section>'
 + '<p data-sm-view-no-share hidden></p>';
const moderationRoute = '/scanmeet/rooms/test/moderate-media';
const menu = '<dialog id="sm-room-media-menu" data-sm-media-menu><h3 data-sm-media-name></h3>'
 + '<button data-sm-media-microphone></button><button data-sm-media-camera></button>'
 + '<button data-sm-media-close></button><p data-sm-media-dialog-feedback></p>'
 + '</dialog><p data-sm-media-feedback></p>';
const dom = new JSDOM(`<html lang="en">
<section data-sm-call ${showControls ? 'data-moderate-media="'+moderationRoute+'"' : ''} data-ticket="/scanmeet/test/ticket" data-sdk="/static/vendor/livekit/pinned.js">
  <button data-sm-join></button><button data-sm-leave hidden></button>
  <input type="checkbox" data-sm-audio-only><input data-sm-call-csrf value="synthetic">
  <p data-sm-call-status></p>${personal ? view : ''}<section data-sm-share-focus hidden><h3 data-sm-share-caption></h3>
  <div data-sm-clean-shell><div data-sm-share-media tabindex="-1"></div>
  <button data-sm-clean-close hidden></button></div></section><ul data-sm-tracks hidden></ul><p data-sm-gallery-empty></p>
  <div data-sm-gallery-nav hidden><button data-sm-gallery-prev></button><p data-sm-gallery-count></p>
  <button data-sm-gallery-next></button></div>${personal ? '</div>' : ''}<div data-sm-audio-tracks hidden></div>
${showControls ? menu : ''}</section></html>`,{runScripts:'outside-only',url:'https://scanmeet.invalid/'});
const w = dom.window;
w.HTMLDialogElement.prototype.showModal = function(){this.open=true;};
w.HTMLDialogElement.prototype.close = function(){this.open=false;this.dispatchEvent(new w.Event('close'));};

const $ = key => w.document.querySelector('[data-sm-' + key + ']');
const wait = () => new Promise(resolve => setImmediate(resolve));
const names = () => [...$('tracks').querySelectorAll('.sm-room-tile-name')].map(x=>x.textContent);
const tiles = () => $('tracks').querySelectorAll('.sm-room-tile').length;
const mediaVideo = () => $('tracks').querySelectorAll('video').length;
const audioCount = () => $('audio-tracks').querySelectorAll('audio').length;
const controls = {
  prev: $('gallery-prev'), next: $('gallery-next'), soundOnly: $('audio-only'),
  counter: $('gallery-count'), placeholder: $('gallery-empty'), focus: $('share-focus'),
};
const sizes = {};
w.matchMedia = (key) => sizes[key] = {matches:false,callback:null,addEventListener(_, cb){this.callback=cb;}};
Object.defineProperty(w.navigator,'connection',{value:{saveData:true}});
function viewport(desktop, tablet) {
  for (const [key, value] of [['(min-width: 64rem)',desktop],['(min-width: 48rem)',tablet]]) {
    const state=sizes[key];
    if (state.matches!==value) {state.matches=value;state.callback();}
  }
}

let active, sdkLoads=0, tickets=0, maxWantedCameras=0;
const history = [];
const events = Object.fromEntries([
 'ParticipantConnected','ParticipantDisconnected','ParticipantNameChanged','TrackPublished','TrackUnpublished','TrackMuted','TrackUnmuted',
 'TrackSubscribed','TrackUnsubscribed','ActiveSpeakersChanged','LocalTrackPublished','LocalTrackUnpublished','Reconnecting','Reconnected','Disconnected','AudioPlaybackStatusChanged'
].map(event=>[event,event]));
const remotes = new Map();
function person(n,name='Participant '+n) {
  const value={identity:'opaque-'+n,name,trackPublications:new Map()};
  for (const [kind,source] of [['audio','microphone'],['video','camera']]) add(value,kind,source);
  return value;
}
function measure() {
  const count = [...active.remoteParticipants.values()].filter(p=>p.trackPublications.get('camera')?.isDesired).length;
  maxWantedCameras=Math.max(maxWantedCameras,count);
}
function add(participant,kind,source) {
  const track={kind,attached:null,
   attach(){const el=w.document.createElement(kind === 'audio' ? 'audio' : 'video'); el.dataset.source=source;
     el.dataset.owner=participant.identity; this.attached=el; return el;},
   detach(el){assert.equal(this.attached,el); this.attached=null;},
  };
  const publication={kind,source,isDesired:false,isMuted:false,track:null,trackSid:participant.identity+':'+source,stubTrack:track,
    setSubscribed(value){
      assert.notEqual(this.isDesired,value);
      this.isDesired=value;
      history.push([participant.identity,source,value]);
      measure();
      if(value) {this.track=track;active.emit('TrackSubscribed',track,this,participant);}
      else {this.track=null;active.emit('TrackUnsubscribed',track,this,participant);}
    },
  };
  participant.trackPublications.set(source,publication);
  return publication;
}
for(let n=1;n<=39;n++) remotes.set('p'+n,person(n,n===1?'<b>Participant 1</b>':undefined));
const firstShare=add(remotes.get('p18'),'video','screen_share');
const firstShareAudio=add(remotes.get('p18'),'audio','screen_share_audio');
const secondShare=add(remotes.get('p28'),'video','screen_share');
const unsupported=add(remotes.get('p1'),'video','unknown');

const sdk={RoomEvent:events,Track:{Kind:{Audio:'audio',Video:'video'},Source:{Camera:'camera',ScreenShare:'screen_share'}},Room:class {
 constructor(){active=this;this.handlers={};this.remoteParticipants=remotes;this.localParticipant={identity:'me',name:'Should not render raw local identity'};}
 on(name,fn){this.handlers[name]=fn;}
 emit(name,...args){this.handlers[name]?.(...args);}
 async connect(host,token,options){assert.equal(host,'wss://synthetic.invalid');assert.equal(token,'synthetic-only');assert.equal(options.autoSubscribe,false);}
 async disconnect(){this.emit('Disconnected');}
}};
const append=w.document.head.append.bind(w.document.head);
w.document.head.append=(script)=> {sdkLoads++;append(script);setImmediate(()=>{w.LivekitClient=sdk;script.onload();});};
const moderationCalls=[];
w.fetch=async(url,options)=> {
  if(url===moderationRoute) {
    assert.equal(options.method,'POST');
    assert.equal(options.headers['X-CSRF-Token'],'synthetic');
    assert.equal(options.headers['Content-Type'],'application/json');
    moderationCalls.push(JSON.parse(options.body));
    if(moderationCalls.length===2) return {ok:false,status:403};
    return {ok:true,status:200,json:async()=>({status:moderationCalls.length===1?'already_off':'muted'})};
  }
  tickets++;return {ok:tickets>1,json:async()=>({url:'wss://synthetic.invalid',token:'synthetic-only'})};
};
w.eval(fs.readFileSync('app/static/js/scanmeet-call.js','utf8'));

(async()=>{
 assert.equal(sdkLoads,0);assert.equal(tickets,0);assert.equal($('gallery-nav').hidden,true);
 assert.equal(controls.soundOnly.checked,true);
 $('join').click();await wait();await wait();
 assert.equal(sdkLoads,1);assert.equal(tickets,1);assert.equal(tiles(),0);
 assert.equal(active,undefined);assert.equal(audioCount(),0);assert.equal($('gallery-nav').hidden,true);
 $('join').click();await wait();await wait();
 assert.equal(sdkLoads,1);assert.equal(tickets,2);assert.equal(tiles(),4);
 assert.equal(mediaVideo(),0);assert.equal(audioCount(),40);assert.equal(firstShareAudio.isDesired,true);
 assert.equal(controls.focus.hidden,true);assert.equal(controls.placeholder.hidden,true);
 assert.equal(controls.counter.textContent,'Page 1/10 · 1–4 of 40');
 assert.equal(controls.prev.disabled,true);assert.equal(controls.next.disabled,false);
 assert.deepEqual(names(),['You','<b>Participant 1</b>','Participant 2','Participant 3']);
 assert.equal($('tracks').querySelector('b'),null);
 const menuButtons = [...$('tracks').querySelectorAll('.sm-room-tile-menu:not(.sm-room-tile-pin)')];
 assert.equal(menuButtons.length,showControls?3:0);
 if(showControls) {
   assert.equal($('tracks').firstElementChild.querySelector('button:not(.sm-room-tile-pin)'),null);
   const first = menuButtons[0];
   assert.match(first.getAttribute('aria-label'),/^Media controls for /);
   first.click();assert.equal($('media-menu').open,true);
   assert.equal($('media-name').textContent,'<b>Participant 1</b>');
   // An operator can send a stop request even if listening in audio-only mode.
   assert.equal($('media-camera').disabled,false);
   $('media-camera').click();$('media-camera').click();await wait();
   assert.equal(moderationCalls.length,1);
   assert.deepEqual(moderationCalls[0],{identity:'opaque-1',action:'stop_camera'});
   assert.match($('media-feedback').textContent,/already off/);assert.equal($('media-menu').open,false);
   first.click();$('media-microphone').click();await wait();
   assert.equal($('media-menu').open,true);
   assert.match($('media-dialog-feedback').textContent,/not available to you/);
   assert.deepEqual(moderationCalls[1],{identity:'opaque-1',action:'mute_microphone'});
   $('media-close').click();
   first.click();$('media-microphone').click();await wait();
   assert.equal(moderationCalls.length,3);
   assert.match($('media-feedback').textContent,/microphone was muted/);
   assert.equal(audioCount(),40);assert.equal(mediaVideo(),0);
 }

 controls.soundOnly.checked=false;controls.soundOnly.dispatchEvent(new w.Event('change'));
 assert.equal(mediaVideo(),3);assert.equal(unsupported.isDesired,false);
 assert.equal($('share-media').querySelector('video').dataset.owner,'opaque-18');
 assert.equal(firstShare.isDesired,true);assert.equal(secondShare.isDesired,false);assert.equal(controls.focus.hidden,false);
 const shareElement=$('share-media').querySelector('video');
 controls.next.click();
 assert.equal(controls.counter.textContent,'Page 2/10 · 5–8 of 40');
 assert.equal(mediaVideo(),4);assert.equal(audioCount(),40);
 assert.equal(remotes.get('p1').trackPublications.get('camera').isDesired,false);
 assert.equal(remotes.get('p5').trackPublications.get('camera').isDesired,true);
 assert.equal($('share-media').querySelector('video'),shareElement);
 const late=remotes.get('p1').trackPublications.get('camera');
 active.emit('TrackSubscribed',late.stubTrack,late,remotes.get('p1'));
 assert.equal($('tracks').querySelector('video[data-owner="opaque-1"]'),null);
 assert.equal(maxWantedCameras,4);
 controls.prev.click();assert.deepEqual(names(),['You','<b>Participant 1</b>','Participant 2','Participant 3']);
 controls.next.click();

 viewport(false,true);await wait();
 assert.equal(tiles(),9);assert.equal(controls.counter.textContent,'Page 1/5 · 1–9 of 40');
 controls.next.click();
 assert.equal(mediaVideo(),9);assert.equal(controls.counter.textContent,'Page 2/5 · 10–18 of 40');
 let switchAt=history.length;
 controls.next.click();
 const videoSwitches=history.slice(switchAt).filter(([,source])=>source==='camera').map(([,,want])=>want);
 assert.deepEqual(videoSwitches,[...Array(9).fill(false),...Array(9).fill(true)]);
 viewport(true,true);await wait();
 assert.equal(tiles(),16);assert.equal(mediaVideo(),16);
 assert.equal(controls.counter.textContent,'Page 2/3 · 17–32 of 40');
 assert.equal($('share-media').querySelector('video'),shareElement);
 controls.next.click();
 assert.equal(tiles(),8);assert.equal(controls.counter.textContent,'Page 3/3 · 33–40 of 40');
 assert.equal(controls.next.disabled,true);
 assert.equal(audioCount(),40);
 assert.equal(maxWantedCameras,16);

 const captions=names();
 active.remoteParticipants=new Map([...remotes].reverse());
 active.emit('Reconnected');assert.deepEqual(names(),captions);
 // Empty page collapses to the final nonempty page as remote attendees depart.
 for(let n=32;n<=39;n++) active.remoteParticipants.delete('p'+n);
 active.emit('ParticipantDisconnected');await wait();
 assert.equal(controls.counter.textContent,'Page 2/2 · 17–32 of 32');
 assert.equal(mediaVideo(),16);assert.equal(audioCount(),32);
 firstShare.isMuted=true;active.emit('TrackMuted');await wait();
 assert.equal(firstShare.isDesired,false);assert.equal(secondShare.isDesired,true);
 assert.equal($('share-media').querySelector('video').dataset.owner,'opaque-28');

 if (personal) {
   const switchTo = (name) => { $('view-mode').value=name; $('view-mode').dispatchEvent(new w.Event('change')); };
   const speakerVideo = () => $('speaker-media').querySelector('video');
   assert.equal($('view-tools').hidden,false);
   switchTo('gallery');
   assert.equal(controls.focus.hidden,true);assert.equal(secondShare.isDesired,false);
   $('tracks').querySelector('.sm-room-tile-pin').click();
   assert.equal(speakerVideo().dataset.owner,'opaque-16');
   assert.equal($('speaker-caption').textContent,'Pinned: Participant 16');
   controls.prev.click();
   assert.equal(speakerVideo().dataset.owner,'opaque-16');
   assert.equal(mediaVideo(),14);assert.equal(audioCount(),32);
   switchTo('split');
   assert.equal($('tracks').hidden,true);assert.equal($('gallery-nav').hidden,true);
   assert.equal(speakerVideo().dataset.owner,'opaque-16');assert.equal(secondShare.isDesired,true);
   assert.equal([...active.remoteParticipants.values()].filter(p=>p.trackPublications.get('camera')?.isDesired).length,1);
   $('camera-fit').value='cover';$('camera-fit').dispatchEvent(new w.Event('change'));
   assert.equal($('view').dataset.fit,'cover');
   active.activeSpeakers=[remotes.get('p28')];active.emit('ActiveSpeakersChanged');await wait();
   assert.equal(speakerVideo().dataset.owner,'opaque-16');
   active.remoteParticipants.delete('p16');active.emit('ParticipantDisconnected');await wait();
   assert.equal(speakerVideo().dataset.owner,'opaque-28');assert.equal($('view-unpin').hidden,true);
   assert.match($('view-status').textContent,/left/);
   assert.equal(audioCount(),31);
   switchTo('share');assert.equal(speakerVideo(),null);
   secondShare.isMuted=true;active.emit('TrackMuted');await wait();
   assert.equal($('view-no-share').hidden,false);
   secondShare.isMuted=false;active.emit('TrackUnmuted');await wait();
   switchTo('split');
   // Browser-native fullscreen may contain only the material mount, never the gallery.
   let nativeRequests=0;
   let fullscreenElement=null;
   const material=$('share-media');
   const materialVideo=material.querySelector('video');
   Object.defineProperty(w.document,'fullscreenElement',{get:()=>fullscreenElement});
   $('view').requestFullscreen=async()=>{assert.fail('The whole view must never enter fullscreen');};
   material.requestFullscreen=async()=>{nativeRequests++;fullscreenElement=material;w.document.dispatchEvent(new w.Event('fullscreenchange'));};
   w.document.exitFullscreen=async()=>{fullscreenElement=null;w.document.dispatchEvent(new w.Event('fullscreenchange'));};
   assert.equal(nativeRequests,0);
   $('view-full').click();await wait();assert.equal(nativeRequests,1);
   assert.equal(fullscreenElement,material);assert.equal(material.querySelector('video'),materialVideo);
   assert.equal(material.contains($('view-full')),false);assert.equal(material.contains($('tracks')),false);
   assert.equal($('view').dataset.layout,'share');assert.equal($('view-full').getAttribute('aria-pressed'),'true');
   $('view-full').click();await wait();assert.equal(fullscreenElement,null);
   assert.equal($('view').dataset.layout,'split');assert.equal(w.document.activeElement,$('view-full'));
   material.requestFullscreen=async()=>{throw new Error('denied');};
   $('view-full').click();await wait();
   assert.equal($('clean-shell').dataset.cleanFallback,'true');assert.equal($('clean-shell').getAttribute('role'),'dialog');
   assert.equal(w.document.activeElement,$('clean-close'));
   $('clean-close').dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
   await wait();
   assert.equal($('clean-shell').dataset.cleanFallback,undefined);assert.equal($('view').dataset.layout,'split');
   assert.equal(w.document.activeElement,$('view-full'));
   $('view-full').click();await wait();assert.equal($('clean-shell').dataset.cleanFallback,'true');
   controls.soundOnly.checked=true;controls.soundOnly.dispatchEvent(new w.Event('change'));
   assert.equal($('clean-shell').dataset.cleanFallback,undefined);assert.equal(secondShare.isDesired,false);
   assert.equal(speakerVideo(),null);assert.equal(audioCount(),31);
   assert.equal(maxWantedCameras,16);assert.equal(tickets,2);assert.equal(moderationCalls.length,3);
   $('leave').click();await wait();assert.equal($('view-tools').hidden,true);
   w.close();return;
 }
 w.document.documentElement.lang='id';await wait();
 assert.equal(controls.counter.textContent,'Halaman 2/2 · 17–32 dari 32');
 assert.match($('share-caption').textContent,/^Layar dibagikan oleh/);
 controls.soundOnly.checked=true;controls.soundOnly.dispatchEvent(new w.Event('change'));
 assert.equal(mediaVideo(),0);assert.equal(audioCount(),32);
 assert.equal(secondShare.isDesired,false);assert.equal(controls.focus.hidden,true);
 $('leave').click();await wait();
 assert.equal($('tracks').hidden,true);assert.equal($('gallery-nav').hidden,true);
 assert.equal(controls.placeholder.hidden,false);assert.equal(audioCount(),0);
 w.close();
})().catch(error=>{console.error(error);process.exitCode=1;w.close();});
"""
    result = subprocess.run([node, "-e", script, "1" if moderation else "0", "1" if personal else "0"], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
