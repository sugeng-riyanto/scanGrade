(() => {
  const root = document.querySelector('[data-sm-meeting]');
  if (!root) return;
  const get = (name) => root.querySelector('[data-sm-window-' + name + ']');
  const full = get('full'), float = get('float'), restore = get('restore');
  const grip = get('grip'), size = get('size');
  let mode = '', box, drag, native = false, changing = false;
  const settings = root.querySelector('.sm-room-settings');
  document.addEventListener('pointerdown', (event) => {
    if (settings?.open && !settings.contains(event.target)) settings.open = false;
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !settings?.open) return;
    settings.open = false;
    settings.querySelector('summary')?.focus({preventScroll: true});
    event.preventDefault();
  });
  const view = root.querySelector('[data-sm-view]');
  const split = root.querySelector('[data-sm-size-split]');
  const camera = root.querySelector('[data-sm-size-camera]');
  const side = root.querySelector('[data-sm-speaker-side]');
  const reset = root.querySelector('[data-sm-size-reset]');
  const settingsKey = 'sg.scanmeet.video-size.v1';
  const wellFormed = (value, lo, hi, fallback) =>
    Number.isInteger(value) && value >= lo && value <= hi ? value : fallback;
  function drawSizes(save = false) {
    if (!view || !split || !camera) return;
    const share = wellFormed(Number(split.value), 35, 80, 65);
    const zoom = wellFormed(Number(camera.value), 50, 150, 100);
    const speakerSide = side?.value === 'left' ? 'left' : 'right';
    view.dataset.speakerSide = speakerSide;
    view.style.setProperty('--sm-content-fr', share + 'fr');
    view.style.setProperty('--sm-camera-fr', (100 - share) + 'fr');
    view.style.setProperty('--sm-gallery-depth', String(zoom / 10));
    view.style.setProperty('--sm-speaker-depth', String(9 * zoom / 100));
    view.style.setProperty('--sm-camera-cap', (.48 * zoom) + 'vh');
    if (reset) reset.disabled = share === 65 && zoom === 100 && speakerSide === 'right';
    if (save) {
      try { localStorage.setItem(settingsKey, JSON.stringify({share, zoom, speakerSide})); } catch { /* storage unavailable */ }
    }
  }
  if (split && camera) {
    try {
      const saved = JSON.parse(localStorage.getItem(settingsKey));
      split.value = wellFormed(saved?.share, 35, 80, 65);
      camera.value = wellFormed(saved?.zoom, 50, 150, 100);
      if (side) side.value = saved?.speakerSide === 'left' ? 'left' : 'right';
    } catch { /* restore HTML defaults */ }
    for (const input of [split, camera]) input.addEventListener('input', () => drawSizes(true));
    side?.addEventListener('change', () => drawSizes(true));
    reset?.addEventListener('click', () => {
      split.value = 65; camera.value = 100;
      if (side) side.value = 'right';
      drawSizes(true);
    });
    drawSizes();
  }
  // Native video PiP is separate from the in-page floating layout.
  // Opening/closing it never connects, disconnects or replaces the room.
  const pip = root.querySelector('[data-sm-pip]');
  const pipStatus = root.querySelector('[data-sm-pip-status]');
  if (pip && pipStatus) {
    let current = null, busy = false;
    const listeners = new WeakMap();
    const local = (id, en) => (document.documentElement.lang || 'en').startsWith('id') ? id : en;
    const say = (id, en) => { pipStatus.textContent = local(id, en); };
    const ready = (video) => video.readyState >= 1 && !video.closest('[hidden]') &&
      (!video.srcObject?.getVideoTracks || video.srcObject.getVideoTracks().some(track => track.readyState === 'live'));
    const getVideo = () => [
      '[data-sm-share-media] video', '[data-sm-speaker-media] video', '[data-sm-tracks] video',
    ].flatMap(selector => [...root.querySelectorAll(selector)]).find(ready);
    function sync() {
      const on = Boolean(current && (document.pictureInPictureElement === current ||
        current.webkitPresentationMode === 'picture-in-picture'));
      pip.setAttribute('aria-pressed', String(on));
    }
    async function close() {
      if (!current) return;
      const video = current;
      if (document.pictureInPictureElement === video) await document.exitPictureInPicture();
      else if (video.webkitPresentationMode === 'picture-in-picture') video.webkitSetPresentationMode('inline');
      sync();
    }
    pip.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      try {
        if (pip.getAttribute('aria-pressed') === 'true') { await close(); return; }
        const video = getVideo();
        if (!video) {
          say('Tunggu kamera peserta atau layar yang dibagikan.', 'Wait for a participant camera or shared screen.');
          return;
        }
        current = video;
        const update = () => {
          if (video !== current) return;
          sync();
          if (pip.getAttribute('aria-pressed') !== 'true') pipStatus.textContent = '';
        };
        const previous = listeners.get(video);
        if (previous) {
          video.removeEventListener('leavepictureinpicture', previous);
          video.removeEventListener('webkitpresentationmodechanged', previous);
        }
        listeners.set(video, update);
        video.addEventListener('leavepictureinpicture', update);
        video.addEventListener('webkitpresentationmodechanged', update);
        if (document.pictureInPictureEnabled && video.requestPictureInPicture) {
          await video.requestPictureInPicture();
        } else if (video.webkitSupportsPresentationMode?.('picture-in-picture') && video.webkitSetPresentationMode) {
          video.webkitSetPresentationMode('picture-in-picture');
        } else {
          say('Gunakan opsi video mengambang dari browser jika tersedia.', 'Use your browser’s video pop-out control if available.');
          return;
        }
        sync();
        say('Geser atau ubah ukuran jendela video dengan kontrol browser.', 'Move or resize the video window using its browser controls.');
      } catch (_) {
        sync();
        say('Jendela video belum bisa dibuka. Coba pilih video lain.', 'Could not open the video window. Try a different video.');
      } finally {
        busy = false;
      }
    });
    root.querySelector('[data-sm-leave]')?.addEventListener('click', () => {
      close().catch(() => {});
      pipStatus.textContent = '';
    });
    // Closing the native video window alone deliberately does not leave.
    new MutationObserver(() => {
      if (current && !root.contains(current)) close().catch(() => {});
    }).observe(root.querySelector('[data-sm-view]') || root, {childList: true, subtree: true});
  }
  const gap = 8;
  const clamp = (value, lower, upper) => Math.min(Math.max(value, lower), Math.max(lower, upper));
  const viewport = () => {
    const v = window.visualViewport;
    return { x: v?.offsetLeft ?? 0, y: v?.offsetTop ?? 0,
      w: v?.width ?? document.documentElement.clientWidth,
      h: v?.height ?? document.documentElement.clientHeight };
  };
  function place(value, resizing = false) {
    const view = viewport();
    const left = view.x + gap, top = view.y + gap;
    const right = view.x + view.w - gap, bottom = view.y + view.h - gap;
    const minW = Math.min(300, Math.max(1, right - left));
    const minH = Math.min(220, Math.max(1, bottom - top));
    const x = resizing ? clamp(value.x, left, right - minW) : value.x;
    const y = resizing ? clamp(value.y, top, bottom - minH) : value.y;
    const w = clamp(value.w, minW, right - (resizing ? x : left));
    const h = clamp(value.h, minH, bottom - (resizing ? y : top));
    box = { x: clamp(x, left, right - w), y: clamp(y, top, bottom - h), w, h };
    Object.assign(root.style, {
      left: box.x + 'px', top: box.y + 'px', width: box.w + 'px', height: box.h + 'px',
    });
  }
  function setMode(next) {
    mode = next;
    drag = null;
    if (next) root.dataset.windowMode = next;
    else delete root.dataset.windowMode;
    full.setAttribute('aria-pressed', String(next === 'full'));
    float.setAttribute('aria-pressed', String(next === 'float'));
    restore.hidden = !next;
    grip.hidden = size.hidden = next !== 'float';
    if (next === 'float') {
      const {x, y, w, h} = viewport();
      const width = Math.min(610, w - 2 * gap), height = Math.min(540, h - 2 * gap);
      place(box || {x: x + w - width - gap, y: y + h - height - gap, w: width, h: height});
    } else {
      for (const name of ['left', 'top', 'width', 'height']) root.style.removeProperty(name);
    }
  }
  async function change(next, returnFocus = null) {
    if (changing) return;
    changing = true;
    try {
      if (document.fullscreenElement === root) {
        await document.exitFullscreen();
        native = false;
      }
      setMode(next);
      returnFocus?.focus({preventScroll: true});
      if (next === 'full' && !document.fullscreenElement && root.requestFullscreen) {
        try {
          await root.requestFullscreen();
          native = document.fullscreenElement === root;
        } catch (_) { /* Keep the viewport-sized fallback. */ }
      }
    } finally {
      changing = false;
    }
  }
  full.addEventListener('click', () => change(mode === 'full' ? '' : 'full', full));
  float.addEventListener('click', () => change(mode === 'float' ? '' : 'float', float));
  restore.addEventListener('click', () => change('', mode === 'float' ? float : full));
  document.addEventListener('fullscreenchange', () => {
    if (native && !document.fullscreenElement) {
      native = false;
      if (!changing && mode === 'full') { setMode(''); full.focus({preventScroll: true}); }
    }
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !mode || document.fullscreenElement ||
        root.querySelector('dialog[open], [data-expanded="true"]') || event.defaultPrevented ||
        event.target?.matches?.('input,select,textarea,[contenteditable=true]')) return;
    const focus = mode === 'float' ? float : full;
    change('', focus);
  });
  function handle(el, resizing) {
    const adjust = (start, dx, dy) => place(resizing ?
      {...start, w: start.w + dx, h: start.h + dy} : {...start, x: start.x + dx, y: start.y + dy}, resizing);
    el.addEventListener('pointerdown', (event) => {
      if (mode !== 'float' || drag || event.button !== 0) return;
      drag = {id: event.pointerId, el, x: event.clientX, y: event.clientY, box: {...box}};
      el.setPointerCapture(event.pointerId);
    });
    el.addEventListener('pointermove', (event) => {
      if (drag?.id !== event.pointerId || drag.el !== el) return;
      adjust(drag.box, event.clientX - drag.x, event.clientY - drag.y);
    });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      el.addEventListener(type, (event) => { if (drag?.id === event.pointerId) drag = null; });
    }
    el.addEventListener('keydown', (event) => {
      const arrows = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
      if (mode !== 'float' || !arrows[event.key]) return;
      event.preventDefault();
      const [x, y] = arrows[event.key], step = event.shiftKey ? 40 : 12;
      adjust(box, x * step, y * step);
    });
  }
  handle(grip, false);
  handle(size, true);
  const fit = () => { if (mode === 'float') place(box); };
  window.addEventListener('resize', fit);
  window.visualViewport?.addEventListener('resize', fit);
  window.visualViewport?.addEventListener('scroll', fit);
})();
