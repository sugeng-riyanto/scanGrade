/* Readable scientific graph paper: 1/2/5 major intervals and five subdivisions. */
(function (root) {
  'use strict';
  function axis(min, max, intervals = 5) {
    const target = (max - min) / intervals;
    if (!(target > 0) || !Number.isFinite(target)) return {step: null, major: [], minor: []};
    const decade = 10 ** Math.floor(Math.log10(target));
    const fraction = target / decade;
    const factor = [1, 2, 5, 10].find(n => n + 1e-12 >= fraction) ?? 10;
    const step = Number((factor * decade).toPrecision(15)), minorStep = step / 5;
    const major = [], minor = [], seen = new Set();
    // An integer-based lattice avoids accumulation from repeated decimal adds.
    const origin = Math.floor(min / step) * step, epsilon = minorStep * 1e-7;
    for (let i = 0; i < 46; i++) {
      const value = Number((origin + i * minorStep).toPrecision(17)) || 0;
      if (value > max + epsilon) break;
      if (value < min - epsilon || seen.has(value)) continue;
      seen.add(value);
      (i % 5 === 0 ? major : minor).push(value);
    }
    return {step, major, minor};
  }
  function tickLabels(values, language) {
    for (const digits of [4, 6, 9, 13, 17]) {
      const formatter = new Intl.NumberFormat(language, {
        useGrouping: false, maximumSignificantDigits: digits,
      });
      const strings = values.map(value => {
        if (Math.abs(value) >= 1e5 || (value && Math.abs(value) < 1e-3)) {
          const [mantissa, power] = value.toExponential(digits - 1).split('e');
          return formatter.format(Number(mantissa)) + 'e' + Number(power);
        }
        return formatter.format(value);
      });
      if (new Set(strings).size === values.length || digits === 17) return strings;
    }
    return [];
  }
  const api = Object.freeze({axis, tickLabels});
  root.SGGraphGrid = api;
  if (typeof module === 'object' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
