/* Least-squares analysis for bounded, paired measurements. No network or storage. */
(function (root, create) {
  const engine = create();
  if (typeof module === 'object' && module.exports) module.exports = engine;
  else root.SgGraphFit = engine;
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';
  const LIMIT = 250;
  const models = Object.freeze({linear: 1, quadratic: 2});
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
    if (!Object.hasOwn(models, model)) return {error: 'model'};
    const degree = models[model];
    if (!Array.isArray(points) || points.length > LIMIT || points.some(p =>
        !Array.isArray(p) || p.length !== 2 || p.some(n => !isMeasurement(n)))) return {error: 'number'};
    const x = points.map(p => p[0]);
    const y = points.map(p => p[1]);
    if (new Set(x).size <= degree) return {error: 'distinct', minimum: degree + 1};
    const xmin = Math.min(...x), xmax = Math.max(...x);
    const center = xmin + (xmax - xmin) / 2;
    const scale = Math.max(Math.abs(xmin - center), Math.abs(xmax - center));
    if (!Number.isFinite(scale) || !scale) return {error: 'singular'};
    const y0 = y[0];
    const targetScale = Math.max(...y.map(n => Math.abs(n - y0))) || 1;
    const z = x.map(n => (n - center) / scale);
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
    const evaluate = n => polynomial(coefficients, (n - center) / scale);
    // Standard form is convenient for classwork; retain shifted/scaled form
    // when an expanded equation would introduce destructive cancellation.
    const u = coefficients[2] || 0, v = coefficients[1], k = coefficients[0];
    const ratio = center / scale;
    const standard = [k - v * ratio + u * ratio ** 2, (v - 2 * u * ratio) / scale];
    if (degree === 2) standard.push((u / scale) / scale);
    const showStandard = Math.abs(ratio) < 1e3 && standard.every(Number.isFinite) &&
      [xmin, center, xmax].every(n => Math.abs(polynomial(standard, n) - evaluate(n)) <=
       1e-9 * Math.max(Math.abs(evaluate(n)), targetScale));
    const bounds = [xmin, xmax].map(evaluate);
    if (u) {
      const turning = -v / (2 * u);
      if (turning > -1 && turning < 1) bounds.push(polynomial(coefficients, turning));
    }
    return {degree, coefficients, standard: showStandard ? standard : null, center, scale, xmin, xmax, r2,
      interpolating: points.length === degree + 1, bounds, evaluate};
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
      const variable = i ? symbol + (i === 2 ? caret : '') : '';
      const factor = coefficient && variable && symbol !== 'x' ? (latex ? '\\cdot ' : ' × ') : '';
      const sign = pieces.length ? (values[i] < 0 ? ' - ' : ' + ') : values[i] < 0 ? '-' : '';
      pieces.push(sign + coefficient + factor + variable);
    }
    return pieces.join('') || '0';
  }
  function expression(f) {
    const shifted = '\\left(\\frac{x' + (f.center < 0 ? '+' : '-') + latexNumber(Math.abs(f.center)) +
      '}{' + latexNumber(f.scale) + '}\\right)';
    const poly = polynomialText(f.coefficients, shifted, latexNumber, '^{2}', true);
    return 'y=' + poly + '\\left\\{' + latexNumber(f.xmin) + '\\le x\\le ' + latexNumber(f.xmax) + '\\right\\}';
  }
  function equation(f, language) {
    const lang = language?.startsWith('en') ? 'en' : 'id';
    const number = (n, precision = 6) => {
      const [v, exponent] = Number(n.toPrecision(precision)).toString().split('e');
      return (lang === 'en' ? v : v.replace('.', ',')) + (exponent ? 'e' + exponent : '');
    };
    const label = f.standard ? 'x' : 'z';
    const main = 'y ≈ ' + polynomialText(f.standard || f.coefficients, label, number, '²', false);
    return f.standard ? main : main + '; z = (x ' + (f.center < 0 ? '+ ' : '- ') +
      number(Math.abs(f.center), 14) + ') / ' + number(f.scale, 14);
  }
  return Object.freeze({LIMIT, parseNumber, parseRows, parsePaste, fit, expression, equation, latexNumber});
});
