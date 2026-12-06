/* Least-squares analysis for bounded, paired measurements. No network or storage. */
(function (root, create) {
  const engine = create();
  if (typeof module === 'object' && module.exports) module.exports = engine;
  else root.SgGraphFit = engine;
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';
  const LIMIT = 250;
  const models = Object.freeze(['linear', 'quadratic', 'cubic', 'exponential', 'logarithmic', 'power', 'inverse']);
  const degrees = {linear: 1, quadratic: 2, cubic: 3};
  const MIN = 1e-100, MAX = 1e100;
  const term = /^[-+−]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:e[+-]?\d+)?$/i;
  const isMeasurement = n => Number.isFinite(n) && (n === 0 || (Math.abs(n) >= MIN && Math.abs(n) <= MAX));
  function parseNumber(value) {
    if (typeof value === 'number') return isMeasurement(value) ? value : null;
    const token = String(value ?? '').trim();
    if (!term.test(token)) return null;
    const n = Number(token.replace(',', '.').replace('−', '-'));
    if (n === 0 && /[1-9]/.test(token.split(/[eE]/)[0])) return null; // Underflow is not a measured zero.
    return isMeasurement(n) ? n : null;
  }
  function parseRows(lines) {
    if (!Array.isArray(lines) || lines.length > LIMIT) return {error: 'limit'};
    const points = [];
    for (const [i, cells] of lines.entries()) {
      if (!Array.isArray(cells) || cells.length !== 2) return {error: 'columns', row: i + 1};
      if (cells.every(value => String(value ?? '').trim() === '')) continue;
      const point = cells.map(parseNumber);
      if (point.includes(null)) return {error: 'number', row: i + 1};
      points.push(point);
    }
    return {points};
  }
  function parsePaste(text) {
    if (String(text).length > 32000) return {error: 'limit'};
    const lines = String(text).split(/\r\n|\n|\r/).filter(line => line.trim());
    if (!lines.length) return {error: 'empty'};
    const delimiter = lines.some(line => line.includes('\t')) ? '\t' :
      lines.some(line => line.includes(';')) ? ';' : ',';
    const rows = lines.map(line => line.trim().split(delimiter).map(cell => cell.trim()));
    if (rows[0]?.length === 2 && rows[0][0].toLowerCase() === 'x' &&
        rows[0][1].toLowerCase() === 'y') rows.shift();
    if (!rows.length) return {error: 'empty'};
    // A comma-delimited pair is only for dot decimals. To use decimal commas,
    // use a spreadsheet tab or a semicolon between x and y.
    return (rows.length > LIMIT ? {error:'limit'} : rows.some(cells => cells.length !== 2)
      ? {error:'columns', row: rows.findIndex(cells => cells.length !== 2) + 1} : {rows});
  }
  const dot = (a, b) => a.reduce((sum, value, i) => sum + value * b[i], 0);
  function fit(points, model) {
    if (!models.includes(model)) return {error: 'model'};
    const degree = degrees[model] || 1;
    if (!Array.isArray(points) || points.length > LIMIT || points.some(p =>
        !Array.isArray(p) || p.length !== 2 || p.some(n => !isMeasurement(n)))) return {error: 'number'};
    const x = points.map(p => p[0]);
    const y = points.map(p => p[1]);
    if (new Set(x).size <= degree) return {error: 'distinct', minimum: degree + 1};
    const xmin = Math.min(...x), xmax = Math.max(...x);
    if ((model === 'power' || model === 'logarithmic') && xmin <= 0) return {error: 'positiveX'};
    if (model === 'inverse' && xmin <= 0 && xmax >= 0) return {error: 'inverseDomain'};
    if (model === 'exponential' || model === 'power') {
      if (y.some(n => n <= 0)) return {error: 'positiveY'};
      return nonlinear(x, y, xmin, xmax, model);
    }
    const basisX = model === 'logarithmic' ? Math.log : model === 'inverse' ? n => 1 / n : n => n;
    const tx = x.map(basisX);
    const low = Math.min(...tx), high = Math.max(...tx);
    const center = low + (high - low) / 2;
    const scale = Math.max(Math.abs(low - center), Math.abs(high - center));
    if (!Number.isFinite(scale) || !scale) return {error: 'singular'};
    const y0 = y[0];
    const targetScale = Math.max(...y.map(n => Math.abs(n - y0))) || 1;
    const z = tx.map(n => (n - center) / scale);
    const response = y.map(n => (n - y0) / targetScale);
    const basis = [], r = [], c = [];
    // Modified Gram-Schmidt on centered/scaled [1,z,z²] avoids forming XᵀX.
    for (let j = 0; j <= degree; j++) {
      let v = z.map(n => n ** j);
      r.push(Array(degree + 1).fill(0));
      for (let i = 0; i < j; i++) {
        const projection = dot(basis[i], v);
        r[i][j] = projection;
        v = v.map((n, k) => n - projection * basis[i][k]);
      }
      const norm = Math.sqrt(dot(v, v));
      if (norm <= 1e-12 * Math.sqrt(x.length)) return {error: 'singular'};
      r[j][j] = norm;
      const q = v.map(n => n / norm);
      basis.push(q);
      c.push(dot(q, response));
    }
    for (let j = degree; j >= 0; j--) {
      for (let k = j + 1; k <= degree; k++) c[j] -= r[j][k] * c[k];
      c[j] /= r[j][j];
    }
    const polynomial = (coefficients, n) => coefficients.reduceRight((sum, coefficient) => sum * n + coefficient, 0);
    const residuals = z.map((n, i) => response[i] - polynomial(c, n));
    const avg = response.reduce((sum, n) => sum + n, 0) / response.length;
    const sst = response.reduce((sum, n) => sum + (n - avg) ** 2, 0);
    const r2 = sst ? Math.min(1, Math.max(0, 1 - dot(residuals, residuals) / sst)) : null;
    const coefficients = c.map((value, i) => (Math.abs(value) <= 1e-14 ? 0 : value) * targetScale + (i === 0 ? y0 : 0));
    if (!coefficients.every(Number.isFinite)) return {error: 'singular'};
    const evaluate = n => polynomial(coefficients, (basisX(n) - center) / scale);
    // Standard form is convenient for classwork; retain shifted/scaled form
    // when an expanded equation would introduce destructive cancellation.
    const u = coefficients[2] || 0, v = coefficients[1], k = coefficients[0], w = coefficients[3] || 0;
    const ratio = center / scale;
    const standard = [k - v * ratio + u * ratio ** 2 - w * ratio ** 3,
      (v - 2 * u * ratio + 3 * w * ratio ** 2) / scale];
    if (degree >= 2) standard.push(((u - 3 * w * ratio) / scale) / scale);
    if (degree === 3) standard.push(((w / scale) / scale) / scale);
    const sampled = [xmin, xmin + (xmax-xmin)/4, xmin + (xmax-xmin)/2, xmax];
    const showStandard = Math.abs(ratio) < 1e3 && standard.every(Number.isFinite) &&
      sampled.every(n => Math.abs(polynomial(standard, basisX(n)) - evaluate(n)) <=
       1e-9 * Math.max(Math.abs(evaluate(n)), targetScale));
    const bounds = [evaluate(xmin), evaluate(xmax)];
    // Include any extrema of the fitted polynomial, not just the data points.
    const turns = [];
    if (w) {
      const a = 3*w, b = 2*u, discriminant = b*b - 4*a*v;
      if (discriminant >= 0) {
        const q = -.5 * (b + (b < 0 ? -1 : 1) * Math.sqrt(discriminant));
        if (q) turns.push(q/a,v/q);
        else turns.push(0);
      }
    } else if (u) turns.push(-v/(2*u));
    for (const turn of turns) if (turn > -1 && turn < 1) bounds.push(polynomial(coefficients, turn));
    return {model, degree, coefficients, standard: showStandard ? standard : null, center, scale, xmin, xmax, r2,
      interpolating: points.length === degree + 1, bounds, evaluate};
  }
  function nonlinear(x, y, xmin, xmax, model) {
    // Optimize the shape on original y (up to common scaling), not ln(y).
    // For any exponent beta, the least-squares amplitude is available exactly
    // by projecting y on that shape. Scan + refine the remaining dimension.
    const transform = model === 'power' ? Math.log : n => n;
    const left = transform(xmin), right = transform(xmax);
    const center = left + (right-left)/2;
    const scale = Math.max(right-center, center-left);
    if (!(scale > 0)) return {error: 'singular'};
    const z = x.map(n => (transform(n)-center)/scale);
    const yScale = Math.max(...y);
    const response = y.map(n => n/yScale);
    const average = response.reduce((sum,n) => sum+n,0)/response.length;
    const total = response.reduce((sum,n) => sum+(n-average)**2,0);
    const objective = beta => {
      const anchor = beta < 0 ? -1 : 1;
      const shape = z.map(n => Math.exp(beta*(n-anchor)));
      const amp = dot(shape,response)/dot(shape,shape);
      const residual = shape.map((n,i) => response[i]-amp*n);
      return {beta,anchor,amp,loss:dot(residual,residual)};
    };
    const search = 48, stride = .75;
    let best = objective(0);
    for (let b=-search; b<=search; b+=stride) {
      const fit = objective(b);
      if (fit.loss < best.loss) best=fit;
    }
    // A fit pushed against this numerical guard is not represented as a valid model.
    if (Math.abs(best.beta)>=search) return {error:'steep'};
    let lo=best.beta-stride, hi=best.beta+stride;
    const phi=(Math.sqrt(5)-1)/2;
    let a=objective(hi-phi*(hi-lo)), b=objective(lo+phi*(hi-lo));
    for (let i=0;i<60;i++) {
      if (a.loss<=b.loss) {
        hi=b.beta; b=a; a=objective(hi-phi*(hi-lo));
      } else {
        lo=a.beta; a=b; b=objective(lo+phi*(hi-lo));
      }
    }
    const refined = a.loss<=b.loss ? a : b;
    if (refined.loss < best.loss) best=refined;
    const amplitude=best.amp*yScale;
    if (!Number.isFinite(amplitude) || amplitude <= 0) return {error:'singular'};
    const {beta,anchor}=best;
    const anchorX=anchor===-1 ? xmin : xmax;
    const origin=transform(anchorX);
    const rate=beta/scale;
    if (!Number.isFinite(rate)) return {error:'singular'};
    const evaluate=n=>amplitude*Math.exp(beta*((transform(n)-center)/scale-anchor));
    const r2=total ? Math.min(1,Math.max(0,1-best.loss/total)) : null;
    const intercept=amplitude*Math.exp(-rate*origin);
    const base = model === 'power' ? intercept : Math.exp(rate);
    // Use natural exponent / anchored form when a standard coefficient would
    // underflow or overflow. Do not fabricate a finite coefficient for display.
    const standard = isMeasurement(intercept) && intercept > 0 &&
      (model==='power' || Number.isFinite(base)) ? [intercept, rate] : null;
    return {model, family:'nonlinear', amplitude, beta, anchor, center, scale, rate, origin, anchorX,
      standard, xmin, xmax, r2, interpolating:x.length===2, bounds:[evaluate(xmin),evaluate(xmax)], evaluate};
  }
  const round = n => Number(n.toPrecision(14));
  function latexNumber(n) {
    const [value, exponent] = n.toString().split('e');
    return exponent ? value + '\\cdot10^{' + Number(exponent) + '}' : value;
  }
  function polynomialText(values, symbol, number, caret, latex) {
    const pieces = [];
    for (let i = values.length - 1; i >= 0; i--) {
      if (!values[i]) continue;
      const abs = Math.abs(round(values[i]));
      const coefficient = i && abs === 1 ? '' : number(abs);
      const variable = i ? symbol + (i > 1 ? caret(i) : '') : '';
      const factor = coefficient && variable && symbol !== 'x' ? (latex ? '\\cdot ' : ' × ') : '';
      const sign = pieces.length ? (values[i] < 0 ? ' - ' : ' + ') : values[i] < 0 ? '-' : '';
      pieces.push(sign + coefficient + factor + variable);
    }
    return pieces.join('') || '0';
  }
  const texSymbol = model => model==='logarithmic' ? '\\ln\\left(x\\right)' :
    model==='inverse' ? '(1/x)' : 'x';
  const shift = (n, encode) => (n < 0 ? '+' : '-') + encode(Math.abs(n));
  function expression(f) {
    let poly;
    if (f.family==='nonlinear') {
      if (f.model==='power') poly = latexNumber(round(f.amplitude)) +
        '\\left(\\frac{x}{' + latexNumber(f.anchorX) + '}\\right)^{' + latexNumber(round(f.rate)) + '}';
      else poly = latexNumber(round(f.amplitude)) + 'e^{' + latexNumber(round(f.rate)) +
        '\\left(x' + shift(f.anchorX,latexNumber) + '\\right)}';
    } else {
      const variable = texSymbol(f.model);
      const shifted = '\\left(\\frac{' + variable + shift(f.center,latexNumber) +
        '}{' + latexNumber(f.scale) + '}\\right)';
      poly = polynomialText(f.coefficients, shifted, latexNumber, n => '^{' + n + '}', true);
    }
    return 'y=' + poly + '\\left\\{' + latexNumber(f.xmin) + '\\le x\\le ' + latexNumber(f.xmax) + '\\right\\}';
  }
  function equation(f, language) {
    const lang = language?.startsWith('en') ? 'en' : 'id';
    const number = n => {
      const [v, exponent] = Number(n.toPrecision(6)).toString().split('e');
      return (lang === 'en' ? v : v.replace('.', ',')) + (exponent ? 'e' + exponent : '');
    };
    if (f.family==='nonlinear') {
      const a=number(f.standard?.[0] ?? f.amplitude);
      const b=number(f.rate);
      if (f.model==='power') return 'y ≈ ' + a + ' × ' + (f.standard ? 'x' : '(x / ' + number(f.anchorX) + ')') + '^(' + b + ')';
      const x=f.standard ? 'x' : '(x ' + (f.anchorX<0?'+ ':'- ') + number(Math.abs(f.anchorX)) + ')';
      return 'y ≈ ' + a + ' × exp(' + b + ' × ' + x + ')';
    }
    const symbol = f.model==='logarithmic' ? 'ln(x)' : f.model==='inverse' ? '(1/x)' : 'x';
    const label = f.standard ? symbol : 'z';
    const main = 'y ≈ ' + polynomialText(f.standard || f.coefficients,label,number,n=>n===2?'²':'³',false);
    return f.standard ? main : main + '; z = (' + symbol + ' ' + (f.center<0?'+ ':'- ') +
      number(Math.abs(f.center)) + ') / ' + number(f.scale);
  }
  return Object.freeze({LIMIT, models, parseNumber, parseRows, parsePaste, fit, expression, equation, latexNumber});
});
