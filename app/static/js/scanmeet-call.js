(() => {
  const root = document.querySelector('[data-sm-call]');
  if (!root) return;
  let sdk = window.LivekitClient;
  let sdkLoad;
  const lookup = (name) => root.querySelector('[data-sm-' + name + ']');
  const controls = {
    join: lookup('join'), leave: lookup('leave'), camera: lookup('call-camera'),
    mic: lookup('call-mic'), share: lookup('share'), audioOnly: lookup('audio-only'), sound: lookup('sound'),
    cameraQuality: lookup('camera-quality'), cameraResolution: lookup('camera-resolution'),
  };
  const status = lookup('call-status');
  const tracks = lookup('tracks');
  const effects = window.ScanMeetBackground?.install(root);
  const localized = (id, en) => (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  const put = (id, en) => { status.textContent = localized(id, en); };
  function loadSdk() {
    if (sdk?.Room) return Promise.resolve(sdk);
    if (sdkLoad) return sdkLoad;
    sdkLoad = new Promise((resolve, reject) => {
      const source = new URL(root.dataset.sdk, location.href);
      if (source.origin !== location.origin || !source.pathname.startsWith('/static/vendor/livekit/')) {
        reject(Error('Invalid meeting asset'));
        return;
      }
      const script = document.createElement('script');
      script.src = source.href;
      const finish = (loaded) => {
        window.clearTimeout(deadline);
        script.onload = script.onerror = null;
        if (loaded && window.LivekitClient?.Room) resolve(window.LivekitClient);
        else { script.remove(); reject(Error('Meeting asset unavailable')); }
      };
      const deadline = window.setTimeout(() => finish(false), 45000);
      script.onload = () => finish(true);
      script.onerror = () => finish(false);
      document.head.append(script);
    }).catch(error => {
      sdkLoad = undefined;
      throw error;
    });
    return sdkLoad;
  }

  // Respect the browser's explicit data-saver setting. Users may override it here.
  if (navigator.connection?.saveData === true) controls.audioOnly.checked = true;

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
    effects?.setInUse(me?.isCameraEnabled);
    if (controls.cameraQuality)
      controls.cameraQuality.disabled = controls.audioOnly.checked || Boolean(me?.isCameraEnabled) || controls.camera?.disabled === true;
    if (controls.cameraResolution) {
      const source = sdk?.Track?.Source?.Camera;
      const settings = me?.isCameraEnabled && source
        ? me.getTrackPublication?.(source)?.track?.mediaStreamTrack?.getSettings?.() : null;
      const measured = Number.isFinite(settings?.width) && Number.isFinite(settings?.height);
      controls.cameraResolution.hidden = !measured;
      controls.cameraResolution.textContent = measured
        ? localized('Sumber kamera: ', 'Camera source: ') + settings.width + ' × ' + settings.height : '';
    }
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
    effects?.stopPreview();
    syncButtons();
  };

  const join = async () => {
    if (pending || room || leftPage) return;
    pending = true;
    controls.join.disabled = true;
    window.dispatchEvent(new Event('scanmeet:release-preview'));
    put('Menghubungkan ke rapat…', 'Connecting to the meeting…');
    let candidate;
    try {
      sdk = await loadSdk();
      if (leftPage) return;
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

  async function standardCamera(me, on) {
    if (!on || controls.cameraQuality?.value !== 'hd') return me.setCameraEnabled(on);
    try {
      return await me.setCameraEnabled(true, {resolution: {width:1280, height:720, frameRate:30}},
        {simulcast:true});
    } catch (error) {
      // Constraint failures can be retried on the original browser defaults.
      // A denied permission or a busy camera is not a reason to retry.
      if (!['OverconstrainedError','ConstraintNotSatisfiedError'].includes(error?.name) ||
          room?.localParticipant !== me || leftPage || controls.audioOnly.checked) throw error;
      const publication = await me.setCameraEnabled(true);
      put('HD tidak didukung oleh kamera ini. Kamera memakai setelan otomatis.',
        'This camera does not support HD. The camera is using automatic settings.');
      return publication;
    }
  }

  async function cameraWithEffects(me, on) {
    const source = sdk.Track.Source.Camera;
    if (!on) {
      const track = me.getTrackPublication(source)?.track;
      if (track) return me.unpublishTrack(track, true);
      return me.setCameraEnabled(false);
    }
    effects.stopPreview();
    const processor = effects.processor();
    if (!processor) return standardCamera(me, true);
    const track = await sdk.createLocalVideoTrack({resolution: {width:640,height:360,frameRate:15}});
    try {
      await track.setProcessor(processor);
      if (processor.processedTrack?.readyState !== 'live' || room?.localParticipant !== me ||
          leftPage || controls.audioOnly.checked) throw Error('Effects not ready, camera not published');
      return await me.publishTrack(track, {source});
    } catch (error) {
      track.stop();
      await processor.destroy();
      throw error;
    }
  }

  function bindToggle(button, enabled, method) {
    button?.addEventListener('click', async () => {
      const participant = room?.localParticipant;
      if (!participant || button.disabled) return;
      if (controls.audioOnly.checked && method !== 'setMicrophoneEnabled') {
        put('Nonaktifkan mode audio saja untuk menyalakan video.', 'Turn off audio-only mode to enable video.');
        return;
      }
      button.disabled = true;
      const isCamera = method === 'setCameraEnabled';
      const effectCamera = isCamera && effects;
      if (effectCamera) effects.setBusy(true);
      if (isCamera && controls.cameraQuality) controls.cameraQuality.disabled = true;
      try {
        if (effectCamera) await cameraWithEffects(participant, !participant[enabled]);
        else if (isCamera) await standardCamera(participant, !participant[enabled]);
        else await participant[method](!participant[enabled]);
        // A permission prompt may finish after the participant chose audio only.
        if (isCamera && room?.localParticipant === participant && controls.audioOnly.checked &&
            participant.isCameraEnabled) {
          if (effectCamera) await cameraWithEffects(participant, false);
          else await standardCamera(participant, false);
        }
      } catch (error) {
        if (effectCamera) effects.issue(error);
        put('Perangkat atau izin tidak tersedia.', 'The device or permission is unavailable.');
      } finally {
        if (effectCamera) effects.setBusy(false);
        button.disabled = false;
        syncButtons();
      }
    });
  }
  controls.join.addEventListener('click', join);
  controls.audioOnly.addEventListener('change', async () => {
    refreshSubscriptions();
    if (!controls.audioOnly.checked || !room) { syncButtons(); return; }
    const me = room.localParticipant;
    const stops = [];
    if (me.isCameraEnabled) stops.push(effects ? cameraWithEffects(me, false) : me.setCameraEnabled(false));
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
  syncButtons();
})();
