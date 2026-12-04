(() => {
  const root = document.querySelector('[data-sm-call]');
  const sdk = window.LivekitClient;
  if (!root) return;
  const lookup = (name) => root.querySelector('[data-sm-' + name + ']');
  const controls = {
    join: lookup('join'), leave: lookup('leave'), camera: lookup('call-camera'),
    mic: lookup('call-mic'), share: lookup('share'), audioOnly: lookup('audio-only'), sound: lookup('sound'),
  };
  const status = lookup('call-status');
  const tracks = lookup('tracks');
  const localized = (id, en) => (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  const put = (id, en) => { status.textContent = localized(id, en); };
  if (!sdk) {
    controls.join.disabled = true;
    put('Video tidak tersedia. Muat ulang halaman.', 'Video is unavailable. Reload the page.');
    return;
  }

  let room = null;
  let pending = false;
  let leftPage = false;
  const elements = new Map();
  const localVideo = new Map();
  const visible = (live) => {
    controls.join.hidden = live;
    if (controls.sound) controls.sound.hidden = !live || room?.canPlaybackAudio !== false;
    for (const key of ['leave', 'camera', 'mic', 'share']) {
      if (controls[key]) controls[key].hidden = !live ||
        (key === 'share' && !navigator.mediaDevices?.getDisplayMedia);
    }
  };
  const syncButtons = () => {
    const me = room?.localParticipant;
    for (const [key, value] of [['camera', me?.isCameraEnabled], ['mic', me?.isMicrophoneEnabled],
      ['share', me?.isScreenShareEnabled]]) {
      controls[key]?.setAttribute('aria-pressed', String(Boolean(value)));
    }
  };
  const remove = (track) => {
    elements.get(track)?.forEach((element) => element.remove());
    elements.delete(track);
    track.detach().forEach((element) => element.remove());
  };
  const attach = (track) => {
    if (elements.has(track)) return;
    const element = track.attach();
    element.autoplay = true;
    if (track.kind === sdk.Track.Kind.Video) {
      element.playsInline = true;
      element.className = 'w-full rounded-lg';
    }
    tracks.append(element);
    elements.set(track, [element]);
  };
  const subscribe = (publication) => {
    if (!publication.setSubscribed) return;
    const wanted = !controls.audioOnly.checked || publication.kind === sdk.Track.Kind.Audio;
    if (publication.isDesired !== wanted) publication.setSubscribed(wanted);
  };
  const refreshSubscriptions = () => {
    room?.remoteParticipants.forEach((participant) => participant.trackPublications.forEach(subscribe));
  };
  const reset = () => {
    for (const track of elements.keys()) remove(track);
    localVideo.clear();
    room = null;
    visible(false);
    syncButtons();
  };

  const join = async () => {
    if (pending || room || leftPage) return;
    pending = true;
    controls.join.disabled = true;
    window.dispatchEvent(new Event('scanmeet:release-preview'));
    put('Menghubungkan video…', 'Connecting video…');
    let candidate;
    try {
      const response = await fetch(root.dataset.ticket, {
        credentials: 'same-origin', method: 'POST', cache: 'no-store', redirect: 'error',
        headers: {'X-CSRF-Token': lookup('call-csrf').value, 'Accept': 'application/json'},
      });
      if (!response.ok) throw Error('Admission unavailable');
      const grant = await response.json();
      if (leftPage) return;
      candidate = new sdk.Room({adaptiveStream: true, dynacast: true});
      room = candidate;
      candidate.on(sdk.RoomEvent.TrackPublished, subscribe);
      candidate.on(sdk.RoomEvent.AudioPlaybackStatusChanged, () => {
        if (room === candidate && controls.sound) controls.sound.hidden = candidate.canPlaybackAudio !== false;
      });
      candidate.on(sdk.RoomEvent.TrackSubscribed, attach);
      candidate.on(sdk.RoomEvent.TrackUnsubscribed, remove);
      candidate.on(sdk.RoomEvent.LocalTrackPublished, (publication) => {
        if (publication.track && publication.kind === sdk.Track.Kind.Video) {
          localVideo.set(publication.trackSid, publication.track);
          attach(publication.track);
          elements.get(publication.track).forEach((element) => { element.muted = true; });
        }
        syncButtons();
      });
      candidate.on(sdk.RoomEvent.LocalTrackUnpublished, (publication) => {
        const track = localVideo.get(publication.trackSid);
        if (track) {
          remove(track);
          localVideo.delete(publication.trackSid);
        }
        syncButtons();
      });
      candidate.on(sdk.RoomEvent.Reconnecting, () => {
        if (room === candidate) put('Koneksi terputus. Menyambungkan ulang…', 'Connection lost. Reconnecting…');
      });
      candidate.on(sdk.RoomEvent.Reconnected, () => {
        if (room !== candidate) return;
        refreshSubscriptions();
        put('Tersambung kembali.', 'Reconnected.');
      });
      candidate.on(sdk.RoomEvent.Disconnected, () => {
        if (room !== candidate) return;
        reset();
        if (!leftPage) put('Video terputus. Masuk lagi bila rapat masih berjalan.',
          'Video disconnected. Rejoin if the meeting is still open.');
      });
      await candidate.connect(grant.url, grant.token, {autoSubscribe:false});
      if (leftPage || room !== candidate) {
        await candidate.disconnect();
        return;
      }
      refreshSubscriptions();
      visible(true);
      put('Tersambung. Kamera dan mikrofon mati.', 'Connected. Camera and microphone are off.');
    } catch {
      if (candidate) await candidate.disconnect().catch(() => {});
      if (room === candidate || !room) reset();
      if (!leftPage) put('Belum tersambung. Coba masuk lagi.', 'Unable to connect. Try joining again.');
    } finally {
      pending = false;
      controls.join.disabled = false;
    }
  };

  function bindToggle(button, enabled, method) {
    button?.addEventListener('click', async () => {
      const participant = room?.localParticipant;
      if (!participant || button.disabled) return;
      if (controls.audioOnly.checked && method !== 'setMicrophoneEnabled') {
        put('Nonaktifkan mode audio saja untuk menyalakan video.', 'Turn off audio-only mode to enable video.');
        return;
      }
      button.disabled = true;
      try {
        await participant[method](!participant[enabled]);
      } catch {
        put('Perangkat atau izin tidak tersedia.', 'The device or permission is unavailable.');
      } finally {
        button.disabled = false;
        syncButtons();
      }
    });
  }
  controls.join.addEventListener('click', join);
  controls.audioOnly.addEventListener('change', async () => {
    refreshSubscriptions();
    if (!controls.audioOnly.checked || !room) return;
    const me = room.localParticipant;
    const stops = [];
    if (me.isCameraEnabled) stops.push(me.setCameraEnabled(false));
    if (me.isScreenShareEnabled) stops.push(me.setScreenShareEnabled(false));
    if ((await Promise.allSettled(stops)).some((result) => result.status === 'rejected')) {
      put('Video lokal belum berhenti. Periksa kontrol kamera atau layar.', 'Local video may still be on. Check the camera or share control.');
    }
    syncButtons();
  });
  controls.sound?.addEventListener('click', async () => {
    try { await room?.startAudio(); }
    catch { put('Audio belum dapat diputar.', 'Audio cannot play yet.'); }
  });
  bindToggle(controls.camera, 'isCameraEnabled', 'setCameraEnabled');
  bindToggle(controls.mic, 'isMicrophoneEnabled', 'setMicrophoneEnabled');
  bindToggle(controls.share, 'isScreenShareEnabled', 'setScreenShareEnabled');
  controls.leave.addEventListener('click', () => room?.disconnect().catch(() => reset()));
  window.addEventListener('pagehide', () => {
    leftPage = true;
    const active = room;
    reset();
    active?.disconnect().catch(() => {});
  });
  window.addEventListener('pageshow', () => { leftPage = false; });
})();
