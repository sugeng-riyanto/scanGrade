/* Explicit, calculator-scoped UI: calculations and input remain in this page. */
(function (root) {
  'use strict';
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
    const axisLabel = n => Math.abs(n) >= 1e5 || (n && Math.abs(n) < 1e-3) ? n.toExponential(1) : format(n);
    let appliedTo, hasPlot = false;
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
      appliedTo = null;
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
      const x = n => 43 + (n - bounds.left) / (bounds.right - bounds.left) * 355;
      const y = n => 193 - (n - bounds.bottom) / (bounds.top - bounds.bottom) * 165;
      const form = n => n.toFixed(2);
      svg.replaceChildren();
      svg.setAttribute('aria-label', tr('Grafik data x dan y. Titik ukur bertanda silang.', 'Plot of x and y data. Measured points have cross markers.'));
      node('rect', {x: 43, y: 28, width: 355, height: 165, class: 'sg-fit-axis'});
      if (bounds.left < 0 && bounds.right > 0) node('path', {class:'sg-fit-axis', d:'M' + x(0) + ' 28V193'});
      if (bounds.bottom < 0 && bounds.top > 0) node('path', {class:'sg-fit-axis', d:'M43 ' + y(0) + 'H398'});
      node('text', {x: 45, y: 20}, 'y');
      node('text', {x: 400, y: 211}, 'x');
      [[43, 210, bounds.left, 'start'], [398, 210, bounds.right, 'end'],
        [40, 34, bounds.top, 'end'], [40, 192, bounds.bottom, 'end']]
        .forEach(([px, py, val, align]) => node('text', {x:px, y:py, 'text-anchor':align}, axisLabel(val)));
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
      local.hidden = false;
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
      if (!drawDesmos(parsed.points, success, bounds)) drawLocal(parsed.points, success, bounds);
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
  root.SgGraphFitPanel = Object.freeze({install: run});
})(window);
