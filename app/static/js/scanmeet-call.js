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
  const shareUnavailable = lookup('share-unavailable');
  const canShareScreen = () => typeof navigator.mediaDevices?.getDisplayMedia === 'function';
  const tracks = lookup('tracks');
  const gallery = {
    empty: lookup('gallery-empty'), nav: lookup('gallery-nav'), prev: lookup('gallery-prev'),
    next: lookup('gallery-next'), count: lookup('gallery-count'), audio: lookup('audio-tracks'),
    focus: lookup('share-focus'), caption: lookup('share-caption'), share: lookup('share-media'),
    cleanShell: lookup('clean-shell'), cleanClose: lookup('clean-close'),
  };
  const view = {
    root: lookup('view'), tools: lookup('view-tools'), mode: lookup('view-mode'), fit: lookup('camera-fit'),
    fullscreen: lookup('view-full'), unpin: lookup('view-unpin'), status: lookup('view-status'),
    speaker: lookup('speaker'), speakerCaption: lookup('speaker-caption'), speakerMedia: lookup('speaker-media'),
    noShare: lookup('view-no-share'),
  };
  let pinned = null, speaker = null, mode = 'auto', expanded = false, fullscreenPending = false;
  let cleanSource = null, nativeWasActive = false, exitingNative = false;
  // Only the current shared track's mount can enter native fullscreen. The
  // gallery, presenter toolbar, chat, labels and fallback exit stay outside it.
  const fullscreenActive = () => Boolean(gallery.share && document.fullscreenElement === gallery.share);
  const hasMountedShare = () => Boolean(focusedShare?.publication?.track && gallery.share?.querySelector('video'));
  const restoreViewFocus = () => queueMicrotask(() => {
    const target = view.fullscreen && !view.fullscreen.hidden ? view.fullscreen :
      (joined && view.tools?.querySelector('summary')) || controls.join;
    target?.focus({preventScroll: true});
  });
  const syncFullscreen = () => {
    if (!view.fullscreen) return;
    const on = expanded || fullscreenActive();
    view.fullscreen.hidden = !hasMountedShare();
    view.fullscreen.setAttribute('aria-pressed', String(on));
    view.fullscreen.textContent = on ? localized('Keluar layar penuh', 'Exit full screen') :
      localized('Besarkan materi', 'Enlarge shared screen');
  };
  const closeExpanded = () => {
    const wasFallback = expanded;
    expanded = false;
    cleanSource = null;
    if (gallery.cleanShell) {
      delete gallery.cleanShell.dataset.cleanFallback;
      gallery.cleanShell.removeAttribute('role');
      gallery.cleanShell.removeAttribute('aria-modal');
    }
    if (gallery.cleanClose) gallery.cleanClose.hidden = true;
    if (wasFallback) restoreViewFocus();
    if (fullscreenActive() && !exitingNative && document.exitFullscreen) {
      exitingNative = true;
      document.exitFullscreen().catch(() => {}).finally(() => { exitingNative = false; });
    }
  };
  const openFallback = () => {
    if (!gallery.cleanShell || !gallery.cleanClose) return;
    expanded = true;
    gallery.cleanShell.dataset.cleanFallback = 'true';
    gallery.cleanShell.setAttribute('role', 'dialog');
    gallery.cleanShell.setAttribute('aria-modal', 'true');
    gallery.cleanClose.hidden = false;
    gallery.cleanClose.focus({preventScroll: true});
  };
  const effects = window.ScanMeetBackground?.install(root);
  const localized = (id, en) => (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  const put = (id, en) => { status.textContent = localized(id, en); };
  // Presenter's mirror uses only their already-published video track. It has no audio,
  // never requests a capture/permission, and sits outside the clean fullscreen target.
  const preview = Object.fromEntries(['entry', 'toggle', 'panel', 'hide', 'media', 'placeholder', 'mic',
    'camera', 'move', 'shrink', 'grow', 'resize'].map(key => [key, lookup('preview-' + key)]));
  let previewOpen = false, previewShare = null, previewVideo = null, previewVideoFailed = false;
  let previewPosition = null, previewGesture = null, previewReconnecting = false;
  let previewWatched = new Set();
  const previewEvents = ['mute', 'unmute', 'ended'];
  const stateOf = (publication, requested = false) => {
    if (!publication) return requested ? 'unavailable' : 'off';
    if (publication.isMuted === true) return 'off';
    const media = publication.track?.mediaStreamTrack;
    if (!media || media.readyState !== 'live') return 'unavailable';
    if (previewReconnecting || publication.track?.isUpstreamPaused === true || media.muted) return 'paused';
    return media.enabled === false ? 'off' : 'active';
  };
  const drawDeviceState = (node, publication, requested, label) => {
    const state = stateOf(publication, requested);
    const words = {
      active: localized('aktif', 'on'), off: localized('mati', 'off'),
      paused: localized('terjeda', 'paused'), unavailable: localized('tidak tersedia', 'unavailable'),
    };
    const message = label + ': ' + words[state];
    node.dataset.state = state;
    if (node.textContent !== message) node.textContent = message;
  };
  const detachPreview = () => {
    if (!previewVideo) return;
    previewVideo.srcObject = null; // Never stop or dispose the published source track.
    previewVideo.remove();
    previewVideo = null;
  };
  const closePreview = (restoreFocus = false) => {
    if (!preview.panel) return;
    if (previewGesture) {
      const {handle, id} = previewGesture;
      if (handle.hasPointerCapture?.(id)) handle.releasePointerCapture(id);
    }
    previewGesture = null;
    previewOpen = false;
    preview.panel.hidden = true;
    preview.toggle.setAttribute('aria-expanded', 'false');
    detachPreview();
    if (restoreFocus && !preview.entry.hidden) preview.toggle.focus({preventScroll: true});
  };
  const syncPreview = () => {
    if (!preview.panel) return;
    const me = joined && room?.localParticipant;
    const get = (name, fallback) => me?.getTrackPublication?.(sdk?.Track?.Source?.[name] || fallback);
    const publication = get('ScreenShare', 'screen_share');
    const media = publication?.track?.mediaStreamTrack;
    const mic = get('Microphone', 'microphone');
    const camera = get('Camera', 'camera');
    const watch = new Set([media, mic?.track?.mediaStreamTrack, camera?.track?.mediaStreamTrack].filter(Boolean));
    for (const track of previewWatched) if (!watch.has(track)) {
      previewEvents.forEach(event => track.removeEventListener?.(event, syncPreview));
    }
    for (const track of watch) if (!previewWatched.has(track)) {
      previewEvents.forEach(event => track.addEventListener?.(event, syncPreview));
    }
    previewWatched = watch;
    const sharing = Boolean(publication && media?.kind === 'video' && media.readyState === 'live');
    const eligible = sharing && !expanded && !fullscreenActive() && !controls.audioOnly.checked;
    const hadPreviewFocus = preview.panel.contains(document.activeElement) || document.activeElement === preview.toggle;
    preview.entry.hidden = !eligible;
    if (!sharing || media !== previewShare) {
      closePreview();
      previewPosition = null;
      previewVideoFailed = false;
      for (const property of ['top', 'left', 'right', 'bottom', 'width']) preview.panel.style.removeProperty(property);
    } else if (!eligible) closePreview();
    if (hadPreviewFocus && !sharing) {
      queueMicrotask(() => (joined ? controls.share : controls.join)?.focus({preventScroll: true}));
    } else if (hadPreviewFocus && sharing && media !== previewShare && eligible) {
      preview.toggle.focus({preventScroll: true});
    }
    previewShare = sharing ? media : null;
    if (!eligible || !previewOpen) return;
    drawDeviceState(preview.mic, mic, me.isMicrophoneEnabled, localized('Mikrofon', 'Microphone'));
    drawDeviceState(preview.camera, camera, me.isCameraEnabled, localized('Kamera', 'Camera'));
    const active = stateOf(publication) === 'active' && !previewVideoFailed;
    if (active && !previewVideo) {
      try {
        const video = document.createElement('video');
        video.defaultMuted = video.muted = video.autoplay = video.playsInline = true;
        video.setAttribute('aria-hidden', 'true');
        video.srcObject = new MediaStream([previewShare]);
        preview.media.prepend(video);
        previewVideo = video;
        video.play()?.catch(() => {
          if (previewVideo !== video) return;
          previewVideoFailed = true;
          syncPreview();
        });
      } catch {
        previewVideoFailed = true;
      }
    } else if (!active) detachPreview();
    preview.placeholder.hidden = Boolean(previewVideo);
    if (!previewVideo) preview.placeholder.textContent = previewVideoFailed ?
      localized('Pratinjau lokal tidak tersedia.', 'Local preview unavailable.') :
      localized('Berbagi layar sedang terjeda.', 'Screen sharing is paused.');
  };
  const positionPreview = (x, y, width) => {
    const gap = 8;
    const bounds = document.documentElement;
    const w = bounds.clientWidth || window.innerWidth;
    const h = bounds.clientHeight || window.innerHeight;
    const limit = Math.max(1, w - gap * 2);
    width = Math.min(limit, Math.max(Math.min(210, limit), Math.min(560, width)));
    const panel = preview.panel;
    panel.style.width = width + 'px';
    const height = panel.getBoundingClientRect().height;
    x = Math.max(gap, Math.min(x, w - width - gap));
    y = Math.max(gap, Math.min(y, h - height - gap));
    Object.assign(panel.style, {left: x + 'px', top: y + 'px', right: 'auto', bottom: 'auto'});
    previewPosition = {x, y, width};
  };
  const previewBounds = () => previewPosition || (() => {
    const rect = preview.panel.getBoundingClientRect();
    return {x: rect.left, y: rect.top, width: rect.width};
  })();
  const clampPreview = () => {
    const {x, y, width} = previewBounds();
    positionPreview(x, y, width);
  };
  if (preview.panel) {
    preview.toggle.addEventListener('click', () => {
      if (previewOpen) return closePreview(true);
      if (preview.entry.hidden || !previewShare) return;
      previewVideoFailed = false;
      previewOpen = true;
      preview.panel.hidden = false;
      preview.toggle.setAttribute('aria-expanded', 'true');
      syncPreview();
      clampPreview();
      preview.hide.focus({preventScroll: true});
    });
    preview.hide.addEventListener('click', () => closePreview(true));
    preview.panel.addEventListener('keydown', event => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      closePreview(true);
    });
    window.addEventListener('resize', () => {
      if (previewOpen) clampPreview();
    });
    for (const [handle, moving] of [[preview.move, true], [preview.resize, false]]) {
      handle.addEventListener('pointerdown', event => {
        if (event.button !== 0 || previewGesture) return;
        event.preventDefault();
        handle.focus({preventScroll: true});
        const {x, y, width} = previewBounds();
        previewGesture = {id: event.pointerId, handle, x, y, width, startX: event.clientX, startY: event.clientY};
        handle.setPointerCapture?.(event.pointerId);
      });
      handle.addEventListener('pointermove', event => {
        const g = previewGesture;
        if (!g || g.id !== event.pointerId || g.handle !== handle) return;
        const dx = event.clientX - g.startX, dy = event.clientY - g.startY;
        positionPreview(g.x + (moving ? dx : 0), g.y + (moving ? dy : 0), g.width + (moving ? 0 : dx));
      });
      for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) handle.addEventListener(type, event => {
        if (previewGesture?.id === event.pointerId) previewGesture = null;
      });
    }
    preview.move.addEventListener('keydown', event => {
      const delta = {ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16]}[event.key];
      if (!delta) return;
      event.preventDefault();
      const {x, y, width} = previewBounds();
      positionPreview(x + delta[0], y + delta[1], width);
    });
    for (const [button, amount] of [[preview.shrink, -40], [preview.grow, 40]]) button.addEventListener('click', () => {
      const {x, y, width} = previewBounds();
      positionPreview(x, y, width + amount);
    });
  }
  const moderation = {
    menu: lookup('media-menu'), name: lookup('media-name'), mic: lookup('media-microphone'),
    camera: lookup('media-camera'), close: lookup('media-close'), feedback: lookup('media-feedback'),
    dialogFeedback: lookup('media-dialog-feedback'),
  };
  let moderationUrl;
  if (root.dataset.moderateMedia && moderation.menu?.showModal && moderation.mic && moderation.camera) {
    try {
      const url = new URL(root.dataset.moderateMedia, location.href);
      if (url.origin === location.origin && /^\/scanmeet\/rooms\/[^/]+\/moderate-media$/.test(url.pathname) &&
          !url.search && !url.hash) moderationUrl = url.pathname;
    } catch { /* Misconfigured feature: expose no controls. */ }
  }
  let moderationTarget, moderationOpener, moderationRequest;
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
  let joined = false;
  let pending = false;
  let leftPage = false;
  const elements = new Map();
  const localVideo = new Map();
  const tiles = new Map();
  let participants = new Set();
  let visibleParticipants = new Set();
  let focusedShare = null;
  let page = 0;
  let pageCount = 1;
  let pageSize = 0;
  let pageAnchor = null;
  let queuedRoom;
  const desktop = window.matchMedia?.('(min-width: 64rem)');
  const tablet = window.matchMedia?.('(min-width: 48rem)');
  const visible = (live) => {
    controls.join.hidden = live;
    const screenCapture = canShareScreen();
    if (shareUnavailable) shareUnavailable.hidden = !live || !controls.share || screenCapture;
    if (controls.sound) controls.sound.hidden = !live || room?.canPlaybackAudio !== false;
    for (const key of ['leave', 'camera', 'mic', 'share']) {
      if (controls[key]) controls[key].hidden = !live ||
        (key === 'share' && !screenCapture);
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
    const record = elements.get(track);
    if (!record) return;
    elements.delete(track);
    track.detach(record.element);
    record.element.remove();
  };
  const isShare = (publication) => publication.source === (sdk.Track.Source?.ScreenShare || 'screen_share');
  const isCamera = (publication) => !publication.source || publication.source === (sdk.Track.Source?.Camera || 'camera');
  const wanted = (publication, participant) => participants.has(participant) &&
    (publication.kind === sdk.Track.Kind.Audio || (!controls.audioOnly.checked &&
      publication.kind === sdk.Track.Kind.Video && (isShare(publication)
        ? focusedShare?.publication === publication
        : isCamera(publication) && (speaker === participant || visibleParticipants.has(participant)))));
  const destination = (publication, participant) => {
    if (!wanted(publication, participant)) return null;
    if (publication.kind === sdk.Track.Kind.Audio) return gallery.audio || root;
    if (publication.isMuted === true) return null;
    if (isShare(publication)) return gallery.share || tracks;
    return speaker === participant ? view.speakerMedia : tiles.get(participant)?.tile;
  };
  const attach = (track, publication, participant) => {
    const place = destination(publication, participant);
    if (!place) { remove(track); return; }
    const previous = elements.get(track);
    if (previous) {
      if (previous.element.parentNode !== place) place.append(previous.element);
      return;
    }
    const element = track.attach();
    element.autoplay = true;
    if (track.kind === sdk.Track.Kind.Video) {
      element.playsInline = true;
      element.setAttribute('aria-hidden', 'true');
    }
    if (participant === room.localParticipant) element.muted = true;
    place.prepend(element);
    elements.set(track, {element, publication, participant});
  };
  const labelFor = (participant) => {
    if (participant === room?.localParticipant) return localized('Anda', 'You');
    // The LiveKit display name is not HTML and the opaque identity is not a name.
    return (typeof participant.name === 'string' && participant.name.trim().slice(0, 100)) ||
      localized('Peserta', 'Participant');
  };
  const canModerate = (participant) => Boolean(moderationUrl && joined && participants.has(participant) &&
    participant !== room?.localParticipant && typeof participant.identity === 'string' && participant.identity);
  const publishing = (participant, source, kind) => [...(participant?.trackPublications?.values() || [])]
    .some((publication) => publication.source === source && publication.kind === kind && publication.isMuted !== true);
  const refreshModeration = () => {
    if (!moderation.menu?.open) return;
    const busy = Boolean(moderationRequest) || !canModerate(moderationTarget);
    moderation.mic.disabled = busy || !publishing(moderationTarget, sdk.Track.Source?.Microphone || 'microphone', sdk.Track.Kind.Audio);
    moderation.camera.disabled = busy || !publishing(moderationTarget, sdk.Track.Source?.Camera || 'camera', sdk.Track.Kind.Video);
  };
  const showModeration = (participant, opener) => {
    if (!canModerate(participant) || moderation.menu.open) return;
    moderationTarget = participant;
    moderationOpener = opener;
    if (moderation.name) moderation.name.textContent = labelFor(participant);
    if (moderation.feedback) moderation.feedback.textContent = '';
    if (moderation.dialogFeedback) moderation.dialogFeedback.textContent = '';
    moderation.menu.showModal();
    refreshModeration();
  };
  async function moderateMedia(action, button) {
    if (button.disabled || moderationRequest || !canModerate(moderationTarget)) return;
    const candidate = room;
    const target = moderationTarget;
    const request = new AbortController();
    moderationRequest = request;
    refreshModeration();
    if (moderation.dialogFeedback) moderation.dialogFeedback.textContent = localized('Mengirim permintaan…', 'Sending request…');
    let message, succeeded = false;
    try {
      const response = await fetch(moderationUrl, {
        credentials: 'same-origin', method: 'POST', cache: 'no-store', redirect: 'error', signal: request.signal,
        headers: {'X-CSRF-Token': lookup('call-csrf').value, 'Content-Type': 'application/json', 'Accept': 'application/json'},
        body: JSON.stringify({identity: target.identity, action}),
      });
      if (response.ok) {
        const reply = await response.json();
        if (reply.status === 'already_off') {
          succeeded = true;
          message = localized('Media itu sudah berhenti atau tidak sedang dikirim.', 'That media is already off or is no longer being published.');
        } else if (reply.status === 'muted') {
          succeeded = true;
          message = action === 'mute_microphone' ? localized('Mikrofon peserta dibisukan.', 'The participant microphone was muted.') :
            localized('Kiriman video peserta dihentikan.', 'The participant video publication was stopped.');
        }
      } else if ([403,404].includes(response.status)) {
        message = localized('Kontrol media ini tidak tersedia untuk Anda.', 'This media control is not available to you.');
      } else if (response.status === 409) {
        message = localized('Rapat sudah tidak aktif.', 'The meeting is no longer active.');
      } else if (response.status === 429) {
        message = localized('Tunggu sebentar sebelum mencoba lagi.', 'Wait a moment before trying again.');
      }
    } catch { /* Report failure unless this call was already left. */ }
    if (moderationRequest !== request || room !== candidate) return;
    moderationRequest = null;
    message ||= localized('Media peserta belum dapat dihentikan. Coba lagi.', 'Could not stop participant media. Try again.');
    if (moderation.menu.open && moderationTarget === target) {
      if (succeeded) moderation.menu.close();
      else if (moderation.dialogFeedback) moderation.dialogFeedback.textContent = message;
    }
    if (!moderation.menu.open && moderation.feedback) moderation.feedback.textContent = message;
    refreshModeration();
  }
  const rebuildPage = (onPage) => {
    for (const [participant, tile] of tiles) {
      if (!onPage.includes(participant)) { tile.tile.remove(); tiles.delete(participant); }
    }
    onPage.forEach((participant, index) => {
      let row = tiles.get(participant);
      if (!row) {
        const tile = document.createElement('li');
        tile.className = 'sm-room-tile';
        const mark = document.createElement('span');
        mark.className = 'sm-room-tile-mark';
        mark.setAttribute('aria-hidden', 'true');
        const name = document.createElement('span');
        name.className = 'sm-room-tile-name';
        name.dir = 'auto';
        tile.append(mark, name);
        row = {tile, name, mark};
        if (view.mode) {
          const pin = document.createElement('button');
          pin.type = 'button';
          pin.className = 'sm-room-tile-menu sm-room-tile-pin';
          pin.textContent = '⌖';
          pin.addEventListener('click', () => {
            const next = pinned === participant ? null : participant;
            setPin(next);
            if (next) view.unpin?.focus();
          });
          tile.append(pin);
          row.pin = pin;
        }
        if (canModerate(participant)) {
          const menu = document.createElement('button');
          menu.type = 'button';
          menu.className = 'sm-room-tile-menu';
          menu.textContent = '⋯';
          menu.setAttribute('aria-haspopup', 'dialog');
          if (moderation.menu.id) menu.setAttribute('aria-controls', moderation.menu.id);
          menu.addEventListener('click', () => showModeration(participant, menu));
          tile.append(menu);
          row.menu = menu;
        }
        tiles.set(participant, row);
      }
      const label = labelFor(participant);
      if (row.name.textContent !== label) row.name.textContent = label;
      if (row.name.title !== label) row.name.title = label;
      if (row.pin) {
        const active = pinned === participant;
        const pinLabel = (active ? localized('Lepas sematan ', 'Unpin ') : localized('Sematkan ', 'Pin ')) + label;
        row.pin.setAttribute('aria-label', pinLabel);
        row.pin.setAttribute('aria-pressed', String(active));
        row.pin.title = pinLabel;
        row.pin.hidden = controls.audioOnly.checked;
      }
      if (row.menu) {
        const controlLabel = localized('Kontrol media untuk ', 'Media controls for ') + label;
        if (row.menu.title !== controlLabel) row.menu.title = controlLabel;
        if (row.menu.getAttribute('aria-label') !== controlLabel) row.menu.setAttribute('aria-label', controlLabel);
      }
      const initial = Array.from(label)[0]?.toLocaleUpperCase() || '?';
      if (row.mark.textContent !== initial) row.mark.textContent = initial;
      if (tracks.children[index] !== row.tile) tracks.insertBefore(row.tile, tracks.children[index] || null);
    });
    tracks.hidden = !onPage.length;
    tracks.dataset.cols = String(Math.min(Math.ceil(Math.sqrt(onPage.length)) || 1, root.dataset.floating === 'true' ? 2 : desktop?.matches ? 4 : tablet?.matches ? 3 : 2));
    if (gallery.empty) gallery.empty.hidden = !!onPage.length;
  };
  const refreshSubscriptions = () => {
    if (!room || !joined) return;
    const remotes = [...room.remoteParticipants.values()];
    // Keep existing join order. SDK map iteration is only used to discover arrivals.
    const present = new Set([room.localParticipant, ...remotes]);
    const ordered = [...participants].filter((participant) => present.has(participant));
    const carried = new Set(ordered);
    present.forEach((participant) => { if (!carried.has(participant)) ordered.push(participant); });
    const oldFirst = pageAnchor;
    const newSize = root.dataset.floating === 'true' ? 4 : desktop?.matches ? 16 : tablet?.matches ? 9 : 4;
    if (pageSize && pageSize !== newSize && ordered.includes(oldFirst)) page = Math.floor(ordered.indexOf(oldFirst) / newSize);
    pageSize = newSize;
    pageCount = Math.max(1, Math.ceil(ordered.length / pageSize));
    page = Math.min(Math.max(0, page), pageCount - 1);
    const onPage = ordered.slice(page * pageSize, (page + 1) * pageSize);
    pageAnchor = onPage[0];
    participants = new Set(ordered);
    const remotePublications = remotes.flatMap((participant) =>
      [...participant.trackPublications.values()].map((publication) => ({publication, participant})));
    const localPublications = [...localVideo.values()].map((publication) => ({publication, participant: room.localParticipant}));
    const shares = [...localPublications, ...remotePublications].filter(({publication}) =>
      isShare(publication) && publication.kind === sdk.Track.Kind.Video && publication.isMuted !== true);
    // Keep a currently focused share through page switches and competing shares.
    focusedShare = controls.audioOnly.checked || mode === 'gallery' ? null :
      (shares.find(({publication}) => publication === focusedShare?.publication) || shares[0] || null);
    if (pinned && !present.has(pinned)) {
      pinned = null;
      if (view.status) view.status.textContent = localized('Peserta yang disematkan telah keluar.', 'The pinned participant left.');
    }
    const audioOnly = controls.audioOnly.checked;
    if ((expanded || fullscreenActive()) && (!focusedShare?.publication?.track || focusedShare.publication !== cleanSource)) {
      // Never substitute a different presenter while the native target is
      // still the visible capture surface. Its normal layout can recover after exit.
      if (fullscreenActive()) focusedShare = null;
      closeExpanded();
    }
    const shareOnly = !audioOnly && (mode === 'share' || expanded || fullscreenActive());
    const split = !audioOnly && mode === 'split' && !shareOnly;
    const showGallery = !shareOnly && !split;
    speaker = !audioOnly && !shareOnly ? pinned || (split ?
      room.activeSpeakers?.find(p => present.has(p) && p !== room.localParticipant) ||
      focusedShare?.participant ||
      remotePublications.find(({publication}) => isCamera(publication) && publication.isMuted !== true)?.participant ||
      room.localParticipant : null) : null;
    visibleParticipants = new Set(showGallery ? onPage : []);
    if (speaker && !visibleParticipants.has(speaker) && visibleParticipants.size >= pageSize) {
      // The pin gets a camera slot; the displaced tile still has its name and audio.
      visibleParticipants.delete(onPage.at(-1));
    }
    if (view.root) view.root.dataset.layout = split ? 'split' : shareOnly ? 'share' : 'gallery';
    if (view.tools) view.tools.hidden = false;
    if (view.noShare) view.noShare.hidden = !shareOnly || Boolean(focusedShare);
    if (view.unpin) view.unpin.hidden = !pinned;
    if (view.speaker) view.speaker.hidden = !speaker;
    if (view.speakerCaption && speaker) view.speakerCaption.textContent = (pinned
      ? localized('Disematkan: ', 'Pinned: ') : localized('Pembicara: ', 'Speaker: ')) + labelFor(speaker);
    rebuildPage(showGallery ? onPage : []);
    if (gallery.empty) gallery.empty.hidden = !showGallery || !!onPage.length;
    if (gallery.focus) gallery.focus.hidden = !focusedShare;
    if (gallery.caption && focusedShare) gallery.caption.textContent =
      localized('Layar dibagikan oleh ', 'Screen shared by ') + labelFor(focusedShare.participant);
    if (gallery.nav) gallery.nav.hidden = !showGallery || !onPage.length;
    if (gallery.prev) gallery.prev.disabled = page === 0;
    if (gallery.next) gallery.next.disabled = page === pageCount - 1;
    if (gallery.count) {
      const range = (page * pageSize + 1) + '–' + (page * pageSize + onPage.length);
      const count = localized('Halaman ', 'Page ') + (page + 1) + '/' + pageCount + ' · ' + range +
        localized(' dari ', ' of ') + ordered.length;
      if (gallery.count.textContent !== count) gallery.count.textContent = count;
    }
    const all = [...remotePublications, ...localPublications];
    const currentPublications = new Set(all.map(({publication}) => publication));
    for (const [track, {publication, participant}] of elements) {
      if (!currentPublications.has(publication) || !destination(publication, participant)) remove(track);
    }
    // Unsubscribe from the departing page before requesting the newly visible cameras.
    for (const next of [false, true]) {
      for (const {publication, participant} of remotePublications) {
        if (wanted(publication, participant) === next && publication.isDesired !== next) publication.setSubscribed?.(next);
      }
    }
    for (const {publication, participant} of all) {
      if (publication.track && destination(publication, participant)) attach(publication.track, publication, participant);
    }
    syncFullscreen();
    syncPreview();
    refreshModeration();
  };
  const queueGallery = (candidate) => {
    if (!joined || room !== candidate || queuedRoom === candidate) return;
    queuedRoom = candidate;
    queueMicrotask(() => {
      if (queuedRoom === candidate) queuedRoom = null;
      if (room === candidate && joined) refreshSubscriptions();
    });
  };
  const reset = () => {
    for (const track of elements.keys()) remove(track);
    localVideo.clear();
    tiles.clear();
    tracks.replaceChildren();
    tracks.hidden = true;
    participants.clear();
    visibleParticipants.clear();
    focusedShare = pinned = speaker = null;
    closeExpanded();
    mode = 'auto';
    if (view.mode) view.mode.value = mode;
    if (view.fit) view.fit.value = 'contain';
    if (view.root) delete view.root.dataset.fit;
    if (view.tools) view.tools.hidden = true;
    if (view.fullscreen) view.fullscreen.hidden = true;
    if (view.speaker) view.speaker.hidden = true;
    if (view.noShare) view.noShare.hidden = true;
    if (view.status) view.status.textContent = '';
    page = pageSize = 0;
    pageAnchor = null;
    pageCount = 1;
    joined = false;
    previewReconnecting = false;
    syncPreview();
    moderationRequest?.abort();
    moderationRequest = null;
    moderationTarget = null;
    moderationOpener = null;
    if (moderation.menu?.open) moderation.menu.close();
    if (moderation.feedback) moderation.feedback.textContent = '';
    if (gallery.focus) gallery.focus.hidden = true;
    if (gallery.empty) gallery.empty.hidden = false;
    if (gallery.nav) gallery.nav.hidden = true;
    room = null;
    visible(false);
    effects?.stopPreview();
    syncButtons();
  };

  // Machine-readable, local-only states for support checks. Never include
  // vendor errors, URLs, tickets, identities, or media data.
  const connectionPhase = value => { root.dataset.smConnectionPhase = value; };

  const join = async () => {
    if (pending || room || leftPage) return;
    pending = true;
    controls.join.disabled = true;
    window.dispatchEvent(new Event('scanmeet:release-preview'));
    put('Menghubungkan ke rapat…', 'Connecting to the meeting…');
    let candidate;
    let step = 'sdk';
    connectionPhase('loading-sdk');
    try {
      sdk = await loadSdk();
      if (leftPage) return;
      if (typeof sdk.isBrowserSupported === 'function' && !sdk.isBrowserSupported()) {
        connectionPhase('unsupported');
        put('Browser ini belum mendukung panggilan ScanMeet. Coba buka tautan di browser lain yang sudah diperbarui.',
          'This browser cannot make ScanMeet calls. Open the meeting link in a different, up-to-date browser.');
        return;
      }
      step = 'ticket';
      connectionPhase('requesting-ticket');
      const response = await fetch(root.dataset.ticket, {
        credentials: 'same-origin', method: 'POST', cache: 'no-store', redirect: 'error',
        headers: {'X-CSRF-Token': lookup('call-csrf').value, 'Accept': 'application/json'},
      });
      if (!response.ok) throw Error('Admission unavailable');
      const grant = await response.json();
      if (leftPage) return;
      candidate = new sdk.Room({adaptiveStream: true, dynacast: true});
      room = candidate;
      for (const event of ['ParticipantConnected', 'ParticipantDisconnected', 'ParticipantNameChanged',
        'TrackPublished', 'TrackUnpublished', 'TrackMuted', 'TrackUnmuted', 'TrackStreamStateChanged']) {
        if (sdk.RoomEvent[event]) candidate.on(sdk.RoomEvent[event], () => queueGallery(candidate));
      }
      if (sdk.RoomEvent.ActiveSpeakersChanged) candidate.on(sdk.RoomEvent.ActiveSpeakersChanged, () => {
        if (mode === 'split' && !pinned && !expanded && !fullscreenActive() && !controls.audioOnly.checked) {
          queueGallery(candidate);
        }
      });
      candidate.on(sdk.RoomEvent.AudioPlaybackStatusChanged, () => {
        if (room === candidate && controls.sound) controls.sound.hidden = candidate.canPlaybackAudio !== false;
      });
      candidate.on(sdk.RoomEvent.TrackSubscribed, (track, publication, participant) => {
        if (room === candidate && joined) attach(track, publication, participant);
      });
      candidate.on(sdk.RoomEvent.TrackUnsubscribed, (track) => {
        if (room === candidate) remove(track);
      });
      candidate.on(sdk.RoomEvent.LocalTrackPublished, (publication) => {
        if (room !== candidate) return;
        if (publication.kind === sdk.Track.Kind.Video) localVideo.set(publication.trackSid, publication);
        queueGallery(candidate);
        syncButtons();
      });
      candidate.on(sdk.RoomEvent.LocalTrackUnpublished, (publication) => {
        if (room !== candidate) return;
        const track = localVideo.get(publication.trackSid)?.track;
        if (track) {
          remove(track);
        }
        localVideo.delete(publication.trackSid);
        queueGallery(candidate);
        syncButtons();
      });
      if (sdk.RoomEvent.SignalConnected) candidate.on(sdk.RoomEvent.SignalConnected, () => {
        if (leftPage || room !== candidate || !pending || joined) return;
        step = 'media';
        connectionPhase('negotiating-media');
      });
      candidate.on(sdk.RoomEvent.Reconnecting, () => {
        if (room !== candidate) return;
        previewReconnecting = true;
        connectionPhase('reconnecting');
        syncPreview();
        put('Koneksi terputus. Menyambungkan ulang…', 'Connection lost. Reconnecting…');
      });
      candidate.on(sdk.RoomEvent.Reconnected, () => {
        if (room !== candidate) return;
        previewReconnecting = false;
        connectionPhase('connected');
        refreshSubscriptions();
        put('Tersambung kembali.', 'Reconnected.');
      });
      candidate.on(sdk.RoomEvent.Disconnected, () => {
        if (room !== candidate) return;
        if (joined && !leftPage) connectionPhase('disconnected');
        reset();
        if (!leftPage) put('Video terputus. Masuk lagi bila rapat masih berjalan.',
          'Video disconnected. Rejoin if the meeting is still open.');
      });
      step = 'signal';
      connectionPhase('signaling');
      await candidate.connect(grant.url, grant.token, {autoSubscribe:false});
      if (leftPage || room !== candidate) {
        await candidate.disconnect();
        return;
      }
      joined = true;
      connectionPhase('connected');
      refreshSubscriptions();
      visible(true);
      put('Tersambung. Kamera dan mikrofon mati.', 'Connected. Camera and microphone are off.');
    } catch {
      if (candidate) await candidate.disconnect().catch(() => {});
      if (room === candidate || !room) reset();
      if (!leftPage) {
        connectionPhase('failed-' + step);
        put('Belum tersambung. Coba masuk lagi.', 'Unable to connect. Try joining again.');
      }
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
      if (method === 'setScreenShareEnabled' && !participant[enabled] && !canShareScreen()) {
        visible(true);
        return;
      }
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
  moderation.close?.addEventListener('click', () => moderation.menu.close());
  moderation.menu?.addEventListener('close', () => {
    if (moderation.menu.open) return;
    if (moderationOpener?.isConnected) moderationOpener.focus();
    moderationTarget = null;
    moderationOpener = null;
  });
  moderation.mic?.addEventListener('click', () => moderateMedia('mute_microphone', moderation.mic));
  moderation.camera?.addEventListener('click', () => moderateMedia('stop_camera', moderation.camera));
  function setPin(participant) {
    if (participant && !participants.has(participant)) return;
    pinned = participant;
    if (view.status) view.status.textContent = participant ?
      localized('Disematkan hanya di tampilan Anda.', 'Pinned only in your view.') :
      localized('Sematan dilepas.', 'Participant unpinned.');
    refreshSubscriptions();
  }
  view.unpin?.addEventListener('click', () => { setPin(null); view.mode?.focus(); });
  view.mode?.addEventListener('change', () => {
    if (!['auto', 'gallery', 'split', 'share'].includes(view.mode.value)) return;
    closeExpanded();
    mode = view.mode.value;
    refreshSubscriptions();
  });
  view.fit?.addEventListener('change', () => { view.root.dataset.fit = view.fit.value === 'cover' ? 'cover' : 'contain'; });
  view.fullscreen?.addEventListener('click', async () => {
    if (!joined || !hasMountedShare() || fullscreenPending) return;
    if (expanded || fullscreenActive()) { closeExpanded(); refreshSubscriptions(); return; }
    const candidate = room;
    const source = focusedShare.publication;
    cleanSource = source;
    fullscreenPending = true;
    try {
      if (!gallery.share.requestFullscreen) throw Error('Fullscreen unavailable');
      await gallery.share.requestFullscreen();
      if (fullscreenActive()) gallery.share.focus({preventScroll: true});
    } catch {
      if (joined && room === candidate && focusedShare?.publication === source && hasMountedShare()) openFallback();
    } finally {
      fullscreenPending = false;
      if (!joined || room !== candidate || focusedShare?.publication !== source || !hasMountedShare()) closeExpanded();
      refreshSubscriptions();
    }
  });
  const closeClean = () => { closeExpanded(); refreshSubscriptions(); };
  gallery.cleanClose?.addEventListener('click', closeClean);
  if (gallery.share) {
    document.addEventListener('fullscreenchange', () => {
      const active = fullscreenActive();
      if (nativeWasActive && !active) {
        cleanSource = null;
        restoreViewFocus();
      }
      nativeWasActive = active;
      refreshSubscriptions();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && (expanded || fullscreenActive())) {
        if (expanded) event.preventDefault();
        closeClean();
      } else if (expanded && event.key === 'Tab') {
        event.preventDefault();
        gallery.cleanClose?.focus({preventScroll: true});
      }
    });
    document.addEventListener('focusin', (event) => {
      if (expanded && !gallery.cleanShell.contains(event.target)) gallery.cleanClose?.focus({preventScroll: true});
    });
  }
  gallery.prev?.addEventListener('click', () => { if (page > 0) { page--; refreshSubscriptions(); } });
  gallery.next?.addEventListener('click', () => { if (page < pageCount - 1) { page++; refreshSubscriptions(); } });
  root.addEventListener('sg-scanmeet-window-change', () => queueGallery(room));
  for (const breakpoint of [desktop, tablet]) breakpoint?.addEventListener?.('change', () => queueGallery(room));
  const languageObserver = new MutationObserver(() => queueGallery(room));
  languageObserver.observe(document.documentElement, {attributes: true, attributeFilter: ['lang']});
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
