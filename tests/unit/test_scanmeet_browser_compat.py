"""Capabilities, not browser names, control the ordinary meeting UI."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_browser_capabilities_do_not_confuse_sending_and_receiving_a_share():
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and jsdom required")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const src = fs.readFileSync('app/static/js/scanmeet-call.js','utf8');
const turns = () => new Promise(done => setImmediate(done));
async function run({webrtc, nativeShare, host, ua, failure}) {
  const dom = new JSDOM('<html lang="en"><div data-sm-call data-ticket="/scanmeet/rooms/fixture/ticket">'+
    '<button data-sm-join></button><button data-sm-leave hidden></button>'+
    '<button data-sm-call-camera hidden></button><button data-sm-call-mic hidden></button>'+
    (host ? '<button data-sm-share hidden></button><p data-sm-share-unavailable hidden></p>' : '')+
    '<input type="checkbox" data-sm-audio-only><input data-sm-call-csrf value="synthetic">'+
    '<p data-sm-call-status></p><div data-sm-tracks></div></div></html>',
    {runScripts:'outside-only',url:'https://scanmeet.invalid/'});
  const w = dom.window, at = key => w.document.querySelector('[data-sm-'+key+']');
  Object.defineProperty(w.navigator,'userAgent',{value:ua});
  if (nativeShare) Object.defineProperty(w.navigator,'mediaDevices',{value:{getDisplayMedia(){}}});
  let tickets=0, connects=0, shares=0;
  const events = new Proxy({}, {get:(_, key)=>key});
  w.LivekitClient={
    isBrowserSupported:()=>webrtc,
    RoomEvent:events, Track:{Kind:{Audio:'audio',Video:'video'},Source:{Camera:'camera',ScreenShare:'screen_share'}},
    Room:class {
      constructor(){
        this.remoteParticipants = new Map();
        this.localParticipant = {
          trackPublications:new Map(), isScreenShareEnabled:false,
          async setScreenShareEnabled(on){shares++;this.isScreenShareEnabled=on;}
        };
      }
      handlers = new Map();
      on(event, fn){this.handlers.set(event, fn);}
      async connect(){
        connects++;
        assert.equal(at('call').dataset.smConnectionPhase,'signaling');
        if (failure === 'signal') throw Error('opaque sensitive fixture');
        this.handlers.get('SignalConnected')?.();
        assert.equal(at('call').dataset.smConnectionPhase,'negotiating-media');
        if (failure === 'media') throw Error('opaque sensitive fixture');
      }
      async disconnect(){}
    }
  };
  w.fetch=async()=>{tickets++;return {ok:failure !== 'ticket',json:async()=>({url:'wss://fixture.invalid',token:'synthetic'})}};
  w.eval(src); at('join').click(); await turns(); await turns();
  if (failure) {
    assert.equal(at('call').dataset.smConnectionPhase,'failed-'+failure);
    assert.equal(at('leave').hidden,true);
    assert.equal(at('join').disabled,false,'the participant can explicitly retry');
    assert(!dom.serialize().includes('opaque sensitive fixture'));
  } else if(!webrtc) {
    assert.equal(at('call').dataset.smConnectionPhase,'unsupported');
    assert.equal(tickets,0); assert.equal(connects,0);
    assert.match(at('call-status').textContent,/up-to-date browser/);
    assert.equal(at('leave').hidden,true);
  } else {
    assert.equal(tickets,1); assert.equal(connects,1);
    assert.equal(at('leave').hidden,false);
    assert.equal(at('call').dataset.smConnectionPhase,'connected');
    if(host){
      assert.equal(at('share').hidden,!nativeShare);
      assert.equal(at('share-unavailable').hidden,nativeShare);
      at('share').click(); await turns();
      assert.equal(shares,Number(nativeShare));
    } else {
      assert.equal(at('share'),null); assert.equal(shares,0);
    }
  }
  w.close();
}
(async()=>{
  await run({webrtc:false,nativeShare:false,host:true,ua:'Unspecified Browser'});
  await run({webrtc:true,nativeShare:false,host:true,ua:'Synthetic Mobile'});
  await run({webrtc:true,nativeShare:true,host:true,ua:'Synthetic Capability'});
  await run({webrtc:true,nativeShare:true,host:false,ua:'Synthetic Desktop Audience'});
  for (const failure of ['ticket','signal','media']) {
    await run({webrtc:true,nativeShare:false,host:true,ua:'Synthetic Failure',failure});
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    subprocess.run([node,"-e",script],cwd=ROOT,check=True,timeout=45)
