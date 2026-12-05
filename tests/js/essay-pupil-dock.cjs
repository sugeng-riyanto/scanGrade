const fs = require('node:fs');
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');

const nav = '<nav class="sg-pupil-dock" data-pupil-navigation hidden>' +
    '<button data-pupil-prev>Previous</button><select data-pupil-select><option>A</option><option>B</option></select>' +
    '<button data-pupil-next>Next</button><button data-pupil-save>Save</button><p data-pupil-save-status></p></nav>';
const panel = id => '<article id="paper-' + id + '" data-pupil-card><textarea></textarea></article>';
const {window: w} = new JSDOM('<style>.sg-pupil-dock {position:fixed} ' +
    '.sg-pupil-dock[data-dock-in-flow] {position:static}</style><nav class="sg-app-bottomnav"></nav>' +
    nav + '<div data-pupil-list>' + panel('a') + panel('b') + '</div>',
    {url: 'https://scan.example.invalid/essay-review#paper-b', runScripts: 'outside-only'});
const doc = w.document;
const dock = doc.querySelector('[data-pupil-navigation]');
const list = doc.querySelector('[data-pupil-list]');
const appNav = doc.querySelector('.sg-app-bottomnav');
const [a, b] = doc.querySelectorAll('[data-pupil-card]');
const prev = doc.querySelector('[data-pupil-prev]');
const next = doc.querySelector('[data-pupil-next]');
const chooser = doc.querySelector('[data-pupil-select]');
const viewport = new w.EventTarget();
const view = {width: 360, height: 780, scale: 1};
const phone = {matches: true};
const change = () => viewport.dispatchEvent(new w.Event('resize'));
let appHeight = 64, dockHeight = 106;
w.matchMedia = () => phone;
Object.assign(viewport, view);
Object.defineProperty(w, 'visualViewport', {value: viewport});
Object.defineProperty(w, 'innerHeight', {value: 780, writable: true});
a.scrollIntoView = () => {};
b.scrollIntoView = () => {};
appNav.getBoundingClientRect = () => ({height: appHeight});
dock.getBoundingClientRect = () => ({height: dockHeight});

try {
    w.eval(fs.readFileSync('app/static/js/essay-review-autosave.js', 'utf8'));
    assert.equal(dock.hidden, false);
    assert.equal(chooser.selectedIndex, 1, 'initial deep link selects intended pupil');
    assert.equal(a.hidden, true);
    assert.equal(b.hidden, false);
    assert.equal(next.disabled, true);
    assert.equal(doc.querySelector('[data-pupil-save]').disabled, true, 'no save without editable pupil form');
    assert.equal(dock.style.getPropertyValue('--sg-pupil-app-nav'), '64px');
    assert.equal(list.style.getPropertyValue('--sg-pupil-dock-height'), '106px');
    w.history.replaceState(null, '', '#grading-package');
    w.dispatchEvent(new w.Event('hashchange'));
    assert.equal(chooser.selectedIndex, 1, 'section shortcut does not select another pupil');

    b.querySelector('textarea').focus();
    viewport.height = 460;
    change();
    assert.equal(dock.hasAttribute('data-dock-in-flow'), true);
    assert.equal(list.style.getPropertyValue('--sg-pupil-dock-height'), '0px');
    viewport.height = 780;
    change();
    assert.equal(dock.hasAttribute('data-dock-in-flow'), false);

    viewport.scale = 2;
    change();
    assert.equal(dock.hasAttribute('data-dock-in-flow'), true);
    viewport.scale = 1;
    phone.matches = false;
    appHeight = 0;
    dockHeight = 64;
    change();
    assert.equal(dock.hasAttribute('data-dock-in-flow'), false);
    assert.equal(dock.style.getPropertyValue('--sg-pupil-app-nav'), '0px');
    assert.equal(list.style.getPropertyValue('--sg-pupil-dock-height'), '64px');

    prev.click();
    assert.equal(chooser.selectedIndex, 0);
    assert.equal(w.location.hash, '#paper-a');
    assert.equal(a.hidden, false);
    assert.equal(prev.disabled, true);
    assert.equal(next.disabled, false);
    console.log('Pupil dock viewport/navigation regression passed');
} finally {
    w.close();
}
