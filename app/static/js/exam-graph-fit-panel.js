/* Explicit, calculator-scoped UI: calculations and input remain in this page. */
(function (root) {
  'use strict';
  const titles = new WeakMap();
  function titleSnapshot(calculator, image) {
    const title = calculator && titles.get(calculator);
    if (!title) return image;
    const width = image.naturalWidth || image.width, height = image.naturalHeight || image.height;
    const canvas = root.document.createElement('canvas');
    const header = Math.max(30, Math.round(width * .046));
    canvas.width = width;
    canvas.height = height + header;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('Graph title capture is unavailable');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, header);
    ctx.font = '700 ' + Math.round(header * .53) + 'px sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = '#132540';
    ctx.fillText(title, width / 2, header / 2, width - 24);
    return canvas;
  }
  const run = (panel, getGraph, insertSnapshot) => {
    const math = root.SgGraphFit;
    if (!math || panel.dataset.fitReady === 'true') return;
    panel.dataset.fitReady = 'true';
    const doc = panel.ownerDocument;
    const field = name => panel.querySelector('[data-fit-' + name + ']');
    const rows = field('rows'), model = field('model'), result = field('result');
    const local = field('local'), svg = local.querySelector('svg'), status = field('status'), legend = field('legend');
    const choice = value => value === 'raw' ||
      (math.models.includes(value) && panel.getAttribute('data-allow-' + value) === 'true');
    const lang = () => (doc.documentElement.lang || 'id').toLowerCase();
    const tr = (id, en) => lang().startsWith('en') ? en : id;
    const format = number => new Intl.NumberFormat(lang().startsWith('en') ? 'en' : 'id', {
      maximumSignificantDigits: 4, useGrouping: false,
    }).format(number);
    const grid = root.SGGraphGrid;
    const nativeTitle = panel.closest('[data-sg-graph-shell]')?.querySelector('[data-fit-native-title]');
    const cleanCaption = (value, limit) => (value || '').replace(/[\u0000-\u001F\u007F]/g, ' ').trim().slice(0, limit);
    const captions = () => ({
      title: cleanCaption(field('title')?.value, 64),
      x: cleanCaption(field('axis-x')?.value, 36),
      y: cleanCaption(field('axis-y')?.value, 36),
    });
    let appliedTo, originalSettings, currentPlot, hasPlot = false;
    function paintNativeTitle(title) {
      if (!nativeTitle) return;
      nativeTitle.textContent = title;
      nativeTitle.hidden = !title;
    }
    function nativePresentation(calc, next, bounds) {
      if (!originalSettings && calc.settings) {
        originalSettings = {};
        for (const key of ['xAxisLabel', 'yAxisLabel', 'xAxisStep', 'yAxisStep', 'showGrid']) {
          if (calc.settings[key] !== undefined) originalSettings[key] = calc.settings[key];
        }
      }
      const xStep = grid?.axis(bounds.left, bounds.right).step;
      const yStep = grid?.axis(bounds.bottom, bounds.top).step;
      calc.updateSettings?.({xAxisLabel: next.x, yAxisLabel: next.y, showGrid: true,
        ...(xStep && yStep ? {xAxisStep: xStep, yAxisStep: yStep} : {})});
      if (next.title) titles.set(calc, next.title); else titles.delete(calc);
      paintNativeTitle(next.title);
    }
    const POINT_ID = 'sg-fit-measurements', LINE_ID = 'sg-fit-model';
    const labels = {
      empty: () => tr('Masukkan setidaknya satu pasangan x dan y.', 'Enter at least one x and y pair.'),
      limit: () => tr('Maksimum ' + math.LIMIT + ' baris data.', 'Maximum of ' + math.LIMIT + ' data rows.'),
      number: (i) => tr('Periksa angka pada baris ' + i + '. Isi x dan y dengan angka antara 1e-100 dan 1e100 (nilai absolut), atau nol. Jangan pakai pemisah ribuan.',
        'Check row ' + i + '. Enter x and y from 1e-100 to 1e100 in absolute value, or zero. Do not use thousands separators.'),
      columns: (i) => tr('Baris ' + i + ' harus berisi tepat dua kolom (x dan y). Untuk desimal koma, pisahkan kedua kolom dengan tab atau titik koma.',
        'Row ' + i + ' must contain exactly two columns (x and y). With decimal commas, separate the columns by tab or semicolon.'),
      distinct: (minimum) => tr('Belum bisa fit. Perlu minimal ' + minimum + ' nilai x berbeda; semua pengukuran tetap diplot.',
        'Cannot fit yet. At least ' + minimum + ' distinct x values are required; all measured points are still plotted.'),
      singular: () => tr('Fit tidak stabil untuk rentang data ini. Titik ukur tetap diplot.', 'The fit is numerically unstable for these data. Measured points remain plotted.'),
      positiveX: () => tr('Model ini membutuhkan semua x lebih besar dari nol. Titik ukur tetap diplot.',
        'This model needs every x to be greater than zero. Measured points remain plotted.'),
      positiveY: () => tr('Model ini membutuhkan semua y lebih besar dari nol. Titik ukur tetap diplot.',
        'This model needs every y to be greater than zero. Measured points remain plotted.'),
      inverseDomain: () => tr('Rentang x tidak boleh mencakup nol untuk model invers. Titik ukur tetap diplot.',
        'The x range must exclude zero for an inverse fit. Measured points remain plotted.'),
      steep: () => tr('Fit terlalu curam untuk dihitung dengan stabil. Titik ukur tetap diplot.',
        'The fit is too steep to estimate reliably. Measured points remain plotted.'),
      policy: () => tr('Model ini tidak diizinkan. Pilih titik ukur atau model yang tersedia.', 'This model is not allowed. Choose measured points or an available model.'),
      changed: () => tr('Data atau model berubah. Tampilkan grafik untuk memperbarui.', 'Data or model changed. Plot data again to update the chart.'),
    };
    function clearManaged(calc) {
      if (!calc) return;
      for (const id of [LINE_ID, POINT_ID]) {
        try { calc.removeExpression({id}); } catch (_) { /* The calculator could have been retired during reload. */ }
      }
    }
    function clear() {
      clearManaged(appliedTo);
      if (appliedTo) {
        titles.delete(appliedTo);
        try { if (originalSettings) appliedTo.updateSettings?.(originalSettings); } catch (_) { /* retired graph */ }
      }
      paintNativeTitle('');
      appliedTo = originalSettings = currentPlot = null;
      hasPlot = false;
      local.hidden = legend.hidden = result.hidden = true;
      result.textContent = '';
      svg.replaceChildren();
    }
    function edited() {
      if (hasPlot) {
        clear();
        status.textContent = labels.changed();
      }
    }
    function renumber() {
      Array.from(rows.rows).forEach((row, index) => {
        const n = index + 1;
        row.cells[0].textContent = n;
        ['x', 'y'].forEach((axis, i) => row.cells[i + 1].firstElementChild.setAttribute('aria-label', axis +
          tr(', baris ', ', row ') + n));
        row.cells[3].firstElementChild.setAttribute('aria-label', tr('Hapus baris ', 'Remove row ') + n);
      });
      field('add').disabled = rows.rows.length >= math.LIMIT;
    }
    function add(values = ['', '']) {
      const row = rows.insertRow();
      row.insertCell();
      ['x', 'y'].forEach((axis, index) => {
        const input = doc.createElement('input');
        input.type = 'text';
        input.inputMode = 'decimal';
        input.autocomplete = 'off';
        input.spellcheck = false;
        input.maxLength = 38;
        input.dir = 'ltr';
        input.value = values[index];
        row.insertCell().append(input);
      });
      const remove = doc.createElement('button');
      remove.type = 'button';
      remove.dataset.fitRemove = 'true';
      remove.textContent = '×';
      row.insertCell().append(remove);
      return row;
    }
    function read() {
      return Array.from(rows.rows, row => Array.from(row.querySelectorAll('input'), input => input.value));
    }
    function extent(values) {
      const min = Math.min(...values), max = Math.max(...values);
      const distance = max - min || Math.max(1e-100, Math.abs(max) / 2, max === 0 ? 1 : 0);
      return [min - distance * .09, max + distance * .09];
    }
    function padded(points, fit) {
      const [left, right] = extent(points.map(p => p[0]));
      const [bottom, top] = extent(points.map(p => p[1]).concat(fit?.bounds || []));
      return {left, right, bottom, top};
    }
    function drawDesmos(points, fit, bounds) {
      const calculator = getGraph?.()?.calculator;
      if (!calculator?.setExpression || !calculator.removeExpression) return false;
      try {
        clearManaged(calculator);
        const styles = root.Desmos?.Styles;
        if (fit) calculator.setExpression({id: LINE_ID, latex: math.expression(fit),
          color: '#b45309', lineStyle: styles?.SOLID || 'SOLID', lineWidth: 3});
        const dragMode = root.Desmos?.DragModes?.NONE || 'NONE';
        calculator.setExpression({id: POINT_ID, type: 'table', columns: [
          {latex: 'x_{sgm}', values: points.map(p => math.latexNumber(p[0])), points: false, lines: false},
          {latex: 'y_{sgm}', values: points.map(p => math.latexNumber(p[1])), color: '#2563eb',
            pointStyle: styles?.CROSS || 'CROSS', dragMode, points: true, lines: false},
        ]});
        calculator.setMathBounds?.(bounds);
        try { nativePresentation(calculator, captions(), bounds); } catch (_) { /* portable grid still renders */ }
        appliedTo = calculator;
        return true;
      } catch (_) {
        clearManaged(calculator);
        return false;
      }
    }
    function node(tag, attr, label) {
      const element = doc.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [name, value] of Object.entries(attr)) element.setAttribute(name, value);
      if (label !== undefined) element.textContent = label;
      svg.append(element);
      return element;
    }
    function drawLocal(points, fit, bounds) {
      const names = captions(), left = names.y ? 74 : 55, right = 403, top = names.title ? 30 : 16, bottom = 177;
      const x = n => left + (n - bounds.left) / (bounds.right - bounds.left) * (right - left);
      const y = n => bottom - (n - bounds.bottom) / (bounds.top - bounds.bottom) * (bottom - top);
      const gx = grid?.axis(bounds.left, bounds.right) || {major:[],minor:[]};
      const gy = grid?.axis(bounds.bottom, bounds.top) || {major:[],minor:[]};
      const form = n => n.toFixed(2);
      svg.replaceChildren();
      local.hidden = false;
      svg.setAttribute('aria-label', [names.title, names.x || 'x', names.y || 'y',
        tr('Titik ukur bertanda silang.','Measured points have cross markers.')].filter(Boolean).join(' · '));
      for (const level of ['minor','major']) {
        const d = gx[level].map(v => 'M' + form(x(v)) + ' ' + top + 'V' + bottom)
          .concat(gy[level].map(v => 'M' + left + ' ' + form(y(v)) + 'H' + right)).join('');
        if (d) node('path', {class:'sg-fit-grid-' + level, d});
      }
      node('rect', {x:left, y:top, width:right-left, height:bottom-top, class:'sg-fit-axis'});
      const tick = (px, py, text, align) => node('text', {x:px, y:py, 'text-anchor':align}, text);
      const locale = lang().startsWith('en') ? 'en' : 'id';
      grid?.tickLabels(gx.major, locale).forEach((text,i) => tick(x(gx.major[i]), bottom + 16, text, 'middle'));
      grid?.tickLabels(gy.major, locale).forEach((text,i) => tick(left - 6, y(gy.major[i]) + 4, text, 'end'));
      const caption = (text, attr, max) => {
        const item = node('text', {'text-anchor':'middle', ...attr}, text);
        if ((item.getComputedTextLength?.() || 0) > max) {
          item.setAttribute('textLength', max);
          item.setAttribute('lengthAdjust', 'spacingAndGlyphs');
        }
      };
      if (names.title) caption(names.title, {x:210,y:19,class:'sg-fit-chart-title'}, 380);
      caption(names.x || 'x', {x:(left+right)/2,y:212,class:'sg-fit-axis-caption'}, right-left);
      caption(names.y || 'y', {transform:'translate(15 ' + (top+bottom)/2 + ') rotate(-90)',
        class:'sg-fit-axis-caption'}, bottom-top+15);
      if (fit) {
        const coordinates = Array.from({length: 65}, (_, i) => {
          const xx = fit.xmin + (fit.xmax - fit.xmin) * i / 64;
          return form(x(xx)) + ' ' + form(y(fit.evaluate(xx)));
        });
        node('path', {class:'sg-fit-curve', d:'M' + coordinates.join('L')});
      }
      node('path', {class:'sg-fit-crosses', d:points.map(([xx, yy]) => {
        const X = x(xx), Y = y(yy);
        return 'M' + form(X-4) + ' ' + form(Y-4) + 'l8 8M' + form(X-4) + ' ' + form(Y+4) + 'l8 -8';
      }).join('')});
    }
    function snapshotLocal() {
      // The chart contains only generated geometry and axis numbers. Copy it
      // from the owned SVG, not from the editable table or the whole page.
      const clone = svg.cloneNode(true);
      clone.setAttribute('width', '840');
      clone.setAttribute('height', '440');
      const make = tag => doc.createElementNS('http://www.w3.org/2000/svg', tag);
      const paper = make('rect');
      for (const [key, value] of Object.entries({width:420, height:220, fill:'#fff'})) paper.setAttribute(key, value);
      const style = make('style');
      style.textContent = '.sg-fit-crosses{fill:none;stroke:#2563eb;stroke-width:2}' +
        '.sg-fit-grid-major{fill:none;stroke:#75869b;stroke-width:.85}' +
        '.sg-fit-grid-minor{fill:none;stroke:#8b9bb4;stroke-width:.45;opacity:.45}' +
        '.sg-fit-chart-title{font-size:13px;font-weight:700}.sg-fit-axis-caption{font-weight:650}' +
        '.sg-fit-curve{fill:none;stroke:#b45309;stroke-width:2.2}' +
        '.sg-fit-axis{fill:none;stroke:#8b9bb4;stroke-width:1}' +
        'text{fill:#132540;font:11px sans-serif}';
      clone.prepend(paper, style);
      const src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(clone));
      return new Promise((resolve, reject) => {
        const image = new Image();
        const timer = root.setTimeout(() => reject(new Error('Data chart capture timed out')), 4000);
        image.onload = () => { root.clearTimeout(timer); resolve(image); };
        image.onerror = () => { root.clearTimeout(timer); reject(new Error('Data chart failed to load')); };
        image.src = src;
      });
    }
    for (const name of ['title','axis-x','axis-y']) field(name)?.addEventListener('input', () => {
      if (!currentPlot) return;
      const {points, fit, bounds} = currentPlot;
      if (appliedTo) {
        try { nativePresentation(appliedTo, captions(), bounds); } catch (_) { /* portable plot remains usable */ }
      }
      drawLocal(points, fit, bounds);
    });
    field('insert-local')?.addEventListener('click', () => {
      if (!local.hidden && hasPlot && typeof insertSnapshot === 'function') insertSnapshot(snapshotLocal);
    });
    function reportFit(f) {
      result.hidden = false;
      const unexplained = f.r2 === null ? tr('R² tidak terdefinisi karena semua y sama.',
        'R² is undefined because all y values are identical.') : 'R² = ' + format(f.r2);
      const equation = math.equation(f, lang());
      result.textContent = equation + ' · ' + unexplained +
        (f.interpolating ? ' · ' + tr('Titik pas untuk interpolasi, bukan bukti kemampuan prediksi.',
          'Enough points for interpolation, not evidence of predictive ability.') : '');
    }
    for (let i = 0; i < 3; i++) add();
    renumber();
    field('add').addEventListener('click', () => {
      if (rows.rows.length >= math.LIMIT) return;
      add().querySelector('input').focus();
      renumber();
    });
    rows.addEventListener('click', event => {
      if (!event.target.closest('[data-fit-remove]')) return;
      const row = event.target.closest('tr');
      const next = (row.nextElementSibling || row.previousElementSibling)?.querySelector('input');
      row.remove();
      if (!rows.rows.length) add();
      renumber();
      (next || rows.querySelector('input')).focus();
      edited();
    });
    rows.addEventListener('input', event => {
      for (const input of event.target.closest('tr').querySelectorAll('input')) input.removeAttribute('aria-invalid');
      edited();
    });
    model.addEventListener('change', edited);
    field('import')?.addEventListener('click', () => {
      const source = field('paste');
      const parsed = math.parsePaste(source.value);
      const values = parsed.rows && math.parseRows(parsed.rows);
      const issue = parsed.error ? parsed : values?.error ? values : null;
      if (issue) {
        status.textContent = labels[issue.error](issue.row);
        source.focus();
        return;
      }
      const occupied = read().filter(cells => cells.some(value => value.trim()));
      if (occupied.length + parsed.rows.length > math.LIMIT) {
        status.textContent = labels.limit();
        return;
      }
      // Empty placeholders are replaced; existing measurements are never overwritten.
      Array.from(rows.rows).forEach(row => { if (Array.from(row.querySelectorAll('input')).every(input => !input.value.trim())) row.remove(); });
      for (const values of parsed.rows) add(values);
      renumber();
      edited();
      source.value = '';
      field('run').focus();
      status.textContent = tr('Baris tempelan ditambahkan. Tampilkan grafik untuk melihat hasil.',
        'Pasted rows appended. Plot data to see the result.');
    });
    field('run').addEventListener('click', () => {
      if (!choice(model.value)) {
        model.value = 'raw';
        clear();
        status.textContent = labels.policy();
        return;
      }
      clear();
      for (const input of rows.querySelectorAll('[aria-invalid]')) input.removeAttribute('aria-invalid');
      const parsed = math.parseRows(read());
      if (parsed.error) {
        status.textContent = labels[parsed.error](parsed.row);
        const inputs = Array.from(rows.rows[parsed.row - 1]?.querySelectorAll('input') || [])
          .filter(input => math.parseNumber(input.value) === null);
        for (const input of inputs) input.setAttribute('aria-invalid', 'true');
        inputs[0]?.focus();
        return;
      }
      if (!parsed.points.length) {
        status.textContent = labels.empty();
        return;
      }
      const fit = model.value === 'raw' ? null : math.fit(parsed.points, model.value);
      const success = fit && !fit.error ? fit : null;
      const bounds = padded(parsed.points, success);
      currentPlot = {points:parsed.points, fit:success, bounds};
      drawDesmos(parsed.points, success, bounds);
      drawLocal(parsed.points, success, bounds);
      legend.hidden = false;
      field('legend-curve').hidden = !success;
      hasPlot = true;
      if (success) reportFit(success);
      const count = parsed.points.length;
      status.textContent = fit?.error ? labels[fit.error](fit.minimum) :
        tr(count + ' titik ukur diplot. Koordinat yang sama dapat bertumpuk.', count + ' measured points plotted. Identical coordinates can overlap.');
    });
    const observer = new MutationObserver(() => renumber());
    observer.observe(doc.documentElement, {attributeFilter:['lang']});
  };
  root.SgGraphFitPanel = Object.freeze({install: run, titleSnapshot});
})(window);
