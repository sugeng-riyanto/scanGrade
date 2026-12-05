(function () {
  'use strict';
  function bound(shape, view) {
    const margin = 8;
    const availW = Math.max(1, view.w - 2 * margin);
    const availH = Math.max(1, view.h - 2 * margin);
    const w = Math.max(Math.min(216, availW), Math.min(availW, shape.w));
    const h = Math.max(Math.min(158, availH), Math.min(availH, shape.h));
    return {w, h,
      x: Math.max(view.x + margin, Math.min(view.x + view.w - w - margin, shape.x)),
      y: Math.max(view.y + margin, Math.min(view.y + view.h - h - margin, shape.y))};
  }
  if (typeof module !== 'undefined') module.exports = {bound};
  if (typeof document === 'undefined') return;
  const panel = document.querySelector('[data-sm-call]');
  if (!panel) return;
  const open = panel.querySelector('[data-sm-window-open]');
  const tools = panel.querySelector('[data-sm-window-tools]');
  const restore = panel.querySelector('[data-sm-window-restore]');
  const handle = panel.querySelector('[data-sm-window-move]');
  if (!open || !tools || !restore || !handle) return;
  const resizeHandle = panel.querySelector('[data-sm-window-resize]');
  const notify = () => panel.dispatchEvent(new Event('sg-scanmeet-window-change'));
  let live = false, shape = null, gesture = null;
  function view() {
    const v = window.visualViewport;
    const x = v?.offsetLeft || 0, y = v?.offsetTop || 0;
    const w = v?.width || window.innerWidth;
    let h = v?.height || window.innerHeight;
    const nav = document.querySelector('.sg-app-bottomnav');
    const navBox = nav?.getBoundingClientRect();
    if (navBox?.height && navBox.top > y) {
      const bottom = Math.min(navBox.top, window.innerHeight - navBox.height);
      if (bottom > y) h = Math.min(h, bottom - y);
    }
    return {x, y, w, h};
  }
  function place(next) {
    shape = bound(next, view());
    for (const key of ['x','y','w','h']) panel.style.setProperty('--sm-window-' + key, Math.round(shape[key]) + 'px');
  }
  function close(focus = true) {
    if (!live) return;
    live = false;
    gesture = null;
    delete panel.dataset.floating;
    tools.hidden = true;
    open.hidden = false;
    open.setAttribute('aria-pressed', 'false');
    notify();
    if (focus) open.focus({preventScroll: true});
  }
  open.addEventListener('click', () => {
    const vp = view();
    live = true;
    place(shape || {w: Math.min(432, vp.w * .8), h: Math.min(340, vp.h * .56),
      x: vp.x + vp.w, y: vp.y + vp.h});
    panel.dataset.floating = 'true';
    open.hidden = true;
    open.setAttribute('aria-pressed', 'true');
    tools.hidden = false;
    notify();
    restore.focus({preventScroll: true});
    window.requestAnimationFrame(() => { if (live) place(shape); });
  });
  restore.addEventListener('click', () => close());
  function bindPointer(button, resize) {
    if (!button) return;
    button.addEventListener('pointerdown', event => {
      if (!live || gesture || (event.pointerType === 'mouse' && event.button !== 0)) return;
      gesture = {id: event.pointerId, x: event.clientX, y: event.clientY, shape: {...shape}};
      button.setPointerCapture(event.pointerId);
    });
    button.addEventListener('pointermove', event => {
      if (!gesture || gesture.id !== event.pointerId) return;
      const dx = event.clientX - gesture.x, dy = event.clientY - gesture.y;
      const initial = gesture.shape;
      place(resize ? {...initial, w: initial.w + dx, h: initial.h + dy} : {...initial, x: initial.x + dx, y: initial.y + dy});
    });
    for (const ev of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      button.addEventListener(ev, event => { if (gesture?.id === event.pointerId) gesture = null; });
    }
  }
  bindPointer(handle, false);
  bindPointer(resizeHandle, true);
  const vector = {ArrowLeft: [-1,0], ArrowRight: [1,0], ArrowUp: [0,-1], ArrowDown: [0,1]};
  handle.addEventListener('keydown', event => {
    const step = vector[event.key];
    if (!live || !step) return;
    event.preventDefault();
    place({...shape, x: shape.x + 20 * step[0], y: shape.y + 20 * step[1]});
  });
  resizeHandle?.addEventListener('keydown', event => {
    const step = vector[event.key];
    if (!live || !step) return;
    event.preventDefault();
    place({...shape, w: shape.w + 20 * step[0], h: shape.h + 20 * step[1]});
  });
  for (const key of tools.querySelectorAll('[data-sm-window-size]')) {
    key.addEventListener('click', () => {
      if (!live) return;
      const d = Number(key.dataset.smWindowSize);
      place({...shape, w: shape.w + 48 * d, h: shape.h + 36 * d});
    });
  }
  panel.addEventListener('keydown', event => {
    if (!live || event.defaultPrevented || event.key !== 'Escape' || document.fullscreenElement || panel.querySelector('dialog[open]')) return;
    event.preventDefault();
    close();
  });
  panel.querySelector('[data-sm-leave]')?.addEventListener('click', () => close(false));
  const adjust = () => { if (live) place(shape); };
  window.addEventListener('resize', adjust);
  window.visualViewport?.addEventListener('resize', adjust);
  window.visualViewport?.addEventListener('scroll', adjust);
  open.hidden = false;
})();
