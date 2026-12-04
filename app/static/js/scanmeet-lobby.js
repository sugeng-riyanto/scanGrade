(() => {
  const root = document.querySelector('[data-scanmeet-lobby]');
  if (!root) return;
  const video = root.querySelector('video');
  const deviceStatus = root.querySelector('[data-sm-device-status]');
  const copyStatus = root.querySelector('[data-sm-copy-status]');
  const localized = (id, en) =>
    (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  let stream;
  let generation = 0;
  let timeout;
  const stopTracks = (target) => target?.getTracks().forEach((track) => track.stop());
  const stop = () => {
    generation += 1;
    clearTimeout(timeout);
    stopTracks(stream);
    stream = undefined;
    if (video) {
      video.srcObject = null;
      video.hidden = true;
    }
  };
  const check = async (camera) => {
    stop();
    const requestId = generation;
    if (!navigator.mediaDevices?.getUserMedia) {
      deviceStatus.textContent = localized('Tes perangkat tidak didukung.', 'Device check is unavailable.');
      return;
    }
    deviceStatus.textContent = localized('Menunggu izin perangkat…', 'Waiting for permission…');
    try {
      const result = await navigator.mediaDevices.getUserMedia({video: camera, audio: !camera});
      if (generation !== requestId) {
        stopTracks(result);
        return;
      }
      stream = result;
      if (camera) {
        video.srcObject = result;
        video.hidden = false;
      }
      deviceStatus.textContent = camera
        ? localized('Kamera aktif. Tes berhenti setelah 15 detik.', 'Camera active. The check stops after 15 seconds.')
        : localized('Mikrofon terdeteksi. Tidak ada audio yang dikirim.', 'Mic detected. No audio is transmitted.');
      timeout = setTimeout(() => {
        stop();
        deviceStatus.textContent = localized('Tes selesai.', 'Check finished.');
      }, camera ? 15000 : 2000);
    } catch {
      if (generation === requestId) {
        deviceStatus.textContent = localized('Perangkat tidak tersedia atau izin ditolak.',
          'Device unavailable or permission denied.');
      }
    }
  };
  root.querySelector('[data-sm-camera]')?.addEventListener('click', () => check(true));
  root.querySelector('[data-sm-mic]')?.addEventListener('click', () => check(false));
  root.querySelector('[data-sm-stop]')?.addEventListener('click', () => {
    stop();
    deviceStatus.textContent = localized('Tes dihentikan.', 'Check stopped.');
  });
  window.addEventListener('pagehide', stop);
  window.addEventListener('scanmeet:release-preview', stop);
  document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });
  root.querySelector('[data-sm-copy]')?.addEventListener('click', async () => {
    try {
      // Discard tracking parameters and fragments.
      await navigator.clipboard.writeText(location.origin + location.pathname);
      copyStatus.textContent = localized('Tautan disalin. Izin masuk tetap diperiksa.', 'Link copied. Access still requires permission.');
    } catch {
      copyStatus.textContent = localized('Salin alamat dari bilah browser.', 'Copy the address from your browser.');
    }
  });
})();
