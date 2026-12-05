const fs = require('node:fs');
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
function form(id, count, next, limit) {
    return `<article id="paper-${id}" data-pupil-card><form action="/upload" data-photo-queue data-saved-count="${count}" ${limit ? `data-photo-max-bytes="${limit}"` : ''}>
      <input name="submission_id" value="${id}"><input type="file" data-photo-picker name="photos" capture="environment">
      <input type="file" data-photo-picker name="photos" multiple><ol data-photo-pending hidden></ol>
      <p data-photo-selection-status></p><p data-photo-saved><span data-photo-saved-number>${count}</span> / 6 <span data-photo-i18n>saved</span></p><p data-file-status></p>
      <button type="button" data-photo-refresh hidden>Reload</button>
      <button name="photo_action" value="upload">Upload</button>
      ${next ? `<button hidden name="photo_action" value="upload" data-photo-next="paper-${next}">Save and next</button>` : ""}</form></article>`;
}
const {window: w} = new JSDOM(form('first', 2, 'second') + form('second', 0) + form('third', 0) + form('android', 0, null, 8000000) + form('ocr-all', 0) + form('ocr-some', 0) + form('ocr-none', 0) + form('ocr-timeout', 0),
    {url: 'https://scan.example.invalid', runScripts: 'outside-only'});
