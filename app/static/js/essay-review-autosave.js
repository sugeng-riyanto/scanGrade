/* Save marks independently for each pupil, with one request in flight per form. */
(() => {
    'use strict';
    const guards = [];
    document.querySelectorAll('[data-essay-mark]').forEach(form => {
        const status = form.querySelector('[data-essay-save-status]');
        const retry = form.querySelector('[data-essay-retry]');
        let queued, inFlight, revision = 0, dirty = false, markDirty = false, finalizing = false, blocked = false;
        const automatic = form.hasAttribute('data-autosave');
        const show = (key, showRetry = false) => {
            status.textContent = form.dataset[key];
            retry.hidden = !showRetry;
            form.dispatchEvent(new Event('essay-save-status', {bubbles: true}));
        };
        const save = () => {
            if (!dirty || inFlight || finalizing || blocked || !automatic) return;
            const photos = [...form.elements].filter(field => field.name === 'photo_ink' && !field.disabled);
            const inkOnly = photos.length > 0 && (!markDirty || !form.checkValidity());
            if (!inkOnly && !form.checkValidity()) { show('invalid'); return; }
            const included = photos.map(field => [field, field.value]);
            const stamp = revision;
            const body = new FormData(form);
            body.set('autosave', '1');
            if (inkOnly) body.set('ink_only', '1');
            show('saving');
            inFlight = (async () => {
                try {
                    const response = await fetch(form.action, {method: 'POST', body,
                        headers: {Accept: 'application/json'}});
                    if (response.status === 409) {
                        blocked = true;
                        show('conflict');
                        return;
                    }
                    if (!response.ok || response.redirected) throw new Error('Not saved');
                    const result = await response.json();
                    if (result.saved !== true || !result.revision) throw new Error('Not confirmed');
                    form.elements.revision.value = result.revision;
                    for (const [field, value] of included) {
                        if (field.value === value) field.disabled = true;
                    }
                    if (stamp === revision) {
                        if (!inkOnly) markDirty = false;
                        dirty = markDirty;
                        show(dirty ? 'invalid' : 'saved');
                    }
                } catch {
                    show('error', true);
                } finally {
                    inFlight = null;
                    if (stamp !== revision && dirty && !finalizing && !blocked) {
                        clearTimeout(queued);
                        queued = setTimeout(save, 400);
                    }
                }
            })();
        };
        const edit = event => {
            if (event.isComposing) return;
            dirty = true;
            if (event.type !== 'photo-ink-change') markDirty = true;
            revision += 1;
            clearTimeout(queued);
            if (blocked) return;
            show(automatic ? 'pending' : 'published');
            if (automatic) queued = setTimeout(save, 850);
        };
        form.addEventListener('photo-ink-change', edit);
        form.addEventListener('input', edit);
        form.addEventListener('change', edit);
        form.addEventListener('compositionend', edit);
        form.addEventListener('submit', event => {
            clearTimeout(queued);
            if (blocked) { event.preventDefault(); return; }
            if (!inFlight) { dirty = false; return; }
            event.preventDefault();
            if (finalizing) return;
            finalizing = true;
            inFlight.then(() => {
                finalizing = false;
                if (!blocked) form.requestSubmit(event.submitter || undefined);
            });
        });
        retry.addEventListener('click', save);
        form.addEventListener('focusout', event => {
            if (!form.contains(event.relatedTarget)) {
                clearTimeout(queued);
                queued = setTimeout(save, 100);
            }
        });
        window.addEventListener('online', save);
        guards.push({form, pending: () => dirty, saveNow: () => {
            clearTimeout(queued);
            if (!dirty) { show('clean'); return; }
            if (automatic) save();
            else if (form.dataset.packet !== '1') form.requestSubmit();
        }});
    });
    window.addEventListener('beforeunload', event => {
        if (!guards.some(guard => guard.pending())) return;
        event.preventDefault();
        event.returnValue = '';
    });
    document.addEventListener('essay-photo-before-reload', event => {
        if (guards.some(guard => guard.pending())) event.preventDefault();
    });
    // Avoid publishing the grade already in the database while a newer edit is pending.
    document.addEventListener('submit', event => {
        const publication = event.target.querySelector('[data-publish-grade]');
        if (!publication) return;
        const target = event.submitter?.value;
        const waiting = guards.filter(guard => guard.pending() &&
            (target === 'all' || guard.form.elements.submission_id.value === target));
        if (!waiting.length) return;
        event.preventDefault();
        window.alert(publication.dataset.publishGrade);
        waiting[0].form.querySelector('[name="score"], textarea')?.focus();
    });
    for (const form of document.querySelectorAll('[data-choose-photos]')) {
        const message = form.querySelector('[data-photo-selection-status]');
        const configuredMaxBytes = Number(form.dataset.photoMaxBytes);
        const maxBytes = Number.isSafeInteger(configuredMaxBytes) && configuredMaxBytes > 0
            ? configuredMaxBytes : 4 * 1024 * 1024;
        const files = () => [...form.querySelectorAll('input[type=file]')].flatMap(input => [...input.files]);
        form.addEventListener('change', () => {
            if (form.dataset.photoQueueReady) return;
            message.textContent = files().some(file => file.size > maxBytes)
                ? form.dataset.tooLarge : files().map(file => file.name).join(', ');
        });
        form.addEventListener('submit', event => {
            if (form.dataset.photoQueueReady) return;
            if (event.submitter?.value === 'clear') return;
            const uploads = files();
            if (!uploads.length || uploads.some(file => file.size > maxBytes)) {
                event.preventDefault();
                message.textContent = uploads.length ? form.dataset.tooLarge : form.dataset.missing;
                form.querySelector('input[type=file]').focus();
            }
        });
    }

    for (const button of document.querySelectorAll('[data-use-ai]')) {
        button.addEventListener('click', () => {
            const form = button.form;
            const values = JSON.parse(button.dataset.aiFields);
            if (button.dataset.score !== undefined) values.score = button.dataset.score;
            const changes = Object.entries(values).filter(([name, value]) => value !== '' &&
                form.elements.namedItem(name) && form.elements.namedItem(name).value !== String(value));
            if (changes.some(([name]) => form.elements.namedItem(name).value !== '') &&
                !window.confirm(button.dataset.overwrite)) return;
            for (const [name, value] of changes) form.elements.namedItem(name).value = value;
            if (changes.length) form.dispatchEvent(new Event('change', {bubbles: true}));
        });
    }

    const navigation = document.querySelector('[data-pupil-navigation]');
    if (navigation) {
        const chooser = navigation.querySelector('[data-pupil-select]');
        const previous = navigation.querySelector('[data-pupil-prev]');
        const next = navigation.querySelector('[data-pupil-next]');
        const saveButton = navigation.querySelector('[data-pupil-save]');
        const status = navigation.querySelector('[data-pupil-save-status]');
        const cards = [...document.querySelectorAll('[data-pupil-card]')];
        const centered = () => guards.find(guard => cards[chooser.selectedIndex]?.contains(guard.form));
        const reflect = () => {
            const current = centered();
            saveButton.disabled = !current || (!current.form.hasAttribute('data-autosave') &&
                current.form.dataset.packet === '1');
            const message = current?.form.querySelector('[data-essay-save-status]').textContent || '';
            if (status.textContent !== message) status.textContent = message;
        };
        const select = (number, scroll) => {
            if (number < 0 || number >= cards.length) return;
            chooser.selectedIndex = number;
            cards.forEach((card, i) => {
                card.hidden = i !== number;
                // Some generic page utilities have their own display styles.
                card.style.display = i === number ? '' : 'none';
            });
            previous.disabled = number === 0;
            next.disabled = number === cards.length - 1;
            reflect();
            if (scroll) {
                history.replaceState(history.state, '', '#' + cards[number].id);
                cards[number].scrollIntoView({block: 'start'});
            }
        };
        chooser.addEventListener('change', () => select(chooser.selectedIndex, true));
        previous.addEventListener('click', () => select(chooser.selectedIndex - 1, true));
        next.addEventListener('click', () => select(chooser.selectedIndex + 1, true));
        saveButton.addEventListener('click', () => centered()?.saveNow());
        document.addEventListener('essay-save-status', reflect);
        const jump = (initialize = false) => {
            const index = cards.findIndex(card => '#' + card.id === location.hash);
            // Section shortcuts are not pupil changes; retain the current card.
            if (index >= 0 || initialize || !location.hash) select(Math.max(0, index), false);
        };
        window.addEventListener('hashchange', () => jump());
        jump(true);
        navigation.hidden = false;

        const scrollArea = navigation.closest('.sg-app-main') || document.querySelector('[data-pupil-list]');
        const appNav = document.querySelector('.sg-app-bottomnav');
        const viewport = window.visualViewport;
        const pointer = window.matchMedia('(pointer: coarse)');
        let restingHeight = window.innerHeight;
        const syncDock = () => {
            const editing = document.activeElement?.matches(
                'textarea, input:not([type]), input[type="text"], input[type="number"], input[type="search"], [contenteditable="true"]'
            );
            if (!editing) restingHeight = window.innerHeight;
            const viewHeight = viewport?.height || window.innerHeight;
            const zoomed = (viewport?.scale || 1) > 1.05;
            const keyboard = editing && pointer.matches &&
                Math.max(restingHeight, window.innerHeight) - viewHeight > 96;
            navigation.toggleAttribute('data-dock-in-flow', zoomed || keyboard);
            if (appNav) {
                navigation.style.setProperty('--sg-pupil-app-nav',
                    Math.ceil(appNav.getBoundingClientRect().height) + 'px');
            }
            const height = getComputedStyle(navigation).position === 'fixed'
                ? Math.ceil(navigation.getBoundingClientRect().height) : 0;
            scrollArea?.style.setProperty('--sg-pupil-dock-height', height + 'px');
        };
        window.addEventListener('resize', syncDock);
        viewport?.addEventListener('resize', syncDock);
        document.addEventListener('focusin', syncDock);
        document.addEventListener('focusout', () => requestAnimationFrame(syncDock));
        if ('ResizeObserver' in window) {
            const dockSize = new ResizeObserver(syncDock);
            dockSize.observe(navigation);
            if (appNav) dockSize.observe(appNav);
        }
        syncDock();
    }

    for (const details of document.querySelectorAll('[data-photo-annotation]')) {
        details.addEventListener('toggle', () => {
            if (!details.open) return;
            for (const photo of details.querySelectorAll('img[data-src]')) {
                photo.src = photo.dataset.src;
                delete photo.dataset.src;
            }
        });
    }

    for (const widget of document.querySelectorAll('[data-paper-ink]')) {
        const field = widget.querySelector('input[name="photo_ink"]');
        const form = field.form;
        const svg = widget.querySelector('svg');
        const photo = widget.querySelector('img');
        const surface = widget.querySelector('[data-paper-surface]');
        const pen = widget.querySelector('[data-paper-draw]');
        const undo = widget.querySelector('[data-paper-undo]');
        const value = JSON.parse(field.value);
        if (!form || value.path !== widget.dataset.photoRef) continue;
        const strokes = value.strokes;
        let enabled = false, pointer = null, line = null, points = null;
        const sync = () => {
            undo.disabled = !strokes.length;
            pen.disabled = strokes.length >= 60;
            if (pen.disabled) toggle(false);
        };
        const toggle = next => {
            enabled = next;
            pen.setAttribute('aria-pressed', String(enabled));
            svg.style.pointerEvents = enabled ? 'auto' : 'none';
            surface.style.touchAction = enabled ? 'none' : '';
            svg.style.touchAction = enabled ? 'none' : '';
        };
        const draw = (samples, node) => {
            if (!node) {
                node = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
                node.setAttribute('fill', 'none');
                node.setAttribute('stroke', '#c02635');
                node.setAttribute('stroke-width', '3');
                node.setAttribute('stroke-linecap', 'round');
                node.setAttribute('stroke-linejoin', 'round');
                node.setAttribute('vector-effect', 'non-scaling-stroke');
                svg.append(node);
            }
            const displayed = samples.length === 1
                ? [samples[0], [samples[0][0] + 0.01, samples[0][1]]] : samples;
            node.setAttribute('points', displayed.map(pair => pair.join(',')).join(' '));
            return node;
        };
        const at = event => {
            const box = svg.getBoundingClientRect();
            const bound = number => Math.max(0, Math.min(1000, Math.round(number)));
            return [bound((event.clientX - box.left) * 1000 / box.width),
                bound((event.clientY - box.top) * 1000 / box.height)];
        };
        const changed = () => {
            field.value = JSON.stringify(value);
            field.disabled = false;
            form.dispatchEvent(new Event('photo-ink-change'));
            sync();
        };
        strokes.forEach(stroke => draw(stroke));
        sync();
        pen.addEventListener('click', () => toggle(!enabled));
        undo.addEventListener('click', () => {
            if (pointer !== null || !strokes.length) return;
            strokes.pop();
            svg.lastElementChild?.remove();
            changed();
        });
        svg.addEventListener('pointerdown', event => {
            if (!enabled || !photo.naturalWidth || pointer !== null || event.button !== 0 || !event.isPrimary) return;
            pointer = event.pointerId;
            svg.setPointerCapture(pointer);
            points = [at(event)];
            line = draw(points);
        });
        svg.addEventListener('pointermove', event => {
            if (pointer !== event.pointerId) return;
            const p = at(event);
            const last = points[points.length - 1];
            if (Math.hypot(last[0] - p[0], last[1] - p[1]) < 3) return;
            if (points.length >= 96) {
                // Decimate the in-progress path rather than truncating a long stroke.
                points = points.filter((_, i) => i % 2 === 0);
            }
            points.push(p);
            draw(points, line);
        });
        const finish = event => {
            if (event.pointerId !== pointer) return;
            pointer = null;
            strokes.push(points);
            points = line = null;
            changed();
        };
        for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) {
            svg.addEventListener(name, finish);
        }
    }
})();
