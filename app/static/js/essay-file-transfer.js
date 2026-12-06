(() => {
    'use strict';

    window.sgEssayTransferStatus = (node, state, message = '') => {
        node.dataset.state = state;
        node.querySelector('[data-file-message]').textContent = message;
    };
    const show = window.sgEssayTransferStatus;
    const tr = (id, en) => window.sgT(id, en);

    // Keep the native multipart submit and its post/redirect/get flash result.
    // Don't disable its submitter: photo_action is part of the request body.
    document.querySelectorAll('[data-photo-transfer]').forEach(form => {
        const status = form.querySelector('[data-file-status]');
        form.addEventListener('submit', event => {
            if (event.defaultPrevented || (form.dataset.photoQueueReady && event.submitter?.value !== "clear")) return;
            if (form.dataset.transferring) {
                event.preventDefault();
                return;
            }
            if (!['upload', 'replace'].includes(event.submitter?.value)) return;
            form.dataset.transferring = 'true';
            show(status, 'busy', tr('Mengunggah foto. Fotonya sedang antre, bukan bolos.',
                'Uploading photos. They’re lining up, not skipping class.'));
        });
        window.addEventListener('pageshow', () => {
            delete form.dataset.transferring;
            show(status, '');
        });
    });

    const form = document.getElementById('essay-package');
    if (!form || !window.fetch || !URL.createObjectURL) return;
    const button = form.querySelector('button[type=submit]');
    const status = form.querySelector('[data-file-status]');
    const native = form.querySelector('[data-native-download]');
    form.addEventListener('submit', async event => {
        if (event.submitter === native) {
            show(status, 'notice', tr('Lihat progres di pengelola unduhan browser.',
                'Check your browser’s download manager for progress.'));
            return;
        }
        event.preventDefault();
        if (button.disabled) return;
        button.disabled = true;
        native.hidden = true;
        show(status, 'busy', tr('Menyiapkan ZIP. Berkasnya lagi berbaris rapi.',
            'Preparing your ZIP. The files are lining up neatly.'));
        const url = new URL(form.action);
        url.search = new URLSearchParams(new FormData(form));
        url.searchParams.set('inline_transfer', '1');
        let objectUrl;
        let link;
        try {
            const response = await fetch(url, {redirect: 'error'});
            if (response.status === 413) {
                native.hidden = false;
                show(status, 'notice', tr('Paket besar. Gunakan unduhan browser agar tablet tidak terbebani.',
                    'Large package. Use the browser download to avoid loading it into tablet memory.'));
                return;
            }
            if (!response.ok || response.headers.get('content-type')?.split(';')[0] !== 'application/zip') {
                throw new Error('unexpected download response');
            }
            const blob = await response.blob();
            const expected = response.headers.get('content-length');
            if (!blob.size || (expected !== null && Number(expected) !== blob.size)) {
                throw new Error('incomplete ZIP');
            }
            const filename = /filename="?([a-zA-Z0-9_]+\.zip)"?/i
                .exec(response.headers.get('content-disposition') || '')?.[1] || 'ScanGrade.zip';
            objectUrl = URL.createObjectURL(blob);
            link = document.createElement('a');
            link.href = objectUrl;
            link.download = filename;
            link.hidden = true;
            form.append(link);
            link.click();
            show(status, 'success', tr('ZIP diterima browser. Cek folder Unduhan untuk hasilnya.',
                'Your browser received the ZIP. Check Downloads for the file.'));
        } catch {
            show(status, 'error', tr('ZIP gagal diunduh. Periksa koneksi atau masuk kembali, lalu coba lagi.',
                'Could not download the ZIP. Check your connection or sign in again, then retry.'));
        } finally {
            link?.remove();
            if (objectUrl) setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
            button.disabled = false;
        }
    });
})();
