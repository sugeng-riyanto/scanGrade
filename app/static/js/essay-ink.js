/* Handwriting is a typed answer attachment. Persist a marker in the paragraph;
 * only this renderer hydrates it, and only from a bounded per-answer PNG. */
(function (root) {
    'use strict';

    const pattern = () => /\[\[SGINK_([a-f0-9]{32})\]\]/g;
    const token = id => '[[SGINK_' + id + ']]';
    const valid = value => typeof value === 'string' && value.length <= 48000 &&
        /^data:image\/png;base64,iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/.test(value);
    const ids = text => [...new Set(Array.from((text || '').matchAll(pattern()), m => m[1]))];
    const id = () => Array.from(root.crypto.getRandomValues(new Uint8Array(16)),
        byte => byte.toString(16).padStart(2, '0')).join('');

    function chip(doc, key, png, label) {
        const span = doc.createElement('span');
        span.className = 'sg-answer-ink-chip';
        span.dataset.sgInk = key;
        span.contentEditable = 'false';
        span.setAttribute('role', 'img');
        span.setAttribute('aria-label', label);
        // Keep the hidden Latin storage token from setting dir=auto on an
        // Arabic or other RTL paragraph when handwriting is its first item.
        const text = doc.createElement('bdi');
        text.dir = 'ltr';
        text.className = 'sg-answer-ink-marker';
        text.setAttribute('aria-hidden', 'true');
        text.textContent = token(key);
        const image = doc.createElement('img');
        image.alt = '';
        image.draggable = false;
        image.src = png;
        span.append(text, image);
        return span;
    }

    function restore(editor, html, inserts, label) {
        editor.innerHTML = html;
        if (!inserts || !Object.keys(inserts).length) return;
        const doc = editor.ownerDocument;
        const walker = doc.createTreeWalker(editor, 4);
        const nodes = [];
        while (walker.nextNode()) nodes.push(walker.currentNode);
        nodes.forEach(node => {
            const value = node.nodeValue;
            let start = 0, found = false;
            const fragment = doc.createDocumentFragment();
            for (const match of value.matchAll(pattern())) {
                const png = Object.hasOwn(inserts, match[1]) && inserts[match[1]];
                if (!valid(png)) continue;
                fragment.append(value.slice(start, match.index), chip(doc, match[1], png, label));
                start = match.index + match[0].length;
                found = true;
            }
            if (found) {
                fragment.append(value.slice(start));
                node.replaceWith(fragment);
            }
        });
    }
    function storageHtml(editor) {
        if (!editor.querySelector('[data-sg-ink]')) return editor.innerHTML;
        const copy = editor.cloneNode(true);
        copy.querySelectorAll('[data-sg-ink]').forEach(node => node.replaceWith(node.textContent));
        return copy.innerHTML;
    }

    function linear(node) {
        if (node.nodeType === 3) return node.nodeValue;
        if (node.nodeName === 'BR') return '\n';
        if (node.nodeType === 1 && node.hasAttribute('data-sg-ink')) return token(node.dataset.sgInk);
        return Array.from(node.childNodes, child => {
            const result = linear(child);
            return /^(DIV|P|LI)$/.test(child.nodeName) ? '\n' + result + '\n' : result;
        }).join('');
    }

    function insert(editor, value, ownLine, attach, label) {
        const doc = editor.ownerDocument;
        const selection = doc.defaultView.getSelection();
        if (!selection || !selection.rangeCount) return false;
        const range = selection.getRangeAt(0).cloneRange();
        if (!editor.contains(range.commonAncestorContainer)) return false;
        // Inserting should never erase an existing selection or mutate a chip.
        range.collapse(false);
        // A browser can report an element boundary at a BR. Inserting into
        // a void element would be invisible and omitted from serialized HTML.
        if (/^(BR|IMG|HR)$/.test(range.startContainer.nodeName)) {
            range.setStartBefore(range.startContainer);
            range.collapse(true);
        }
        let node = range.endContainer;
        if (node.nodeType !== 1) node = node.parentElement;
        const previousChip = node.closest('[data-sg-ink]');
        if (previousChip && editor.contains(previousChip)) {
            range.setStartAfter(previousChip);
            range.collapse(true);
        }
        let line = node.closest('p, div, li, td, th');
        if (!line || !editor.contains(line) || !line.contains(range.startContainer)) line = editor;
        const first = doc.createRange(), last = doc.createRange();
        first.selectNodeContents(line);
        first.setEnd(range.startContainer, range.startOffset);
        last.selectNodeContents(line);
        last.setStart(range.startContainer, range.startOffset);
        const before = linear(first.cloneContents());
        const after = linear(last.cloneContents());
        const separate = ownLine || (!attach && /\r?\n/.test(value));
        const fragment = doc.createDocumentFragment();
        if (separate && /[^\s][^\n]*$/.test(before)) fragment.append(doc.createElement('br'));
        if (attach) fragment.append(chip(doc, attach, value, label));
        else value.split(/\r?\n/).forEach((text, index) => {
            if (index) fragment.append(doc.createElement('br'));
            fragment.append(text);
        });
        const end = fragment.lastChild;
        if (separate && /^[^\n]*[^\s]/.test(after.split('\n', 1)[0])) fragment.append(doc.createElement('br'));
        range.insertNode(fragment);
        range.setStartAfter(end);
        range.collapse(true);
        selection.removeAllRanges();
        selection.addRange(range);
        return true;
    }

    function capture(canvas, strokes) {
        if (!canvas || !strokes.length) return '';
        let x0 = canvas.width, y0 = canvas.height, x1 = 0, y1 = 0;
        for (const stroke of strokes) for (const point of stroke) {
            const x = point[0] * canvas.height, y = point[1] * canvas.height;
            x0 = Math.min(x, x0); y0 = Math.min(y, y0);
            x1 = Math.max(x, x1); y1 = Math.max(y, y1);
        }
        x0 = Math.max(0, Math.floor(x0) - 6); y0 = Math.max(0, Math.floor(y0) - 6);
        x1 = Math.min(canvas.width, Math.ceil(x1) + 6); y1 = Math.min(canvas.height, Math.ceil(y1) + 6);
        const cropped = canvas.ownerDocument.createElement('canvas');
        cropped.width = Math.max(1, x1 - x0);
        cropped.height = Math.max(1, y1 - y0);
        // The pad contains strokes only; its guide/background lives in CSS.
        // Keep transparent pixels so this lays over the paper like real ink.
        const ctx = cropped.getContext('2d', {alpha:true});
        ctx.drawImage(canvas, -x0, -y0);
        const png = cropped.toDataURL('image/png');
        return valid(png) ? png : '';
    }

    root.SGEssayInk = {valid, ids, id, restore, storageHtml, insert, capture};
})(window);
