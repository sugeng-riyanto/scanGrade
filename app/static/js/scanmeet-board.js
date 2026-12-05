(() => {
  const result = document.querySelector('[data-sm-board-result]');
  const panel = document.querySelector('[data-sm-whiteboard]');
  if (!result && !panel) return;
  const root = panel || result;
  const find = (key) => root.querySelector('[data-board-' + key + ']');
  const canvas = find('surface');
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  let repaintBitmaps = () => {};
  const bitmapTools = window.SGScanMeetBoardBitmap;
  const pathKinds = new Set(['pen', 'highlight']);
  function draw(item) {
    if (item.tool === 'bitmap') return bitmapTools?.draw(ctx, item, repaintBitmaps);
    const {tool, color, width, points, label} = item;
    const [x, y] = points[0], [a, b] = points.at(-1);
    ctx.save();
    ctx.strokeStyle = ctx.fillStyle = color;
    ctx.lineWidth = width * (tool === 'highlight' ? 3 : 1);
    ctx.lineCap = ctx.lineJoin = 'round';
    ctx.globalAlpha = tool === 'highlight' ? .28 : 1;
    ctx.beginPath();
    if (tool === 'text') {
      ctx.font = (12 + width) + 'px system-ui';
      ctx.textBaseline = 'top';
      ctx.fillText(label, x, y);
    } else if (tool === 'box') {
      ctx.strokeRect(x, y, a - x, b - y);
    } else if (tool === 'ellipse') {
      ctx.ellipse((x + a) / 2, (y + b) / 2, Math.max(1, Math.abs(a - x) / 2),
        Math.max(1, Math.abs(b - y) / 2), 0, 0, 2 * Math.PI);
      ctx.stroke();
    } else {
      ctx.moveTo(x, y);
      for (const [px, py] of points.slice(1)) ctx.lineTo(px, py);
      if (tool === 'arrow') {
        const direction = Math.atan2(b - y, a - x);
        const tip = 10 + width * 2;
        for (const offset of [-Math.PI / 7, Math.PI / 7]) {
          ctx.moveTo(a, b);
          ctx.lineTo(a - tip * Math.cos(direction + offset), b - tip * Math.sin(direction + offset));
        }
      }
      if (pathKinds.has(tool) && a === x && b === y && points.length === 2) {
        ctx.arc(x, y, ctx.lineWidth / 2, 0, 2 * Math.PI);
        ctx.fill();
      } else ctx.stroke();
    }
    ctx.restore();
  }
  const redraw = (items, preview) => {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    items.forEach(draw);
    if (preview) draw(preview);
  };
  if (result) {
    const items = JSON.parse(result.dataset.strokes || '[]');
    repaintBitmaps = () => redraw(items);
    redraw(items);
    return;
  }

  const editor = panel.dataset.canEdit === 'yes';
  const local = (id, en) => (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  const say = (id, en) => { find('status').textContent = local(id, en); };
  const zoom = find('zoom');
  const stage = find('stage');
  if (zoom && stage) {
    zoom.addEventListener('click', () => {
      const enlarged = zoom.getAttribute('aria-pressed') !== 'true';
      zoom.setAttribute('aria-pressed', String(enlarged));
      stage.classList.toggle('is-enlarged', enlarged);
      find('zoom-hint').hidden = !enlarged;
      if (!enlarged) stage.scrollLeft = 0;
    });
  }
  const headers = {Accept: 'application/json'};
  const opts = {credentials: 'same-origin', cache: 'no-store', redirect: 'error'};
  const request = async (url, body, signal) => {
    const r = await fetch(url, body === undefined ? {...opts, headers, signal} : {
      ...opts, method: 'POST', body: JSON.stringify(body),
      headers: {...headers, 'Content-Type': 'application/json', 'X-CSRF-Token':find('csrf').value},
    });
    return {status:r.status, data:await r.json().catch(() => ({}))};
  };

  let revision = -1;
  let tool = 'pen';
  let strokes = [];
  let draft = null;
  repaintBitmaps = () => { if (!draft) redraw(strokes); };
  let pointer = null;
  let back = [];
  let forward = [];
  let reading = false;
  let writing = false;
  let closed = false;
  let pollTimer, readController;
  let readFailures = 0;
  let frame = 0;
  let backdrop;
  const canRead = () => panel.open && !document.hidden && !closed && navigator.onLine !== false;
  const readDelay = () => {
    const base = navigator.connection?.saveData ? 6000 : 2500;
    return Math.min(30000, base * 2 ** Math.min(readFailures, 4));
  };
  function stopFrame() {
    if (frame) window.cancelAnimationFrame(frame);
    frame = 0;
  }
  function releaseBackdrop() {
    stopFrame();
    if (backdrop) backdrop.width = backdrop.height = 0;
    backdrop = undefined;
  }
  function beginPreview() {
    backdrop ||= document.createElement('canvas');
    if (backdrop.width !== canvas.width || backdrop.height !== canvas.height) {
      backdrop.width = canvas.width;
      backdrop.height = canvas.height;
    }
    const base = backdrop.getContext('2d');
    if (base) {
      base.clearRect(0, 0, backdrop.width, backdrop.height);
      base.drawImage(canvas, 0, 0);
    } else {
      releaseBackdrop();
    }
  }
  function queuePreview() {
    if (frame) return;
    frame = window.requestAnimationFrame(() => {
      frame = 0;
      if (!draft) return;
      if (!backdrop) return redraw(strokes, draft);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(backdrop, 0, 0);
      draw(draft);
    });
  }
  function schedulePoll(delay = readDelay()) {
    window.clearTimeout(pollTimer);
    pollTimer = undefined;
    if (!canRead()) return;
    pollTimer = window.setTimeout(async () => {
      pollTimer = undefined;
      await refresh();
      // Opening/focusing while a read was pending may have scheduled a fresh check.
      if (pollTimer === undefined) schedulePoll();
    }, delay);
  }
  function syncPolling() {
    if (!canRead()) {
      readController?.abort();
      if (draft) {
        draft = null;
        pointer = null;
        redraw(strokes);
      }
      releaseBackdrop();
      schedulePoll();
      return;
    }
    schedulePoll(0);
  }
  const btn = document.querySelector('[data-sm-open-board]');
  const bound = (arr, value) => [...arr.slice(-39), value];
  function controls() {
    if (!editor) return;
    find('undo').disabled = closed || writing || back.length === 0;
    find('redo').disabled = closed || writing || forward.length === 0;
    const paste = find('paste');
    if (paste) paste.disabled = closed || writing || revision < 0;
    find('publish').disabled = closed || writing || revision < 1 || strokes.length === 0;
  }
  function locked() {
    closed = true;
    strokes = [];
    back = [];
    forward = [];
    draft = null;
    pointer = null;
    syncPolling();
    const field = find('result');
    if (field) {
      field.value = '';
      find('result-label').hidden = find('result-open').hidden = find('copy').hidden = true;
    }
    redraw(strokes);
    controls();
    say('Papan ditutup atau akses sudah berubah.', 'The board closed or your access changed.');
  }
  async function refresh(force = false) {
    if (!canRead() || reading || writing || draft) return;
    const prior = revision;
    reading = true;
    const controller = new AbortController();
    readController = controller;
    const deadline = window.setTimeout(() => controller.abort(), 12000);
    try {
      const {status, data} = await request(panel.dataset.live + '?revision=' + (force ? -1 : revision),
        undefined, controller.signal);
      if (!canRead() || controller.signal.aborted) return;
      if ([403, 404, 409].includes(status)) return locked();
      if (status !== 200) throw Error('read failed');
      readFailures = 0;
      if (data.unchanged || writing || prior !== revision || draft || !Array.isArray(data.strokes)) return;
      if (revision !== data.revision) {
        back = [];
        forward = [];
      }
      revision = data.revision;
      strokes = data.strokes;
      redraw(strokes);
      controls();
    } catch {
      if (canRead()) {
        readFailures += 1;
        if (revision < 0) say('Papan belum dapat dimuat.', 'The board could not load.');
      }
    } finally {
      window.clearTimeout(deadline);
      readController = undefined;
      reading = false;
    }
  }

  async function save(items, mode) {
    if (!editor || closed || writing || revision < 0) return;
    if (items.length > 180) return say('Papan penuh. Hapus objek yang tidak diperlukan.', 'Board full. Erase unneeded objects.');
    writing = true;
    controls();
    let fresh = false;
    try {
      const {status, data} = await request(panel.dataset.live, {revision, strokes:items});
      if (status === 409) {
        fresh = true;
        back = [];
        forward = [];
        say('Papan diubah oleh penyunting lain. Versi terbaru dimuat; silakan ulangi tindakan Anda.', 'Another editor changed the board. The latest version will load; please retry your action.');
        return;
      }
      if ([403, 404].includes(status)) return locked();
      if (status === 413) return say('Papan penuh. Hapus gambar atau objek yang tidak diperlukan.',
        'Board full. Remove unneeded images or objects.');
      if (status === 400 && mode === 'bitmap') return say('Gambar belum dapat disimpan. Coba gambar yang lebih sederhana.',
        'Image could not be saved. Try a simpler image.');
      if (status !== 200 || !Number.isInteger(data.revision)) throw Error('write failed');
      if (mode === 'undo') {
        back.pop();
        forward = bound(forward, strokes);
      } else if (mode === 'redo') {
        forward.pop();
        back = bound(back, strokes);
      } else {
        back = bound(back, strokes);
        forward = [];
      }
      revision = data.revision;
      strokes = Array.isArray(data.strokes) ? data.strokes : items;
      say('Anotasi tersimpan.', 'Annotation saved.');
    } catch {
      say('Simpan belum terkonfirmasi. Periksa papan sebelum mengulang.', 'Saving was not confirmed. Check the board before retrying.');
      fresh = true;
    } finally {
      writing = false;
      redraw(strokes);
      controls();
      if (fresh) refresh(true);
    }
  }

  const point = (event) => {
    const box = canvas.getBoundingClientRect();
    const clamp = (p, bound) => Math.round(Math.max(0, Math.min(bound, p)) * 10) / 10;
    return [clamp((event.clientX - box.left)*canvas.width/box.width, canvas.width),
      clamp((event.clientY - box.top)*canvas.height/box.height, canvas.height)];
  };
  const distance = ([x,y], [a,b], [c,d]) => {
    const dx=c-a, dy=d-b;
    const t = Math.min(1, Math.max(0, ((x-a)*dx+(y-b)*dy)/(dx*dx+dy*dy || 1)));
    return Math.hypot(x-a-t*dx, y-b-t*dy);
  };
  function hit(item, p) {
    const [x,y] = item.points[0], [a,b] = item.points.at(-1);
    if (item.tool === 'bitmap') return p[0] >= x && p[0] <= a && p[1] >= y && p[1] <= b;
    const near = Math.max(12, item.width*2);
    if (item.tool === 'text')
      return p[0]>=x-near && p[0]<=x+item.label.length*(12+item.width)*.58+near &&
             p[1]>=y-near && p[1]<=y+12+item.width+near;
    if (item.tool === 'box')
      return [[[x,y],[a,y]],[[a,y],[a,b]],[[a,b],[x,b]],[[x,b],[x,y]]].some(([u,v]) => distance(p,u,v)<near);
    if (item.tool === 'ellipse') {
      const rx=Math.max(1,Math.abs(a-x)/2), ry=Math.max(1,Math.abs(b-y)/2);
      return Math.abs(Math.hypot((p[0]-(x+a)/2)/rx,(p[1]-(y+b)/2)/ry)-1)*Math.min(rx,ry)<near;
    }
    return item.points.slice(1).some((v,i) => distance(p,item.points[i],v)<near);
  }

  panel.addEventListener('toggle', () => {
    btn?.setAttribute('aria-expanded', String(panel.open));
    syncPolling();
  });
  btn?.addEventListener('click', () => {
    panel.open = !panel.open;
    if (panel.open) panel.querySelector('summary').focus();
  });
  if (editor) {
    const paste = find('paste');
    if (paste) bitmapTools?.bind({
      canvas, button:paste, say, getRevision:() => revision,
      allowed:() => canRead() && !writing && revision >= 0 && !draft,
      commit:(item) => {
        if (strokes.filter(shape => shape.tool === 'bitmap').length >= 3)
          return say('Maksimal tiga gambar per papan. Hapus satu sebelum menempel lagi.',
            'Three images per board. Erase one before pasting another.');
        return save([...strokes, item], 'bitmap');
      },
    });
    panel.querySelectorAll('[data-board-tool]').forEach(button => button.addEventListener('click', () => {
      tool = button.dataset.boardTool;
      panel.querySelectorAll('[data-board-tool]').forEach(el => el.setAttribute('aria-pressed', String(el === button)));
      find('text-label').hidden = tool !== 'text';
      if (tool === 'text') find('text').focus();
    }));
    find('undo').addEventListener('click', () => { if (back.length) save(back.at(-1), 'undo'); });
    find('redo').addEventListener('click', () => { if (forward.length) save(forward.at(-1), 'redo'); });
    canvas.addEventListener('pointerdown', event => {
      if (event.button !== 0 || writing || closed || revision < 0 || pointer !== null) return;
      const p = point(event);
      if (tool === 'erase') {
        let i = strokes.length - 1;
        while (i >= 0 && !hit(strokes[i], p)) i--;
        if (i >= 0) save(strokes.filter((_, index) => index !== i), 'draw');
        return;
      }
      const shape = {tool, color:find('color').value, width:Number(find('width').value), points:[p,p]};
      if (tool === 'text') {
        const label = find('text').value.trim();
        if (!label) return say('Isi teks terlebih dahulu.', 'Enter text first.');
        save([...strokes, {...shape, points:[p], label}], 'draw');
        return;
      }
      pointer = event.pointerId;
      canvas.setPointerCapture(pointer);
      draft = shape;
      beginPreview();
      queuePreview();
    });
    canvas.addEventListener('pointermove', event => {
      if (!draft || event.pointerId !== pointer) return;
      const p = point(event);
      if (pathKinds.has(draft.tool) && draft.points.length < 128) draft.points.push(p);
      else draft.points[draft.points.length - 1] = p;
      queuePreview();
    });
    canvas.addEventListener('pointerup', event => {
      if (!draft || event.pointerId !== pointer) return;
      draft.points[draft.points.length - 1] = point(event);
      const shape = draft;
      draft = null;
      pointer = null;
      stopFrame();
      save([...strokes,shape], 'draw');
    });
    const cancel = () => { draft = null; pointer = null; stopFrame(); redraw(strokes); };
    canvas.addEventListener('pointercancel', cancel);
    canvas.addEventListener('lostpointercapture', () => { if (draft) cancel(); });
    find('publish').addEventListener('click', async () => {
      if (writing || revision < 1 || closed) return;
      writing = true;
      controls();
      try {
        const {status, data} = await request(panel.dataset.publish, {revision});
        if (status !== 200 || typeof data.url !== 'string') throw Error('publish failed');
        const url = new URL(data.url, location.href);
        if (url.origin !== location.origin || url.pathname !== panel.dataset.live + '/result') throw Error('invalid link');
        find('result').value = url.href;
        find('result-open').href = url.href;
        find('result-label').hidden = find('result-open').hidden = find('copy').hidden = false;
        say('Versi ini dibagikan secara privat.', 'This version was shared privately.');
      } catch {
        say('Belum dapat membagikan hasil. Muat ulang papan dan coba lagi.', 'Could not share the result. Reload the board and try again.');
      } finally { writing=false; controls(); }
    });
    find('copy').addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(find('result').value);
        say('Tautan disalin.', 'Link copied.');
      } catch {
        find('result').select();
        say('Salin tautan yang dipilih.', 'Copy the selected link.');
      }
    });
    find('open-files')?.addEventListener('click', () => {
      const files = document.querySelector('[data-sm-files]');
      if (files) {
        files.open = true;
        files.querySelector('summary').focus();
      }
    });
    controls();
  }
  document.addEventListener('visibilitychange', syncPolling);
  window.addEventListener('offline', syncPolling);
  window.addEventListener('online', syncPolling);
  syncPolling();
})();
