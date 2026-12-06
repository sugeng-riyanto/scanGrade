(() => {
    'use strict';
    const MAX_IMAGE_CHARS = 120000, MAX_PER_PAGE = 3, MAX_PER_ATTEMPT = 8, HISTORY = 12;
    const prefix = /^data:image\/jpeg;base64,[A-Za-z0-9+/]+={0,2}$/;
    const bounded = (x, a, b) => Math.min(b, Math.max(a, x));
    const round = x => Math.round(x * 10000) / 10000;
    const copy = objects => objects.map(object => ({...object}));
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    const resources = new Map();

    function clean(items) {
        const used = new Set();
        return (Array.isArray(items) ? items : []).slice(0, MAX_PER_PAGE).filter(item => {
            if (!item || typeof item.id !== 'string' || !/^[a-z0-9-]{1,64}$/i.test(item.id)
                    || used.has(item.id) || typeof item.src !== 'string' || item.src.length > MAX_IMAGE_CHARS
                    || !prefix.test(item.src) || !['x', 'y', 'w', 'h'].every(k => Number.isFinite(item[k]))) return false;
            used.add(item.id);
            return true;
        }).map(item => ({
            id: item.id, src: item.src, ...rect(item),
        }));
    }
    function rect(state) {
        const w = round(bounded(state.w, .045, 1)), h = round(bounded(state.h, .045, 1));
        return {w, h, x: round(bounded(state.x, 0, 1 - w)), y: round(bounded(state.y, 0, 1 - h))};
    }
    function move(object, dx, dy) { return {...object, ...rect({...object, x: object.x + dx, y: object.y + dy})}; }
    function resize(object, requestedScale) {
        const floor = Math.max(.045 / object.w, .045 / object.h);
        const roof = Math.min((1 - object.x) / object.w, (1 - object.y) / object.h);
        const scale = bounded(requestedScale, Math.min(floor, roof), roof);
        return {...object, ...rect({...object, w: object.w * scale, h: object.h * scale})};
    }
    function resizeCorner(object, requestedScale, corner) {
        if (!/^(nw|ne|sw|se)$/.test(corner) || !Number.isFinite(requestedScale)) return object;
        const west = corner[1] === 'w', north = corner[0] === 'n';
        const anchorX = west ? object.x + object.w : object.x;
        const anchorY = north ? object.y + object.h : object.y;
        const floor = Math.max(.045 / object.w, .045 / object.h);
        const roof = Math.min((west ? anchorX : 1 - anchorX) / object.w,
                              (north ? anchorY : 1 - anchorY) / object.h);
        const scale = bounded(requestedScale, Math.min(floor, roof), roof);
        const w = object.w * scale, h = object.h * scale;
        return {...object, ...rect({w, h, x: west ? anchorX - w : anchorX, y: north ? anchorY - h : anchorY})};
    }
    function resizeCornerFromPointer(object, dx, dy, width, height, corner) {
        if (!(width > 0 && height > 0) || !/^(nw|ne|sw|se)$/.test(corner)) return object;
        const x = object.w * width * (corner[1] === 'w' ? -1 : 1);
        const y = object.h * height * (corner[0] === 'n' ? -1 : 1);
        // Project the pointer onto the corner diagonal in CSS pixels so an
        // angled motion preserves the aspect ratio on non-square paper.
        return resizeCorner(object, 1 + (dx * x + dy * y) / (x * x + y * y), corner);
    }
    function memo(src, bitmap) {
        resources.set(src, bitmap);
        if (resources.size > 16) resources.delete(resources.keys().next().value);
    }
    function capture(source) {
        const sourceW = source.width, sourceH = source.height;
        if (!(sourceW > 1 && sourceH > 1 && sourceW * sourceH <= 4_000_000)) return null;
        const out = document.createElement('canvas');
        let ratio = Math.min(1, 800 / sourceW, 560 / sourceH);
        for (let i = 0; i < 3; i++, ratio *= .8) {
            out.width = Math.round(sourceW * ratio);
            out.height = Math.round(sourceH * ratio);
            const ctx = out.getContext('2d');
            if (!ctx) return null;
            ctx.fillStyle = '#fff';
            ctx.fillRect(0, 0, out.width, out.height);
            ctx.drawImage(source, 0, 0, out.width, out.height);
            const src = out.toDataURL('image/jpeg', .9);
            if (src.length <= MAX_IMAGE_CHARS && prefix.test(src)) {
                memo(src, out);
                return {src, width: out.width, height: out.height};
            }
        }
        return null;
    }
    function load(items) {
        return Promise.all(items.map(({src}) => {
            if (resources.has(src)) return true;
            return new Promise(resolve => {
                const image = new Image();
                image.onload = () => {
                    if (!image.naturalWidth || !image.naturalHeight
                            || image.naturalWidth > 800 || image.naturalHeight > 560) return resolve(false);
                    memo(src, image);
                    resolve(true);
                };
                image.onerror = () => resolve(false);
                image.src = src;
            });
        }));
    }
    function flatten(ink, objects) {
        if (!ink.width || !ink.height || !objects.length || objects.some(o => !resources.has(o.src))) return null;
        const out = document.createElement('canvas');
        const ratio = Math.min(1, 1600 / ink.width, 2200 / ink.height);
        out.width = Math.max(1, Math.round(ink.width * ratio));
        out.height = Math.max(1, Math.round(ink.height * ratio));
        const ctx = out.getContext('2d');
        if (!ctx) return null;
        for (const graph of objects) {
            ctx.drawImage(resources.get(graph.src), graph.x * out.width, graph.y * out.height,
                          graph.w * out.width, graph.h * out.height);
        }
        ctx.drawImage(ink, 0, 0, out.width, out.height);
        return out.toDataURL('image/png');
    }
    function record(history, before, after) {
        if (same(before, after)) return false;
        history.undo.push(copy(before));
        if (history.undo.length > HISTORY) history.undo.shift();
        history.redo = [];
        return true;
    }
    function step(history, current, direction) {
        const from = history[direction];
        if (!from || !from.length) return null;
        const to = history[direction === 'undo' ? 'redo' : 'undo'];
        to.push(copy(current));
        return from.pop();
    }
    window.SGGraphObjects = Object.freeze({MAX_PER_ATTEMPT, MAX_PER_PAGE, capture, clean,
        copy, rect, move, resize, resizeCorner, resizeCornerFromPointer, load, flatten, record, step});
})();
