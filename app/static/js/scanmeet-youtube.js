(() => {
  const pane = document.querySelector('[data-sm-youtube-settings]');
  if (!pane) return;
  const shortcut = document.querySelector('[data-sm-youtube-open]');
  const output = pane.querySelector('[data-sm-youtube-copy-text]');
  const status = pane.querySelector('[data-sm-youtube-status]');
  const text = (id, en) => (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  shortcut?.addEventListener('click', () => {
    pane.open = !pane.open;
    if (pane.open) pane.querySelector('summary').focus();
  });
  pane.addEventListener('toggle', () => shortcut?.setAttribute('aria-expanded', String(pane.open)));
  for (const button of pane.querySelectorAll('[data-sm-youtube-copy]')) {
    button.addEventListener('click', async () => {
      const profile = [
        'YouTube Live / RTMPS',
        button.dataset.widthHeight + ', 30 fps',
        'H.264 CBR ' + button.dataset.bitrate + ' kbps',
        text('Keyframe 2 detik', '2-second keyframes'),
        'AAC stereo, 128 kbps, 44.1 kHz'
      ].join('\n');
      try {
        await navigator.clipboard.writeText(profile);
        output.hidden = true;
        status.textContent = text('Setelan OBS disalin.', 'OBS settings copied.');
      } catch {
        output.value = profile;
        output.hidden = false;
        output.focus();
        output.select();
        status.textContent = text('Setelan siap disalin dari kotak teks.', 'Copy the settings from the text field.');
      }
    });
  }
})();
