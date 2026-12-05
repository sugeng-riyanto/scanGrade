(() => {
    'use strict';
    const show = window.sgEssayTransferStatus;
    if (!window.fetch || !window.FormData || !window.AbortController || !window.URL?.createObjectURL || !show) return;
    const t = (id, en) => window.sgT ? window.sgT(id, en) : id;
    const defaultMaxBytes = 4 * 1024 * 1024;
    function headerOf(file) {
        const first = file.slice(0, 16);
        if (typeof first.arrayBuffer === 'function') return first.arrayBuffer();
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = reader.onabort = () => reject(new Error('Could not read file'));
            reader.readAsArrayBuffer(first);
        });
    }
    function photoType(bytes) {
        const begins = (offset, signature) => signature.every((byte, i) => bytes[offset + i] === byte);
        if (begins(0, [0xff, 0xd8, 0xff])) return ['image/jpeg', 'jpg', /\.jpe?g$/i];
        if (begins(0, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return ['image/png', 'png', /\.png$/i];
        if (begins(0, [0x52, 0x49, 0x46, 0x46]) && begins(8, [0x57, 0x45, 0x42, 0x50])
                && begins(12, [0x56, 0x50, 0x38]) && [0x20, 0x4c, 0x58].includes(bytes[15])) {
            return ['image/webp', 'webp', /\.webp$/i];
        }
        return null;
    }
    async function prepare(file, maxBytes) {
        if (!file.size) return {error: t('File foto kosong. Ambil ulang atau pilih dari galeri.',
            'The photo file is empty. Retake it or choose from your gallery.')};
        if (file.size > maxBytes) {
            const limit = Math.round(maxBytes / 1_000_000) + ' MB';
            return {error: t('Foto melebihi', 'The photo exceeds') + ' ' + limit + '. ' +
                t('Ambil ulang dengan resolusi lebih kecil atau pilih salinan yang lebih kecil.',
                  'Retake at a lower resolution or choose a smaller copy.')};
        }
        let detected;
        try { detected = photoType(new Uint8Array(await headerOf(file))); }
        catch { return {error: t('File foto tidak dapat dibaca. Coba ambil ulang atau pilih lagi.',
            'The photo file could not be read. Retake it or select it again.')}; }
        if (!detected) return {error: t('Format foto tidak didukung. Pilih file JPG, PNG, atau WebP. HEIC tidak didukung.',
            'Unsupported photo format. Choose a JPG, PNG, or WebP file. HEIC is not supported.')};
        const [type, extension, hasSuffix] = detected;
        if (file.type !== type || !hasSuffix.test(file.name)) {
            const name = hasSuffix.test(file.name) ? file.name :
                (file.name.replace(/\.[^.]*$/, '') || 'foto') + '.' + extension;
            file = new File([file], name, {type, lastModified: file.lastModified});
        }
        return {file};
    }
    const queues = [];
    const pending = () => queues.some(check => check());
    const confirmLeave = event => {
        if (!pending()) return;
        event.preventDefault();
        event.returnValue = '';
    };
    for (const form of document.querySelectorAll('[data-photo-queue]')) {
        const pickers = [...form.querySelectorAll('[data-photo-picker]')];
        const list = form.querySelector('[data-photo-pending]');
        const selection = form.querySelector('[data-photo-selection-status]');
        const badge = form.querySelector('[data-photo-saved]');
        const savedNumber = form.querySelector('[data-photo-saved-number]');
        const refresh = form.querySelector('[data-photo-refresh]');
        const status = form.querySelector('[data-file-status]');
        const upload = form.querySelector('[data-photo-stay], [name="photo_action"][value="upload"]:not([data-photo-next])');
        const next = form.querySelector('[data-photo-next]');
        const nextCard = next && document.getElementById(next.dataset.photoNext);
        if (nextCard?.matches('[data-pupil-card]') && form.closest('[data-pupil-card]') !== nextCard) {
            next.hidden = false;
        }
        const clear = form.querySelector('[name="photo_action"][value="clear"]');
        let saved = Number(form.dataset.savedCount);
        const configuredMaxBytes = Number(form.dataset.photoMaxBytes);
        const maxBytes = Number.isSafeInteger(configuredMaxBytes) && configuredMaxBytes > 0
            ? configuredMaxBytes : defaultMaxBytes;
        if (pickers.length !== 2 || !list || !status || !selection || !badge || !upload || !Number.isInteger(saved) || saved < 0 || saved > 6) continue;
        const pages = [];
        let busy = false, unknown = false, checking = 0;
        let pickQueue = Promise.resolve();
        queues.push(() => busy || checking > 0 || pages.length > 0);
        form.dataset.photoQueueReady = '1';
        function canReload() {
            return !pending() && form.dispatchEvent(new Event('essay-photo-before-reload', {
                bubbles: true, cancelable: true
            }));
        }
        if (refresh) refresh.addEventListener('click', () => {
            if (canReload()) window.location.reload();
            else show(status, 'success', t('Foto tersimpan. Selesaikan perubahan lain dulu.',
                'Photos saved. Finish your other changes first.'));
        });
        function render(note = '') {
            list.replaceChildren();
            pages.forEach((page, index) => {
                const li = document.createElement('li');
                const image = document.createElement('img');
                image.src = page.url; image.alt = ''; image.decoding = 'async';
                const caption = document.createElement('strong');
                caption.textContent = t('Halaman', 'Page') + ' ' + (saved + index + 1);
                const name = document.createElement('span');
                name.textContent = page.file.name;
                const remove = document.createElement('button');
                remove.type = 'button'; remove.disabled = busy;
                remove.textContent = t('Hapus foto ini', 'Remove this photo');
                remove.setAttribute('aria-label', remove.textContent + ' · ' + caption.textContent);
                remove.addEventListener('click', () => {
                    URL.revokeObjectURL(pages.splice(index, 1)[0].url);
                    render();
                    (list.querySelectorAll('button')[index] || pickers[0]).focus();
                });
                li.append(image, caption, name, remove);
                list.append(li);
            });
            list.hidden = !pages.length;
            const slots = Math.max(0, 6 - saved - pages.length);
            selection.textContent = [pages.length ? pages.length + ' ' + t('foto siap disimpan', 'photos ready to save') : '',
                checking ? t('Memeriksa file foto…', 'Checking photo files…') : (!pages.length && !note ? t('Belum ada foto baru.', 'No new photos yet.') : ''),
                slots + ' ' + t('foto lagi bisa ditambahkan', 'more photos allowed'), note].filter(Boolean).join(' · ');
            for (const picker of pickers) picker.disabled = busy || unknown || slots === 0;
            upload.disabled = busy || unknown || checking > 0 || !pages.length;
            if (next) next.disabled = upload.disabled;
            if (clear) clear.disabled = busy || unknown || checking > 0;
            window.removeEventListener('beforeunload', confirmLeave);
            if (pending()) window.addEventListener('beforeunload', confirmLeave);
        }
        for (const picker of pickers) picker.addEventListener('change', () => {
            const files = [...picker.files];
            picker.value = '';
            if (busy || unknown || !files.length) return;
            checking += 1;
            render();
            pickQueue = pickQueue.then(async () => {
                const reasons = [];
                try {
                    if (files.length > 12) reasons.push(t('Pilih foto dalam kelompok lebih kecil.',
                        'Choose photos in smaller groups.'));
                    for (const file of files.slice(0, 12)) {
                        if (saved + pages.length >= 6) {
                            reasons.push(t('Batas 6 halaman tercapai.', 'Six-page limit reached.'));
                            break;
                        }
                        const label = (file.name || t('Foto', 'Photo')).slice(0, 100);
                        try {
                            const result = await prepare(file, maxBytes);
                            if (result.error) reasons.push(label + ': ' + result.error);
                            else pages.push({file: result.file, url: URL.createObjectURL(result.file)});
                        } catch {
                            reasons.push(label + ': ' + t('Foto tidak dapat disiapkan. Pilih ulang dari kamera atau galeri.',
                                'The photo could not be prepared. Select it again from camera or gallery.'));
                        }
                    }
                } finally {
                    checking -= 1;
                    render(reasons.join(' · '));
                }
            });
        });
        form.addEventListener('submit', async event => {
            if (event.defaultPrevented || event.submitter?.value === 'clear') return;
            event.preventDefault();
            if (busy || unknown || checking || !pages.length) return;
            const body = new FormData(form);
            body.delete('photos');
            body.set('photo_action', 'upload');
            pages.forEach(({file}) => body.append('photos', file, file.name));
            const count = pages.length;
            busy = true; render();
            show(status, 'busy', t('Mengunggah halaman jawaban…', 'Uploading answer pages…'));
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 120000);
            let reload = false;
            const advance = nextCard && event.submitter === next;
            try {
                const res = await fetch(form.action, {method: 'POST', body, headers: {Accept: 'application/json'},
                    credentials: 'same-origin', redirect: 'error', signal: controller.signal});
                const data = await res.json().catch(() => null);
                if (res.ok && data?.saved === count && Number.isInteger(data.total) && data.total >= count && data.total <= 6) {
                    saved = data.total;
                    for (const {url} of pages.splice(0)) URL.revokeObjectURL(url);
                    form.dataset.savedCount = String(saved);
                    if (savedNumber) savedNumber.textContent = String(saved);
                    else badge.textContent = saved + ' / 6 ' + t('tersimpan','saved');
                    show(status, 'success', t('Foto tersimpan.', 'Photos saved.'));
                    reload = true;
                } else if (data?.error && res.status === 409) {
                    unknown = true;
                    show(status, 'error', t('Unggahan ini belum tersimpan karena daftar berubah. Periksa daftar setelah muat ulang.',
                        'This upload was not saved because the list changed. Reload to check the list.'));
                } else if (data?.error && [400, 413, 422].includes(res.status)) {
                    show(status, 'error', data.error);
                } else throw new Error('Unconfirmed upload');
            } catch {
                unknown = true;
                show(status, 'error', t('Status belum pasti. Muat ulang dan periksa foto tersimpan sebelum mencoba lagi.', 'Status is uncertain. Reload and check saved photos before trying again.'));
            } finally {
                clearTimeout(timer);
                busy = false; render();
            }
            if (!reload) return;
            if (!canReload()) {
                if (refresh) refresh.hidden = false;
                show(status, 'success', t('Foto tersimpan. Selesaikan perubahan lain, lalu muat ulang untuk melihat atau mengelola foto baru.',
                    'Photos saved. Finish other edits, then reload to view or manage the new photos.'));
                return;
            }
            if (advance) history.replaceState(history.state, '', '#' + nextCard.id);
            window.location.reload();
        });
        render();
    }
})();