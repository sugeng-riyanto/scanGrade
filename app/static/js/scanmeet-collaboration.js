(() => {
  const root = document.querySelector('[data-sm-collab]');
  if (!root) return;
  const get = (key) => root.querySelector('[data-sm-' + key + ']');
  const panes = [get('chat'), get('files')];
  const status = get('collab-status');
  const local = (id, en) => (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  const say = (id, en) => { status.textContent = local(id, en); };
  const headers = () => ({'X-CSRF-Token': get('collab-csrf').value, 'Accept': 'application/json'});
  const options = {credentials: 'same-origin', cache: 'no-store', redirect: 'error'};
  let reading = false;
  let writing = false;
  let available = true;
  let savedMessages = '';
  let savedFiles = '';

  const rowElement = (name, content) => {
    const item = document.createElement('li');
    const author = document.createElement('strong');
    author.textContent = name;
    item.append(author, content);
    return item;
  };

  function paint(model) {
    const messages = get('message-list');
    const ids = model.messages.map(row => row.id).join(',');
    if (ids !== savedMessages) {
      const bottom = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 45;
      const current = new Map([...messages.children].map(row => [row.dataset.id, row]));
      const wanted = new Set(model.messages.map(row => row.id));
      for (const [id, item] of current) {
        if (!wanted.has(id)) item.remove();
      }
      for (const row of model.messages) {
        if (current.has(row.id)) continue;
        const body = document.createElement('span');
        body.textContent = row.message;
        body.dir = 'auto';
        const item = rowElement(row.author_name, body);
        item.dataset.id = row.id;
        messages.append(item);
      }
      if (bottom) messages.scrollTop = messages.scrollHeight;
      savedMessages = ids;
    }
    get('empty-chat').hidden = model.messages.length > 0;
    const files = get('file-list');
    const fileIds = model.files.map(row => row.id).join(',');
    if (fileIds !== savedFiles) {
      files.replaceChildren(...model.files.flatMap((row) => {
        const download = new URL(row.url, window.location.href);
        if (download.origin !== window.location.origin || !download.pathname.startsWith(root.dataset.upload + '/')) return [];
        const link = document.createElement('a');
        link.href = download.href;
        link.textContent = row.filename;
        link.download = '';
        const size = document.createElement('span');
        size.textContent = local('Ukuran: ', 'Size: ') + Math.max(1, Math.round(row.size_bytes / 1024)) + ' KB';
        const entry = rowElement(row.author_name, link);
        entry.append(size);
        return [entry];
      }));
      savedFiles = fileIds;
    }
    get('empty-files').hidden = model.files.length > 0;
  }

  function closeAccess() {
    available = false;
    for (const pane of panes) pane.querySelectorAll('button, input, textarea').forEach(el => { el.disabled = true; });
    get('message-list').replaceChildren();
    get('file-list').replaceChildren();
    say('Ruang kolaborasi sudah ditutup atau akses Anda berubah.', 'Collaboration has ended or your access changed.');
  }

  async function refresh() {
    if (reading || !available || document.hidden || !panes.some(pane => pane.open)) return;
    reading = true;
    try {
      const result = await fetch(root.dataset.feed, {...options, headers: {Accept: 'application/json'}});
      if ([403, 404, 409].includes(result.status)) return closeAccess();
      if (!result.ok) throw Error('Feed unavailable');
      const model = await result.json();
      if (available) paint(model);
    } catch {
      if (!writing && available) say('Chat dan file belum dapat dimuat. Coba lagi sebentar.', 'Chat and files could not load. Retrying shortly.');
    } finally {
      reading = false;
    }
  }

  async function publish(form, url, body, additional, success, clear) {
    if (writing || !available) return;
    const button = form.querySelector('button[type="submit"]');
    writing = true;
    button.disabled = true;
    form.setAttribute('aria-busy', 'true');
    say('Sedang mengirim…', 'Sending…');
    try {
      const response = await fetch(url, {...options, method: 'POST', headers: {...headers(), ...additional}, body});
      if (response.ok) {
        clear();
        say(...success);
        refresh();
        return;
      }
      const {error} = await response.json().catch(() => ({}));
      if (error === 'room_closed' || response.status === 404) return closeAccess();
      if (response.status === 429) return say('Tunggu sebentar lalu ulangi.', 'Wait a moment and try again.');
      if (error === 'room_limit') return say('Ruang ini sudah mencapai batas berbagi.', 'This room has reached its sharing limit.');
      if (error === 'invalid_file' || error === 'file_size')
        return say('Unggahan ditolak. Pilih PDF, PNG, atau JPG hingga 4 MB.', 'Upload rejected. Use a PDF, PNG, or JPG up to 4 MB.');
      if (response.status === 403)
        return say('Aksi tidak diizinkan. Perbarui halaman bila Anda baru diberi akses.', 'This action is not allowed. Reload if your access just changed.');
      say('Belum terkirim. Silakan coba lagi.', 'Not sent. Please try again.');
    } catch {
      say('Pengiriman belum terkonfirmasi. Periksa daftar sebelum mencoba lagi.', 'Sending was not confirmed. Check the list before trying again.');
      refresh();
    } finally {
      writing = false;
      button.disabled = !available;
      form.removeAttribute('aria-busy');
    }
  }

  get('chat-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const field = get('chat-text');
    const message = field.value.trim();
    if (!message) return;
    const form = event.currentTarget;
    publish(form, root.dataset.message, JSON.stringify({message}), {'Content-Type':'application/json'},
      ['Pesan terkirim.', 'Message sent.'], () => { if (field.value.trim() === message) field.value = ''; });
  });

  const emojiPicker = get('emoji-picker');
  if (emojiPicker) {
    const field = get('chat-text');
    emojiPicker.hidden = false;
    emojiPicker.addEventListener('click', (event) => {
      const button = event.target.closest('button[data-sm-chat-emoji]');
      if (!button || !available || field.disabled) return;
      const emoji = button.textContent.trim();
      const start = field.selectionStart;
      const end = field.selectionEnd;
      if (field.value.length - (end - start) + emoji.length > field.maxLength) {
        say('Pesan sudah mencapai batas panjang.', 'Your message has reached its length limit.');
        field.focus();
        return;
      }
      field.setRangeText(emoji, start, end, 'end');
      field.dispatchEvent(new Event('input', {bubbles: true}));
      emojiPicker.open = false;
      field.focus();
    });
  }

  get('file-form')?.addEventListener('submit', (event) => {
    event.preventDefault();
    const field = get('file');
    const file = field.files[0];
    if (!file || file.size === 0 || file.size > Number(root.dataset.maxBytes) || !/\.(pdf|png|jpe?g)$/i.test(file.name))
      return say('Pilih PDF, PNG, atau JPG hingga 4 MB.', 'Choose a PDF, PNG, or JPG up to 4 MB.');
    publish(event.currentTarget, root.dataset.upload, file, {
      'Content-Type':'application/octet-stream', 'X-ScanMeet-File':encodeURIComponent(file.name),
    }, ['File tersedia untuk peserta.', 'File shared with participants.'], () => {
      if (field.files[0] === file) field.value = '';
    });
  });

  for (const name of ['chat', 'files']) {
    const pane = get(name);
    const shortcut = document.querySelector('[data-sm-toggle="' + name + '"]');
    shortcut?.addEventListener('click', () => {
      pane.open = !pane.open;
      if (pane.open) pane.querySelector('summary').focus();
    });
    pane.addEventListener('toggle', () => {
      shortcut?.setAttribute('aria-expanded', String(pane.open));
      refresh();
    });
  }
  document.addEventListener('visibilitychange', refresh);
  window.setInterval(refresh, 7000);
})();
