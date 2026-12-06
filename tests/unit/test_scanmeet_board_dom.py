"""The board uses no periodic network requests while inactive."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_board_polls_only_while_open_and_backs_off_for_save_data_or_errors():
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and existing JSDOM dev dependency required")
    script = r"""
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {JSDOM}=require('jsdom');
const dom=new JSDOM(`<details data-sm-whiteboard data-live="/private/board" data-can-edit="no">
<summary>Board</summary><canvas data-board-surface></canvas><p data-board-status></p>
</details>`, {runScripts:'outside-only',pretendToBeVisual:true,url:'https://scanmeet.invalid/'});
const w=dom.window, p=w.document.querySelector('details'), timers=new Map();
let open=false, hidden=false, online=true, dataSaver=true, requests=0, fail=false, seq=0;
Object.defineProperty(p,'open',{get:()=>open});
Object.defineProperty(w.document,'hidden',{get:()=>hidden});
Object.defineProperty(w.navigator,'onLine',{get:()=>online});
Object.defineProperty(w.navigator,'connection',{value:{get saveData(){return dataSaver;}}});
const toggle=()=>p.dispatchEvent(new w.Event('toggle'));
w.setTimeout=(fn,ms)=>{timers.set(++seq,{fn,ms});return seq;};
w.clearTimeout=(id)=>timers.delete(id);
w.HTMLCanvasElement.prototype.getContext=()=>({clearRect(){}});
w.fetch=async(url,options)=>{
  requests++;
  assert.match(url, /^\/private\/board\?revision=/);
  assert.equal(options.cache, 'no-store');
  assert.ok(options.signal);
  if(fail) throw Error('offline fixture');
  return {status:200,json:async()=>({revision:0,strokes:[]})};
};
const delays=()=>[...timers.values()].map(x=>x.ms);
const fire=async(ms)=>{
  const match=[...timers].find(([_id,v])=>v.ms===ms);
  assert.ok(match,'missing poll '+ms+' among '+delays());
  timers.delete(match[0]);
  await match[1].fn();
};
w.eval(fs.readFileSync('app/static/js/scanmeet-board.js','utf8'));
(async()=>{
  assert.deepEqual(delays(),[]);assert.equal(requests,0);
  open=true;toggle();await fire(0);
  assert.equal(requests,1);assert.deepEqual(delays(),[6000]);
  fail=true;await fire(6000);assert.deepEqual(delays(),[12000]);
  await fire(12000);assert.deepEqual(delays(),[24000]);
  await fire(24000);assert.deepEqual(delays(),[30000]);
  hidden=true;w.document.dispatchEvent(new w.Event('visibilitychange'));
  assert.deepEqual(delays(),[]);
  hidden=false;online=false;w.dispatchEvent(new w.Event('offline'));
  w.document.dispatchEvent(new w.Event('visibilitychange'));assert.deepEqual(delays(),[]);
  fail=false;dataSaver=false;online=true;w.dispatchEvent(new w.Event('online'));
  await fire(0);assert.deepEqual(delays(),[2500]);
  open=false;toggle();assert.deepEqual(delays(),[]);
  assert.equal(requests,5);w.close();
})().catch(e=>{console.error(e);process.exitCode=1;w.close();});
"""
    result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_board_coalesces_pointer_moves_and_reuses_committed_bitmap():
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/jsdom").exists():
        pytest.skip("Node and existing JSDOM dev dependency required")
    script = r"""
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {JSDOM}=require('jsdom');
const dom=new JSDOM(`<details open data-sm-whiteboard data-live="/private/board" data-can-edit="yes">
<summary>Board</summary><canvas data-board-surface width="1000" height="560"></canvas>
<input data-board-color value="#173762"><input data-board-width value="4">
<button data-board-stylus></button><p data-board-stylus-hint></p>
<input data-board-csrf value="synthetic-token"><button data-board-publish></button>
<button data-board-undo></button><button data-board-redo></button><button data-board-copy></button>
<p data-board-status></p></details>`, {runScripts:'outside-only',pretendToBeVisual:true,url:'https://scanmeet.invalid/'});
const w=dom.window, canvas=w.document.querySelector('canvas'), frames=new Map();
w.PointerEvent=w.MouseEvent;
let seq=0, copied=0, composed=0, textPaint=0, sent;
w.requestAnimationFrame=(fn)=>{frames.set(++seq,fn);return seq;};
w.cancelAnimationFrame=(id)=>frames.delete(id);
const empty=()=>{};
w.HTMLCanvasElement.prototype.getContext=function(){
  if(this!==canvas)return {clearRect:empty,drawImage(){copied++;}};
  return {clearRect:empty,drawImage(){composed++;},fillText(){textPaint++;},save:empty,restore:empty,
    beginPath:empty,moveTo:empty,lineTo:empty,stroke:empty,arc:empty,fill:empty};
};
canvas.getBoundingClientRect=()=>({left:0,top:0,width:1000,height:560});
canvas.setPointerCapture=empty;
w.fetch=async(url,opts)=>{
  if(opts.method==='POST'){
    sent=JSON.parse(opts.body);
    assert.equal(opts.headers['X-CSRF-Token'],'synthetic-token');
    return {status:200,json:async()=>({revision:2})};
  }
  if (url.endsWith('=1')) return {status:200,json:async()=>({unchanged:true})};
  return {status:200,json:async()=>({revision:1,strokes:[
    {tool:'text',color:'#173762',width:4,points:[[10,10]],label:'Existing annotation'}
  ]})};
};
function gesture(name,x){
  const event=new w.MouseEvent(name,{button:0,bubbles:true,clientX:x,clientY:80});
  Object.defineProperty(event,'pointerId',{value:1});
  canvas.dispatchEvent(event);
}
w.eval(fs.readFileSync('app/static/js/scanmeet-board.js','utf8'));
(async()=>{
  await new Promise(resolve=>w.setTimeout(resolve,15));
  assert.equal(textPaint,1);
  gesture('pointerdown',20);
  for(let i=0;i<40;i++)gesture('pointermove',21+i);
  assert.equal(copied,1);assert.equal(frames.size,1);assert.equal(textPaint,1);
  const [key,run]=[...frames][0];frames.delete(key);run();
  assert.equal(composed,1);assert.equal(textPaint,1);
  gesture('pointermove',101);
  gesture('pointerup',105);
  await new Promise(resolve=>w.setTimeout(resolve,15));
  assert.equal(frames.size,0);
  assert.equal(sent.revision,1);assert.equal(sent.strokes.length,2);
  assert.deepEqual(sent.strokes[1].points.at(-1),[105,80]);
  assert.equal(textPaint,3); // Final local preview, then confirmed server redraw.
  w.close();
})().catch(e=>{console.error(e);process.exitCode=1;w.close();});
"""
    result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
