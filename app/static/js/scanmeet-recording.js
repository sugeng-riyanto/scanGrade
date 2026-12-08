(() => {
  const duration = 20 * 60 * 1000;
  const byteLimit = 256 * 1024 * 1024;
  const mimeCandidates = ['video/webm;codecs=vp8', 'video/webm', 'video/mp4'];

  function install(root) {
    const panel = root.querySelector('[data-sm-recording]');
    if (!panel || typeof window.MediaRecorder !== 'function' ||
        typeof window.MediaStream !== 'function' || !window.URL?.createObjectURL) return;
    const find = (part) => panel.querySelector('[data-sm-recording-' + part + ']');
    const consent = find('consent'), start = find('start'), stop = find('stop'), active = find('active');
    const status = find('status'), download = find('download'), discard = find('discard');
    panel.hidden = false;

    let track = null, session = null, resultUrl = null, downloaded = false;
    let information = ['Bagikan layar Anda untuk mulai.', 'Share your screen first.'];
    const local = (id, en) => (document.documentElement.lang || 'en').startsWith('id') ? id : en;
    const renderStatus = () => { status.textContent = local(...information); };
    const say = (id, en) => { information = [id, en]; renderStatus(); };
    const state = () => {
      const available = track?.readyState === 'live';
      start.disabled = !available || !consent.checked || Boolean(session || resultUrl && !downloaded);
      stop.hidden = !session;
      stop.disabled = Boolean(session?.stopping);
      active.hidden = !session;
      consent.disabled = Boolean(session);
      download.hidden = discard.hidden = !resultUrl;
    };
    function removeResult() {
      if (resultUrl) window.URL.revokeObjectURL(resultUrl);
      resultUrl = null;
      downloaded = false;
      download.removeAttribute('href');
      download.removeAttribute('download');
    }
    function stopRecording() {
      if (!session || session.stopping) return;
      session.stopping = true;
      window.clearTimeout(session.timer);
      state();
      const current = session;
      current.stopTimer = window.setTimeout(() => finish(current, true), 5000);
      if (current.recorder.state !== 'inactive') {
        try { current.recorder.stop(); }
        catch { finish(current, true); }
      }
    }
    function finish(current, failed = false) {
      if (session !== current) return;
      window.clearTimeout(current.timer);
      window.clearTimeout(current.stopTimer);
      session = null;
      consent.checked = false;
      if (failed || current.overflow) {
        if (current.recorder.state !== 'inactive') {
          try { current.recorder.stop(); } catch { /* The recorder already closed. */ }
        }
        say('Rekaman gagal disimpan di perangkat ini.', 'The recording could not be saved on this device.');
      } else if (current.bytes) {
        const reported = current.recorder.mimeType || current.chunks[0]?.type;
        const mime = /^video\/(mp4|webm)(?:;|$)/i.test(reported || '') ? reported.split(';')[0] : 'video/webm';
        const stamp = new Date().toISOString().replace(/[:.]/g, '-');
        try {
          resultUrl = window.URL.createObjectURL(new Blob(current.chunks, {type: mime}));
          download.setAttribute('href', resultUrl);
          download.setAttribute('download', 'scanmeet-screen-' + stamp + '.' + (mime === 'video/mp4' ? 'mp4' : 'webm'));
          say('Rekaman siap diunduh.', 'Your recording is ready to download.');
        } catch {
          say('Rekaman gagal disimpan di perangkat ini.', 'The recording could not be saved on this device.');
        }
      } else {
        say('Rekaman terlalu singkat untuk disimpan.', 'The recording was too short to save.');
      }
      current.chunks.length = 0;
      state();
    }

    function ended() { setTrack(null); }
    function setTrack(next) {
      next = next?.kind === 'video' && next.readyState === 'live' ? next : null;
      if (track === next) return;
      track?.removeEventListener('ended', ended);
      if (session) stopRecording();
      else if (!resultUrl) {
        if (next) say('Layar siap. Konfirmasi izin peserta sebelum mulai.', 'Screen ready. Confirm participant permission before starting.');
        else say('Bagikan layar Anda untuk mulai.', 'Share your screen first.');
      }
      track = next;
      track?.addEventListener('ended', ended, {once: true});
      state();
    }

    start.addEventListener('click', () => {
      if (!track || track.readyState !== 'live' || !consent.checked || session || resultUrl && !downloaded) return;
      // Reuse the single published screen video track. Never clone, stop or
      // modify it, and never attach a microphone, camera or remote media.
      let current;
      try {
        const mimeType = mimeCandidates.find((mime) => window.MediaRecorder.isTypeSupported?.(mime));
        const options = {videoBitsPerSecond: 1_600_000};
        if (mimeType) options.mimeType = mimeType;
        const recorder = new window.MediaRecorder(new window.MediaStream([track]), options);
        current = {recorder, chunks: [], bytes: 0, started: Date.now()};
        recorder.addEventListener('dataavailable', (event) => {
          if (session !== current || !event.data?.size) return;
          if (current.bytes + event.data.size > byteLimit) {
            current.overflow = true;
            stopRecording();
            return;
          }
          current.bytes += event.data.size;
          current.chunks.push(event.data);
          if (current.bytes >= byteLimit - 8 * 1024 * 1024 || Date.now() - current.started >= duration) stopRecording();
        });
        recorder.addEventListener('error', () => finish(current, true), {once: true});
        recorder.addEventListener('stop', () => finish(current), {once: true});
        recorder.start(1000);
        removeResult();
        session = current;
        current.timer = window.setTimeout(stopRecording, duration);
        say('Jangan tutup tab saat merekam.', 'Keep this tab open while recording.');
      } catch {
        say('Browser tidak dapat merekam layar yang dibagikan.', 'This browser could not record the shared screen.');
      }
      state();
    });
    stop.addEventListener('click', stopRecording);
    consent.addEventListener('change', state);
    panel.addEventListener('toggle', () => { if (session && !panel.open) panel.open = true; });
    download.addEventListener('click', () => {
      if (!resultUrl) return;
      downloaded = true;
      state();
    });
    discard.addEventListener('click', () => {
      if (resultUrl && !downloaded && !window.confirm(local(
        'Hapus rekaman yang belum diunduh?', 'Discard the recording before downloading it?'))) return;
      removeResult();
      if (track) say('Layar siap. Konfirmasi izin peserta sebelum mulai.', 'Screen ready. Confirm participant permission before starting.');
      else say('Bagikan layar Anda untuk mulai.', 'Share your screen first.');
      state();
    });
    window.addEventListener('beforeunload', (event) => {
      if (!session && (!resultUrl || downloaded)) return;
      event.preventDefault();
      event.returnValue = true;
    });
    window.addEventListener('pagehide', (event) => {
      if (event.persisted) { stopRecording(); return; }
      track?.removeEventListener('ended', ended);
      track = null;
      const current = session;
      stopRecording();
      session = null; // Ignore recorder events after the document is gone.
      if (current) {
        window.clearTimeout(current.stopTimer);
        current.chunks.length = 0;
      }
      removeResult();
    });
    const observer = new MutationObserver(renderStatus);
    observer.observe(document.documentElement, {attributes: true, attributeFilter: ['lang']});
    renderStatus();
    state();
    return {setTrack};
  }
  window.ScanMeetRecording = {install};
})();