const posts = [], sentFiles = [];
let seq = 0, reply = [422, {error: 'unsupported'}];
w.URL.createObjectURL = () => 'blob:https://scan.example.invalid/' + (++seq);
w.URL.revokeObjectURL = () => {};
w.sgEssayTransferStatus = (node, state, message) => { node.dataset.state = state; node.textContent = message; };
w.sgT = (_id, en) => en;
w.XMLHttpRequest = undefined;
w.fetch = async (url, {body, headers}) => {
    assert.equal(url, 'https://scan.example.invalid/upload');
    assert.equal(headers.Accept, 'application/json');
    const files = body.getAll('photos');
    posts.push([body.get('submission_id'), files.map(file => file.name)]);
    sentFiles.push(files);
    if (!reply) throw Error('network');
    return {ok: reply[0] === 200, status: reply[0], json: async () => reply[1]};
};
w.eval(fs.readFileSync('app/static/js/essay-photo-queue.js', 'utf8'));
const [a, b, c, mobile, allRead, someRead, noRead, readTimeout] = w.document.forms;
// Genuine 4×4 images encoded by Pillow, not just signature bytes.
const jpg = Buffer.from('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAEAAQDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDj6KKK9Q80/9k=', 'base64');
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAFElEQVR4nGM0CatggAEmBiSAmwMAMyQBCg2M+HUAAAAASUVORK5CYII=', 'base64');
const webp = Buffer.from('UklGRjQAAABXRUJQVlA4ICgAAACQAQCdASoEAAQAAUAmJYgCdLoAA5gA/vIiX7U2Kqed38bss4bpAAAA', 'base64');
const bytesFor = type => ({'image/jpeg': jpg, 'image/png': png, 'image/webp': webp}[type] || 'not an image');
const waitForPick = async f => {
    for (let attempt = 0; attempt < 100; attempt++) {
        if (!f.querySelector('[data-photo-selection-status]').textContent.includes('Checking')) return;
        await new Promise(resolve => setTimeout(resolve, 2));
    }
    throw Error('File validation never finished');
};
function pick(f, picker, ...files) {
    const el = f.querySelectorAll('[data-photo-picker]')[picker];
    Object.defineProperty(el, 'files', {configurable: true, value: files.map(([name, type, bytes]) => new w.File([bytes ?? bytesFor(type)], name, {type}))});
    el.dispatchEvent(new w.Event('change', {bubbles: true}));
}
const names = f => [...f.querySelectorAll('[data-photo-pending] li span')].map(x => x.textContent);
const submit = async (f, advance = false) => {
    f.dispatchEvent(new w.SubmitEvent('submit', {bubbles: true, cancelable: true, submitter: f.querySelector(advance ? '[data-photo-next]' : '[value=upload]')}));
    await new Promise(resolve => setImmediate(resolve));
};
(async () => {
    pick(a, 0, ['one.jpg', 'image/jpeg']);
    pick(a, 0, ['two.jpg', 'image/jpeg']);
    pick(a, 1, ['three.png', 'image/png'], ['bad.heic', 'image/heic']);
    pick(b, 1, ['other.webp', 'image/webp']);
    assert.equal(a.querySelector('[value=upload]').disabled, true, 'do not submit during header validation');
    await Promise.all([waitForPick(a), waitForPick(b)]);
    assert.deepEqual(names(a), ['one.jpg', 'two.jpg', 'three.png']);
    assert.equal(a.dataset.savedCount, '2', 'camera/gallery drafts must not count as saved');
    a.querySelector('li button').click();
    assert.equal(a.querySelector('[data-photo-next]').hidden, false);
    await submit(a, true);
    assert.equal(w.location.hash, '');
    assert.deepEqual(posts[0], ['first', ['two.jpg', 'three.png']]);
    assert.deepEqual(names(a), ['two.jpg', 'three.png']);
    reply = [200, {saved: 2, total: 4}];
    await submit(a, true);
    assert.equal(w.location.hash, '', 'unsaved photos in another queue prevent reload');
    assert.deepEqual(names(a), []);
    assert.deepEqual(names(b), ['other.webp']);
    assert.equal(a.dataset.savedCount, '4');
    assert.equal(a.querySelector('[data-photo-saved-number]').textContent, '4');
    assert.ok(a.querySelector('[data-photo-i18n]'), 'the badge translation node survives');
    const refresh = a.querySelector('[data-photo-refresh]');
    assert.equal(refresh.hidden, false, 'suppressed reload offers a clear route to refreshed CRUD');
    refresh.click();
    assert.match(a.querySelector('[data-file-status]').textContent, /Finish your other changes/);
    reply = [409, {error: 'conflict'}];
    await submit(b);
    await submit(b);
    assert.equal(posts.length, 3);
    assert.equal(b.dataset.savedCount, '0', 'rejected upload must not change saved count');
    assert.match(b.querySelector('[data-file-status]').textContent, /not saved/);
    assert.deepEqual(names(b), ['other.webp']);
    assert.equal(b.querySelector('[value=upload]').disabled, true);
    reply = null;
    pick(c, 1, ['network.webp', 'image/webp']);
    await waitForPick(c);
    await submit(c);
    await submit(c);
    assert.equal(posts.length, 4);
    assert.match(c.querySelector('[data-file-status]').textContent, /uncertain/);
    assert.deepEqual(names(c), ['network.webp']);
    // Android camera providers can return blank or octet-stream MIME data.
    pick(mobile, 0, ['from-camera.jpeg', '', jpg],
        ['extensionless', 'application/octet-stream', png],
        ['wrong.jpg', 'application/octet-stream', webp]);
    await waitForPick(mobile);
    assert.deepEqual(names(mobile), ['from-camera.jpeg', 'extensionless.png', 'wrong.webp']);
    assert.equal(mobile.dataset.savedCount, '0');
    const overFormerLimit = Buffer.alloc(5_100_000);
    jpg.copy(overFormerLimit);
    pick(mobile, 1, ['five-megabyte.jpg', 'image/jpeg', overFormerLimit],
        ['large.jpg', 'image/jpeg', new Uint8Array(8_000_001)],
        ['actual.heic', 'image/heic', Uint8Array.of(0, 0, 0, 24, 102, 116, 121, 112, 104, 101, 105, 99)],
        ['fake.jpg', 'image/jpeg', 'this extension and MIME are lies'], ['empty.jpg', 'image/jpeg', '']);
    await waitForPick(mobile);
    const warning = mobile.querySelector('[data-photo-selection-status]').textContent;
    assert.match(warning, /large\.jpg: The photo exceeds 8 MB/);
    assert.match(warning, /actual\.heic: Unsupported photo format/);
    assert.match(warning, /fake\.jpg: Unsupported photo format/);
    assert.match(warning, /empty\.jpg: The photo file is empty/);
    assert.deepEqual(names(mobile), ['from-camera.jpeg', 'extensionless.png', 'wrong.webp', 'five-megabyte.jpg']);
    reply = [200, {saved: 4, total: 4}];
    await submit(mobile);
    assert.equal(mobile.dataset.savedCount, '4');
    assert.deepEqual(sentFiles.at(-1).map(f => f.type), ['image/jpeg', 'image/png', 'image/webp', 'image/jpeg']);
    assert.equal(sentFiles.at(-1)[3].size, overFormerLimit.length);
    const savedBytes = await new Promise((resolve, reject) => {
        const reader = new w.FileReader();
        reader.onload = () => resolve([...new Uint8Array(reader.result)]);
        reader.onerror = reject;
        reader.readAsArrayBuffer(sentFiles.at(-1)[0]);
    });
    assert.deepEqual(savedBytes, [...jpg], 'normalize metadata without recompression or rewriting bytes');
    w.Blob.prototype.arrayBuffer = function () { return Promise.reject(new Error('picker read failed')); };
    pick(mobile, 0, ['unreadable.jpg', 'image/jpeg', jpg]);
    await waitForPick(mobile);
    assert.match(mobile.querySelector('[data-photo-selection-status]').textContent,
        /unreadable\.jpg: The photo file could not be read/);
    assert.deepEqual(names(mobile), []);
    assert.equal(mobile.dataset.savedCount, '4');
    w.Blob.prototype.arrayBuffer = undefined;
    const calls = [];
    w.XMLHttpRequest = class {
        upload = new w.EventTarget();
        open(method, url) { assert.equal(method, 'POST'); this.target = url; }
        setRequestHeader(k, v) { assert.deepEqual([k, v], ['Accept', 'application/json']); }
        send(body) { assert.equal(body.get('photo_action'), 'upload'); calls.push(this); }
    };
    const indicator = f => f.querySelector('[data-file-status]');
    for (const [f, drafts, wanted] of [[allRead, 2, /draft is ready/],
        [someRead, 1, /some photos: 1\/2/], [noRead, 0, /No OCR draft/]]) {
        pick(f, 1, ['one.jpg', 'image/jpeg'], ['two.png', 'image/png']);
        await waitForPick(f);
        await submit(f);
        assert.equal(indicator(f).dataset.state, 'busy');
        assert.match(indicator(f).textContent, /Uploading answer pages/);
        const request = calls.at(-1);
        assert.equal(f.dataset.savedCount, '0');
        request.upload.dispatchEvent(new w.Event('load'));
        assert.equal(indicator(f).dataset.state, 'busy');
        assert.match(indicator(f).textContent, /Reading and saving photos/);
        assert.equal(f.dataset.savedCount, '0', 'bytes sent are not saved proof');
        assert.ok(f.querySelector('[value=upload]').disabled);
        request.responseURL = request.target;
        request.status = 200;
        request.responseText = JSON.stringify({saved: 2, total: 2, ocr_drafts: drafts});
        request.onload();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(indicator(f).dataset.state, 'success');
        assert.match(indicator(f).textContent, wanted);
        assert.equal(f.dataset.savedCount, '2');
    }
    // Simulate a timeout after sending bytes but before server confirmation.
    w.Blob.prototype.arrayBuffer = undefined;
    pick(readTimeout, 0, ['again.jpg', 'image/jpeg']);
    await waitForPick(readTimeout);
    await submit(readTimeout);
    const expiry = calls.at(-1);
    expiry.upload.dispatchEvent(new w.Event('load'));
    expiry.ontimeout();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(indicator(readTimeout).dataset.state, 'error');
    assert.match(indicator(readTimeout).textContent, /uncertain/);
    assert.equal(readTimeout.dataset.savedCount, '0');
    assert.deepEqual(names(readTimeout), ['again.jpg']);
    console.log('Photo queue regression passed');
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => w.close());
