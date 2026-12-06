'use strict';
/* Loads the actual pure engine and, with rendered partial HTML on stdin, exercises
 * the actual panel controller against a faithful Desmos v1.10 adapter stub. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const math = require('../../app/static/js/exam-graph-fit.js');
const approx = (value, expected, tol = 1e-8) => assert(Math.abs(value - expected) <= tol, value + ' vs ' + expected);
function mathTests() {
  assert.deepEqual(math.parseRows([['-0,5', '1.2'], ['', ''], ['3e2', '−4']]), {points: [[-.5,1.2],[300,-4]]});
  assert.deepEqual(math.parseRows([['0,5', '']]), {error:'number',row:1});
  assert.deepEqual(math.parsePaste('x\ty\r\n0,5\t1,5\r\n1.2\t3'), {rows:[['0,5','1,5'],['1.2','3']]});
  assert.deepEqual(math.parsePaste('x;y\n1,2;3,4'), {rows:[['1,2','3,4']]});
  assert.deepEqual(math.parsePaste('x,y\n1.2,3.4'), {rows:[['1.2','3.4']]});
  assert.deepEqual(math.parsePaste('1,2,3,4'), {error:'columns',row:1});
  assert.deepEqual(math.parsePaste('1;2\n3\t4'), {error:'columns',row:1});
  for (const bad of ['NaN','Infinity','0xff','12px','1 000','1,200.2','3e-999','1e101','']) assert.equal(math.parseNumber(bad), null);
  const line = math.fit([[-2,-3],[1,3],[3,7],[3,7]], 'linear');
  approx(line.standard[1],2); approx(line.standard[0],1); approx(line.r2,1);
  assert(!line.interpolating);
  assert.match(math.equation(line,'en'), /^y ≈ 2x \+ 1$/);
  assert(math.expression(line).includes('\\left\\{-2\\le x\\le 3\\right\\}'));
  const curve = math.fit([[-2,11],[-1,4],[0,1],[1,2],[2,7]],'quadratic');
  approx(curve.standard[0],1); approx(curve.standard[1],-1); approx(curve.standard[2],2);
  approx(curve.evaluate(1.25),2.875); approx(curve.r2,1);
  const noisy = math.fit([[1,1],[2,2],[2,4],[3,3]],'linear');
  approx(noisy.standard[1],1); approx(noisy.standard[0],.5);
  assert(noisy.r2 > 0 && noisy.r2 < 1);
  assert.equal(math.fit([[1,2],[1,4]],'linear').error,'distinct');
  assert.equal(math.fit([[1,2],[1,4],[2,2]],'quadratic').error,'distinct');
  assert.equal(math.fit([[0,0],[1e-100,1],[10,2]],'quadratic').error,'singular');
  assert.equal(math.fit([[0,0],[1,0],[2,0]],'linear').r2,null);
  assert.equal(math.fit([[0,0],[1,1]],'linear').interpolating,true);
  assert.equal(math.fit([[0,0],[1,1],[2,4]],'quadratic').interpolating,true);
  assert.equal(math.fit([[0,0],[1,0]],'unsupported_model').error,'model');
  const shifted = math.fit([[1e9,1],[1e9+1,2],[1e9+2,5],[1e9+3,10]],'quadratic');
  assert.equal(shifted.standard,null); approx(shifted.evaluate(1e9+2),5);
  const cubic = math.fit([-3,-2,-1,0,1,2,3].map(x=>[x,x**3-2*x*x+x+4]),'cubic');
  approx(cubic.evaluate(-1.25),-2.328125);
  approx(cubic.r2,1);
  assert.match(math.equation(cubic,'en'),/x³/);
  assert.deepEqual(math.fit([[1,1],[2,3],[3,9],[1,2]],'cubic'),{error:'distinct',minimum:4});
  const log = math.fit([1,2,3,4,5].map(x=>[x,2+3*Math.log(x)]),'logarithmic');
  approx(log.evaluate(2.5),2+3*Math.log(2.5));
  assert.match(math.expression(log),/ln/);
  const inverse = math.fit([-5,-3,-2,-1].map(x=>[x,2+3/x]),'inverse');
  approx(inverse.evaluate(-1.5),0);
  assert.equal(math.fit([[-2,1],[-1,2],[1,3]],'inverse').error,'inverseDomain');
  assert.equal(math.fit([[0,2],[2,4]],'logarithmic').error,'positiveX');
  assert.equal(math.fit([[0,2],[2,4]],'power').error,'positiveX');
  assert.equal(math.fit([[1,0],[2,4]],'power').error,'positiveY');
  assert.equal(math.fit([[1,-1],[2,4]],'exponential').error,'positiveY');
  const exp = math.fit([-2,-1,0,1,2].map(x=>[x,3*2**x]),'exponential');
  approx(exp.evaluate(1.25),3*2**1.25,1e-6);
  assert.match(math.expression(exp),/e\^/);
  assert.match(math.expression(exp),/\\le x\\le/);
  const power = math.fit([1,2,3,4,5].map(x=>[x,1.5*x**(2/3)]),'power');
  approx(power.evaluate(3.5),1.5*3.5**(2/3),1e-6);
  assert.match(math.expression(power),/frac\{x\}/);
  // With noisy positive measurements original-y loss must beat log-y linear regression.
  const noisyExponential = [[0,1],[1,3],[2,5],[3,10],[4,20],[5,30]];
  const originalFit = math.fit(noisyExponential,'exponential');
  const transformedFit = math.fit(noisyExponential.map(([x,y])=>[x,Math.log(y)]),'linear');
  const loss = prediction => noisyExponential.reduce((sum,[x,y])=>sum+(y-prediction(x))**2,0);
  assert(loss(originalFit.evaluate)<loss(x=>Math.exp(transformedFit.evaluate(x))));
  assert.equal(math.fit([[1,2],[2,2],[3,2]],'exponential').r2,null);
  console.log('PASS data engine: paired values, locale, bounded fit, repeat x, R² and degenerate data');
}
if (process.argv[2] === 'engine') {
  mathTests();
} else {
  const {JSDOM} = require('jsdom');
  const {window:w} = new JSDOM(fs.readFileSync(0,'utf8'), {runScripts:'outside-only'});
  const doc = w.document, panel = doc.querySelector('[data-sg-fit-panel]');
  panel.open = true;
  const q = key => panel.querySelector('[data-fit-' + key + ']');
  const commands = new Map([['existing-teacher-graph', {latex:'y=x'}]]);
  let desmos = true;
  const calc = {
    setExpression(expression){ commands.set(expression.id,expression); },
    removeExpression({id}){ commands.delete(id); },
    setMathBounds(bounds){ this.bounds = bounds; },
  };
  w.Desmos = {Styles:{CROSS:'CROSS',SOLID:'SOLID'},DragModes:{NONE:'NONE'}};
  w.eval(fs.readFileSync('app/static/js/exam-graph-fit.js','utf8'));
  w.eval(fs.readFileSync('app/static/js/exam-graph-fit-panel.js','utf8'));
  let capture = null;
  w.SgGraphFitPanel.install(panel, () => desmos ? {calculator:calc} : null, callback => { capture = callback; });
  w.SgGraphFitPanel.install(panel, () => { throw Error('Double mount'); });
  const flags = process.argv[2];
  if (flags === 'student') assert(!q('paste') && !q('import'));
  if (q('paste')) {
    q('paste').value = 'x;y\n0,0;1\n1,0;2\n1,0;3\n2,0;5\n3,0;10';
    q('import').click();
    assert.equal(q('rows').rows.length,5);
  } else {
    const cells = panel.querySelectorAll('tbody input');
    ['0','1','1','2','2','5'].forEach((token,i)=>{cells[i].value=token;});
  }
  let select = q('model');
  assert.equal(select.value,'raw');
  q('run').click();
  let actual = commands.get('sg-fit-measurements');
  assert(!commands.has('sg-fit-model'));
  assert.equal(actual.columns[1].pointStyle, 'CROSS');
  assert.equal(actual.columns[1].dragMode, 'NONE');
  assert.equal(actual.columns[1].lines, false);
  assert.equal(actual.columns[0].values.length, flags === 'student' ? 3 : 5);
  assert(commands.has('existing-teacher-graph'));
  assert(calc.bounds.right > 2);
  for (const name of math.models) {
    const allowed = (flags === 'both' && ['linear','quadratic'].includes(name)) || flags === name;
    assert.equal(select.querySelector('[value='+name+']').disabled,!allowed);
    select.value = name; // Deliberately attempt to opt into a disabled model by script.
    q('run').click();
    if (allowed) {
      if (['logarithmic','power','inverse'].includes(name)) {
        assert(!commands.has('sg-fit-model'),'zero x retains raw points but does not fit this model');
        assert.match(q('status').textContent,/Titik ukur tetap diplot/);
        const zeroX=q('rows').querySelector('input');
        zeroX.value='0.5';
        q('run').click();
        zeroX.value='0';
      }
      assert.equal(commands.get('sg-fit-model').lineStyle,'SOLID');
      assert.match(commands.get('sg-fit-model').latex,/\\le x\\le/);
      assert.match(q('result').textContent,/R² =/);
    } else {
      assert.equal(select.value,'raw');
      assert(!commands.has('sg-fit-model'));
      assert.match(q('status').textContent,/tidak diizinkan/);
    }
  }
  let first = q('rows').querySelector('input');
  first.value='1e1000';
  first.dispatchEvent(new w.Event('input',{bubbles:true}));
  assert(!commands.has('sg-fit-model'));
  q('run').click();
  assert.equal(first.getAttribute('aria-invalid'),'true');
  assert.equal(doc.activeElement,first);
  first.value='0';
  desmos = false;
  select.value = (flags === 'both' || flags === 'quadratic') ? 'quadratic' : 'raw';
  q('run').click();
  assert.equal(q('local').hidden,false);
  assert(q('local').querySelector('.sg-fit-crosses'));
  assert.equal(Boolean(q('local').querySelector('.sg-fit-curve')),select.value === 'quadratic');
  q('insert-local').click();
  assert.equal(typeof capture,'function');
  q('rows').querySelector('input').dispatchEvent(new w.Event('input',{bubbles:true}));
  capture = null;
  q('insert-local').click();
  assert.equal(capture,null);
  w.close();
  console.log('PASS actual fit panel: paired rows, CROSS/curve styles, policy, validation and keyless plot (' + flags + ')');
}
