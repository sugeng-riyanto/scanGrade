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
    if (!form) return;
    const status = form.querySelector('[data-file-status]');
    // Use a native GET download on every device. Fetching and materialising
    // a Blob duplicates the entire archive in browser memory and can exhaust
    // tablets before the download starts. The server supplies Content-Length.
    form.addEventListener('submit', () => {
        show(status, 'notice', tr('ZIP dibuat di server. Lihat progres di pengelola unduhan browser.',
            'The server is preparing your ZIP. Check your browser’s download manager for progress.'));
    });
})();
