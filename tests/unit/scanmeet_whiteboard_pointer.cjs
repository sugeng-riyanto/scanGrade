const {readFileSync} = require('node:fs');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = readFileSync(process.argv[2], 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));

function harness({pointer = true, role = 'yes'} = {}) {
  const ctx = new Proxy({}, {get: () => () => {}});
  const node = () => ({
    events:{}, hidden:false, disabled:false, attrs:{}, dataset:{},
    getContext:() => ctx, setPointerCapture() { throw Error('capture unavailable'); },
    getBoundingClientRect:() => ({left:50,top:100,width:500,height:280}),
    width:1000, height:560, setAttribute(k,v){this.attrs[k]=v;},
    addEventListener(k,fn){this.events[k]=fn;}, focus(){},
  });
  const canvas = node(), fields = Object.fromEntries(['stylus','stylus-hint','width','color','text-label',
    'text','status','publish','undo','redo','copy','csrf'].map(k => [k,node()]));
  fields.width.value = '7'; fields.color.value = '#173762';
  const pencil=node(); pencil.dataset.boardTool='pencil';
  const pen=node(); pen.dataset.boardTool='pen';
  const panel=Object.assign(node(), {
    open:true, dataset:{canEdit:role,live:'/board'},
    querySelector(sel){const k=sel.slice(12,-1);return k==='surface'?canvas:fields[k];},
    querySelectorAll(){return [pencil,pen];},
  });
  const document=Object.assign(node(),{
    querySelector(sel){return sel==='[data-sm-whiteboard]'?panel:null;},
    documentElement:{lang:'id'}, createElement:node,
  });
  const posts=[];
  const window=Object.assign(node(),{
    requestAnimationFrame(){return 5;}, cancelAnimationFrame(){},
    setTimeout(fn,delay){if (!delay) queueMicrotask(fn);return 1;},clearTimeout(){},
  });
  if(pointer) window.PointerEvent=function(){};
  vm.runInNewContext(source, {document, window, navigator:{onLine:true,maxTouchPoints:5}, AbortController,
    fetch:async (_,opt) => {
      if (opt.method === 'POST') posts.push(JSON.parse(opt.body));
      return {status:200,json:async () => ({revision:posts.length,strokes:posts.at(-1)?.strokes ?? []})};
    }});
  const event=(x,y,id=10,type='pen')=>({clientX:x,clientY:y,pointerId:id,pointerType:type,button:0,preventDefault(){}});
  return {window,canvas,pencil,pen,posts,event,fields};
}
(async () => {
  const h=harness(); await settle();
  const {window:w,canvas:c,pencil,pen,posts,event:q,fields}=h;
  pencil.events.click();
  assert.equal(fields.width.disabled,true);
  fields.stylus.events.click();
  assert.equal(fields.stylus.attrs['aria-pressed'],'true');
  c.events.pointerdown(q(55,105,11,'touch'));
  w.events.pointerup(q(100,150,11,'touch'));
  assert.equal(posts.length,0);
  c.events.pointerdown(q(55,105));
  c.events.pointercancel(q(55,105,11,'touch'));
  w.events.pointermove({...q(125,175),getCoalescedEvents:()=>[q(75,125),q(100,125)]});
  w.events.pointerup(q(150,200));
  await settle();
  assert.deepEqual(posts[0].strokes[0], {tool:'pen',width:2,color:'#173762',
    points:[[10,10],[10,10],[50,50],[100,50],[150,150],[200,200]]});
  c.events.pointerdown(q(55,105));
  c.events.lostpointercapture(q(55,105));
  w.events.pointerup(q(150,200));
  assert.equal(posts.length,1);
  pen.events.click();
  assert.equal(fields.width.disabled,false);
  c.events.pointerdown(q(55,105));
  for(let i=0;i<300;i++) w.events.pointermove(q(56+i,125+i/2));
  w.events.pointerup(q(600,500));
  await settle();
  const long=posts[1].strokes[1];
  assert.equal(long.width,7);
  assert.ok(long.points.length<=128);
  assert.deepEqual(long.points[0],[10,10]);
  assert.deepEqual(long.points.at(-1),[1000,560]);
  assert.ok(long.points.some(([x])=>x>100&&x<300));
  fields.stylus.events.click();
  c.events.pointerdown(q(55,105,12,'touch'));
  w.events.pointerup(q(70,130,12,'touch'));
  assert.equal(posts.length,3);
  const viewer=harness({role:'no'}); await settle();
  assert.equal(viewer.canvas.events.pointerdown,undefined);
  assert.equal(viewer.window.events.pointerup,undefined);
  const fallback=harness({pointer:false}); await settle();
  assert.equal(fallback.fields.stylus.hidden,true);
  fallback.canvas.events.mousedown(fallback.event(55,105));
  fallback.window.events.mouseup(fallback.event(70,130));
  assert.equal(fallback.posts.length,1);
})().catch(error => {console.error(error);process.exitCode=1;});
