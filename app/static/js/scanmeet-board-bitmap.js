(() => {
  'use strict';
  const types = new Set(['image/png', 'image/jpeg', 'image/webp']);
  const maxInput = 6 * 1024 * 1024;
  const maxWire = 70_000;
  const mimeHint = 'data:image/jpeg;base64,';
  const cache = new Map();

  function draw(ctx, item, repaint) {
    const data = item.bitmap;
    if (typeof data !== 'string' || data.length > 101400 ||
        !/^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$/.test(data)) return;
    let image = cache.get(data);
    if (!image) {
      if (cache.size >= 8) cache.delete(cache.keys().next().value);
      image = new Image();
      cache.set(data, image);
      image.onload = repaint;
      image.src = data;
    }
    if (!image.complete || !image.naturalWidth) return;
    const [[x, y], [a, b]] = item.points;
    ctx.drawImage(image, x, y, a - x, b - y);
  }

  async function encode(file) {
    if (!file || !types.has(file.type) || !file.size || file.size > maxInput) throw new Error('bitmap');
    const bytes = new Uint8Array(await file.slice(0, 16).arrayBuffer());
    const at = (offset, expected) => expected.every((value, index) => bytes[offset+index] === value);
    const valid = file.type === 'image/png' ? at(0, [137,80,78,71,13,10,26,10]) :
      file.type === 'image/jpeg' ? at(0, [255,216,255]) :
      at(0, [82,73,70,70]) && at(8, [87,69,66,80]);
    if (!valid) throw new Error('bitmap');
    const source = URL.createObjectURL(file);
    const img = new Image();
    const canvas = document.createElement('canvas');
    try {
      await new Promise((resolve, reject) => {
        img.onload = resolve;
        img.onerror = reject;
        img.src = source;
      });
      const w = img.naturalWidth, h = img.naturalHeight;
      if (!w || !h || w > 4096 || h > 4096 || w * h > 8_000_000) throw new Error('bitmap');
      const factor = Math.min(560 / w, 315 / h, 1);
      canvas.width = Math.max(1, Math.round(w * factor));
      canvas.height = Math.max(1, Math.round(h * factor));
      const ctx = canvas.getContext('2d', {alpha:false});
      if (!ctx) throw new Error('bitmap');
      ctx.fillStyle = 'white';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      for (const q of [.86, .74, .62, .5]) {
        const data = canvas.toDataURL('image/jpeg', q);
        if (data.startsWith(mimeHint) && data.length <= 4 * Math.floor(maxWire / 3) + mimeHint.length) {
          const width = Math.min(480, canvas.width);
          const height = Math.max(1, Math.round(canvas.height * width / canvas.width));
          const x = Math.round((1000 - width) / 2), y = Math.round((560 - height) / 2);
          return {tool:'bitmap', bitmap:data, points:[[x, y], [x + width, y + height]]};
        }
      }
      throw new Error('bitmap');
    } finally {
      URL.revokeObjectURL(source);
      canvas.width = canvas.height = 0;
    }
  }

  function bind({canvas, button, allowed, getRevision, commit, say}) {
    let loading = false;
    async function fromClipboard(getFile) {
      if (loading || !allowed()) return;
      const revision = getRevision();
      loading = true;
      try {
        const file = await getFile();
        if (!file || !types.has(file.type)) {
          say('Clipboard tidak berisi gambar PNG, JPG, atau WebP.', 'Clipboard has no PNG, JPEG, or WebP image.');
          return;
        }
        const item = await encode(file);
        if (!allowed() || revision !== getRevision()) {
          say('Papan berubah. Fokuskan papan dan tempel lagi.', 'The board changed. Focus it and paste again.');
          return;
        }
        await commit(item);
      } catch {
        say('Gambar belum bisa ditempel. Coba PNG, JPG, atau WebP yang lebih kecil, atau tempel setelah memilih papan.',
          'Could not paste the image. Try a smaller PNG, JPEG, or WebP, or paste after focusing the board.');
      } finally {
        loading = false;
      }
    }

    canvas.addEventListener('paste', event => {
      if (event.target !== canvas || document.activeElement !== canvas || !allowed() || loading) return;
      const item = Array.from(event.clipboardData?.items || [])
        .find(item => item.kind === 'file' && types.has(item.type));
      const file = item?.getAsFile() || Array.from(event.clipboardData?.files || []).find(file => types.has(file.type));
      if (!file) return; // Never consume text, URL, HTML, or unrelated paste.
      event.preventDefault();
      void fromClipboard(async () => file);
    });
    button.addEventListener('click', () => {
      if (!navigator.clipboard?.read) {
        canvas.focus();
        say('Papan dipilih. Gunakan Ctrl+V atau Cmd+V untuk menempel gambar.',
          'Board focused. Use Ctrl+V or Cmd+V to paste an image.');
        return;
      }
      void fromClipboard(async () => {
        const items = await navigator.clipboard.read();
        for (const item of items) {
          const type = item.types.find(type => types.has(type));
          if (type) return item.getType(type);
        }
        return null;
      });
    });
  }
  window.SGScanMeetBoardBitmap = {draw, bind};
})();
