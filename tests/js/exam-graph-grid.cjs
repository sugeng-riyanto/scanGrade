'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const grid = require('../../app/static/js/exam-graph-grid.js');

if (process.argv[2] === 'engine') {
  const regular = grid.axis(-1, 12);
  assert.equal(regular.step, 5);
  assert.deepEqual(regular.major, [0,5,10]);
  assert(regular.minor.includes(1) && regular.minor.includes(4));
  assert(!regular.minor.some(v => regular.major.includes(v)));
  assert.equal(grid.axis(.00012,.00058).step, .0001);
  assert.equal(grid.axis(10,10).step,null);
  assert.equal(grid.axis(117,153).step,10);
  assert(grid.axis(117,153).major.every(v => v >= 117));
  const narrow = grid.axis(1e9,1e9+2);
  assert(new Set(grid.tickLabels(narrow.major,'en')).size === narrow.major.length);
  console.log('PASS distinct major and minor scientific ticks, shifted origin and readable labels');
  process.exit();
}
const {JSDOM} = require('jsdom');
const {window:w} = new JSDOM(fs.readFileSync(0,'utf8'), {runScripts:'outside-only'});
const doc = w.document, panel = doc.querySelector('[data-sg-fit-panel]');
panel.open = true;
const q = key => panel.querySelector('[data-fit-' + key + ']');
const title = doc.querySelector('[data-fit-native-title]');
let captured = [], screenshotSrc = '';
w.HTMLCanvasElement.prototype.getContext = () => ({
  fillRect(){}, drawImage(){}, fillText(text){captured.push(text);},
});
w.Image = class {set src(value){ screenshotSrc = value; this.onload?.(); }};
for (const file of ['exam-graph-fit.js','exam-graph-grid.js','exam-graph-fit-panel.js'])
  w.eval(fs.readFileSync('app/static/js/' + file,'utf8'));
const calc = {
  settings: {xAxisLabel:'before',yAxisLabel:'',xAxisStep:1,yAxisStep:1,showGrid:false},
  setExpression(){}, removeExpression(){}, setMathBounds(bounds){this.bounds=bounds;},
  updateSettings(settings){Object.assign(this.settings,settings);},
};
let portable;
w.SgGraphFitPanel.install(panel,()=>({calculator:calc}), snapshot=>{portable=snapshot;});
const byName = {'title':'Gaya < eksperimen', 'axis-x':'Pertambahan / cm', 'axis-y':'Gaya / N'};
for (const [key,value] of Object.entries(byName)) q(key).value = value;
['10','2','20','4','30','8'].forEach((value,i)=>{q('rows').querySelectorAll('input')[i].value=value;});
q('run').click();
assert.equal(title.textContent, byName.title);
assert(!title.hidden);
assert.equal(calc.settings.xAxisLabel,byName['axis-x']);
assert.equal(calc.settings.yAxisLabel,byName['axis-y']);
assert(calc.settings.xAxisStep>0 && calc.settings.yAxisStep>0);
const svg = q('local').querySelector('svg');
assert(svg.querySelector('.sg-fit-grid-major'));
assert(svg.querySelector('.sg-fit-grid-minor'));
assert(svg.querySelector('.sg-fit-crosses'));
assert.equal(svg.querySelector('.sg-fit-chart-title').textContent,byName.title);
assert.deepEqual([...svg.querySelectorAll('.sg-fit-axis-caption')].map(x=>x.textContent),
  [byName['axis-x'],byName['axis-y']]);
assert(!svg.querySelector('script'));
q('title').value='Edited title';
q('title').dispatchEvent(new w.Event('input'));
assert.equal(title.textContent,'Edited title');
assert.equal(svg.querySelector('.sg-fit-chart-title').textContent,'Edited title');
w.SgGraphFitPanel.titleSnapshot(calc, {width:800,height:500});
assert.deepEqual(captured,['Edited title']);
q('insert-local').click();
assert.equal(typeof portable,'function');
portable().then(()=>{
  const serialized = decodeURIComponent(screenshotSrc.split(',')[1]);
  for (const term of ['Edited title','Pertambahan / cm','Gaya / N','sg-fit-grid-major','sg-fit-grid-minor'])
    assert(serialized.includes(term),term);
  q('rows').querySelector('input').dispatchEvent(new w.Event('input',{bubbles:true}));
  assert(title.hidden);
  assert.equal(calc.settings.xAxisLabel,'before');
  assert.equal(calc.settings.showGrid,false);
  w.close();
  console.log('PASS exact paper DOM: labels, two grids, safe insert serialization and settings restore');
}).catch(err=>{console.error(err);process.exitCode=1;w.close();});
