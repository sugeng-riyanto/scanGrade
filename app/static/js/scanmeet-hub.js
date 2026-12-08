(() => {
    'use strict';
    const hub = document.querySelector('[data-scanmeet-hub]');
    if (!hub) return;
    const create = hub.querySelector('#scanmeet-create');
    for (const opener of hub.querySelectorAll('[data-smh-open-create]')) {
        opener.addEventListener('click', () => {
            if (create) {
                create.open = true;
                requestAnimationFrame(() => create.querySelector('summary').focus({preventScroll: true}));
            }
        });
    }
    for (const invite of hub.querySelectorAll('[data-scanmeet-invite]')) {
        const note = invite.querySelector('[data-invite-note]');
        const output = invite.querySelector('[data-invite-text]');
        const copy = invite.querySelector('[data-invite-copy]');
        const share = invite.querySelector('[data-invite-share]');
        const status = invite.querySelector('[data-invite-status]');
        const label = (key) => invite.querySelector('[data-invite-label="' + key + '"]').textContent.trim();
        const url = new URL(invite.dataset.roomPath, window.location.origin);
        if (url.origin !== window.location.origin) continue;
        const update = () => {
            output.value = [
                label('greeting'),
                '',
                label('title') + ': ' + invite.dataset.roomTitle,
                label('date') + ': ' + invite.dataset.roomDate,
                label('time') + ': ' + invite.dataset.roomTime,
                label('code') + ': ' + invite.dataset.roomCode,
                label('link') + ': ' + url.href,
                ...(note.value.trim() ? [note.value.trim()] : []),
                '',
                label('policy'),
            ].join('\n');
            return output.value;
        };
        const fallback = () => {
            output.focus();
            output.select();
            status.textContent = label('fallback');
        };
        // The app's local language toggle changes these labels in place.
        const localeLabels = invite.querySelectorAll('[data-invite-label]');
        const localeObserver = new MutationObserver(() => { if (invite.open) update(); });
        for (const node of localeLabels) localeObserver.observe(node, {childList: true, characterData: true, subtree: true});
        invite.addEventListener('toggle', () => { if (invite.open) update(); });
        note.addEventListener('input', () => { status.textContent = ''; update(); });
        copy.addEventListener('click', async () => {
            const text = update();
            try {
                await navigator.clipboard.writeText(text);
                status.textContent = label('copied');
            } catch (_) {
                fallback();
            }
        });
        if (typeof navigator.share === 'function') {
            share.hidden = false;
            share.addEventListener('click', async () => {
                try {
                    await navigator.share({title: 'ScanMeet', text: update()});
                } catch (error) {
                    if (error.name !== 'AbortError') fallback();
                }
            });
        }
    }
})();