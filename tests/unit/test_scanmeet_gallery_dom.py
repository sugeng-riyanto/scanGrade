"""Forty admitted synthetic attendees, rendered media and subscription bounds."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("moderation", [False, True], ids=["participant", "host-controls"])
def test_scanmeet_gallery_pages_and_on_page_video_subscriptions(moderation):
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and existing JSDOM dev dependency required")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const showControls = process.argv[1] === '1';
const moderationRoute = '/scanmeet/rooms/test/moderate-media';
const menu = '<dialog id="sm-room-media-menu" data-sm-media-menu><h3 data-sm-media-name></h3>'
 + '<button data-sm-media-microphone></button><button data-sm-media-camera></button>'
 + '<button data-sm-media-close></button><p data-sm-media-dialog-feedback></p>'
 + '</dialog><p data-sm-media-feedback></p>';
const dom = new JSDOM(`<html lang="en">
<section data-sm-call ${showControls ? 'data-moderate-media="'+moderationRoute+'"' : ''} data-ticket="/scanmeet/test/ticket" data-sdk="/static/vendor/livekit/pinned.js">
  <button data-sm-join></button><button data-sm-leave hidden></button>
  <input type="checkbox" data-sm-audio-only><input data-sm-call-csrf value="synthetic">
  <p data-sm-call-status></p><section data-sm-share-focus hidden><h3 data-sm-share-caption></h3>
  <div data-sm-share-media></div></section><ul data-sm-tracks hidden></ul><p data-sm-gallery-empty></p>
  <div data-sm-gallery-nav hidden><button data-sm-gallery-prev></button><p data-sm-gallery-count></p>
  <button data-sm-gallery-next></button></div><div data-sm-audio-tracks hidden></div>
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
 'TrackSubscribed','TrackUnsubscribed','LocalTrackPublished','LocalTrackUnpublished','Reconnecting','Reconnected','Disconnected','AudioPlaybackStatusChanged'
].map(event=>[event,event]));
const remotes = new Map();
function person(n,name='Participant '+n) {
  const value={identity:'opaque-'+n,name,trackPublications:new Map()};
  for (const [kind,source] of [['audio','microphone'],['video','camera']]) add(value,kind,source);
  return value;
}
function measure() {
  const count = [...remotes.values()].filter(p=>p.trackPublications.get('camera')?.isDesired).length;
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
 const menuButtons = [...$('tracks').querySelectorAll('.sm-room-tile-menu')];
 assert.equal(menuButtons.length,showControls?3:0);
 if(showControls) {
   assert.equal($('tracks').firstElementChild.querySelector('button'),null);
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
    result = subprocess.run([node, "-e", script, "1" if moderation else "0"], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
