/* Standalone dialog for teacher forms. It never submits a form or changes the exam keyboard. */
(function (doc) {
    'use strict';
    const engine = window.SGEssayKeyboard;
    if (!engine || typeof HTMLDialogElement === 'undefined') return;
    const bilingual = (id, en) => window.sgT ? window.sgT(id, en) : id;
    const selector = 'input[data-sg-language-field], textarea[data-sg-language-field]';
    const seen = new WeakSet();
    const board = engine.state();
    const dialog = doc.createElement('dialog');
    dialog.id = 'sg-teacher-language-dialog';
    dialog.className = 'sg-language-dialog';
    dialog.setAttribute('aria-labelledby', 'sg-teacher-language-title');
    if (!dialog.showModal) return;
    const add = (tag, parent, text) => {
        const el = doc.createElement(tag);
        if (text) el.textContent = text;
        parent.append(el);
        return el;
    };
    const heading = add('h2', dialog);
    heading.id = 'sg-teacher-language-title';
    const languageLabel = add('label', dialog);
    const languageText = add('span', languageLabel);
    const language = add('select', languageLabel);
    for (const [value, label] of [['ar', 'العربية'], ['zh-Hans', '简体中文 · Pinyin'], ['native', '']]) {
        const option = add('option', language, label);
        option.value = value;
        if (value !== 'native') option.lang = value;
    }
    const editorLabel = add('label', dialog);
    const editorText = editorLabel;
    const single = add('input', dialog);
    const multi = add('textarea', dialog);
    // Point the label at the visible editor; two controls handle newline semantics.
    single.id = 'sg-teacher-language-single';
    multi.id = 'sg-teacher-language-multi';
    single.type = 'text';
    multi.rows = 4;
    single.dir = multi.dir = 'auto';
    const group = add('div', dialog);
    const pinyinLabel = add('label', group);
    const pinyinText = add('span', pinyinLabel);
    const pinyin = add('input', pinyinLabel);
    pinyin.type = 'text';
    pinyin.lang = 'zh-Latn';
    pinyin.dir = 'ltr';
    pinyin.maxLength = 12;
    pinyin.autocomplete = 'off';
    pinyin.spellcheck = false;
    pinyin.autocapitalize = 'none';
    const keys = add('div', dialog);
    keys.className = 'sg-language-keys';
    const pages = add('div', dialog);
    pages.className = 'sg-language-keys';
    const makeButton = (parent, run, label) => {
        const b = add('button', parent, label);
        b.type = 'button';
        b.addEventListener('click', run);
        return b;
    };
    const prev = makeButton(pages, () => { board.answerPinyinPage--; render(); });
    const next = makeButton(pages, () => { board.answerPinyinPage++; render(); });
    const utility = add('div', dialog);
    utility.className = 'sg-language-keys';
    const space = makeButton(utility, () => insert(' '));
    const erase = makeButton(utility, () => {
        if (caret === stop && caret > 0) {
            const prefix = editor.value.slice(0, caret);
            caret = typeof Intl.Segmenter === 'function' ?
                new Intl.Segmenter(undefined, {granularity: 'grapheme'}).segment(prefix).containing(caret - 1).index :
                caret - Array.from(prefix).pop().length;
        }
        insert('');
    });
    const status = add('p', dialog);
    status.setAttribute('role', 'status');
    const buttons = add('div', dialog);
    buttons.className = 'sg-language-actions';
    const cancel = makeButton(buttons, () => dialog.close());
    const apply = makeButton(buttons, commit);
    let target, opener, editor, initial, lastLanguage = 'ar', caret, stop;
    const remember = () => { caret = editor.selectionStart; stop = editor.selectionEnd; };

    function insert(value) {
        const length = editor.value.length - (stop - caret) + value.length;
        if (editor.maxLength >= 0 && length > editor.maxLength) {
            status.textContent = bilingual('Batas panjang teks tercapai.', 'Text length limit reached.');
            return false;
        }
        editor.setRangeText(value, caret, stop, 'end');
        remember();
        status.textContent = '';
        return true;
    }

    function render() {
        const chinese = language.value === 'zh-Hans';
        group.hidden = !chinese;
        keys.hidden = utility.hidden = language.value === 'native';
        const candidates = chinese ? board.answerPinyinCandidates() : [];
        prev.hidden = !chinese || board.answerPinyinPage <= 0;
        next.hidden = !chinese || (board.answerPinyinPage + 1) * 12 >= candidates.length;
        pages.hidden = prev.hidden && next.hidden;
        keys.replaceChildren();
        if (keys.hidden) return;
        const symbols = chinese ? board.answerPinyinPageKeys() :
            board.answerKeyboardRows().flat();
        for (const symbol of symbols) {
            const b = makeButton(keys, () => {
                if (!insert(symbol) || !chinese) return;
                pinyin.value = '';
                board.updateAnswerPinyin('');
                pinyin.focus({preventScroll: true});
                render();
            }, engine.keyLabel(symbol));
            b.lang = language.value;
        }
    }

    function commit() {
        if (!target?.isConnected || target.disabled || target.readOnly ||
            (target.value !== initial && target.value !== editor.value)) {
            status.textContent = bilingual('Isian berubah. Tutup lalu buka kembali.', 'This field changed. Close and reopen.');
            return;
        }
        if (target.value !== editor.value) {
            target.value = editor.value;
            target.setSelectionRange(caret, stop);
            target.dispatchEvent(new Event('input', {bubbles: true}));
            if (target.hasAttribute('data-sg-language-change')) {
                target.dispatchEvent(new Event('change', {bubbles: true}));
            }
        }
        dialog.close();
    }

    function setLanguage(value) {
        language.value = lastLanguage = value;
        if (value !== 'native') board.setAnswerInputLanguage(value);
        else board.updateAnswerPinyin('');
        pinyin.value = '';
        render();
    }
    language.addEventListener('change', () => setLanguage(language.value));
    function findPinyin(event) {
        if (event.isComposing) return;
        board.updateAnswerPinyin(pinyin.value);
        render();
        status.textContent = pinyin.value && board.answerPinyinCandidates().length === 0 ?
            bilingual('Masukkan satu suku kata, misalnya ni.', 'Enter one syllable, such as ni.') : '';
    }
    pinyin.addEventListener('input', findPinyin);
    pinyin.addEventListener('compositionend', findPinyin);
    for (const entry of [single, multi]) {
        for (const event of ['input', 'select', 'click', 'keyup', 'blur']) entry.addEventListener(event, () => {
            if (entry === editor) remember();
        });
    }
    dialog.addEventListener('close', () => {
        if (opener?.isConnected) opener.focus({preventScroll: true});
        target = opener = editor = null;
        single.value = multi.value = pinyin.value = '';
    });

    function enhance(field) {
        if (seen.has(field)) return;
        seen.add(field);
        const label = field.closest('label');
        const b = makeButton(doc.createDocumentFragment(), () => {
            if (field.disabled || field.readOnly || dialog.open) return;
            target = field;
            opener = b;
            initial = field.value;
            editor = field.tagName === 'TEXTAREA' ? multi : single;
            single.hidden = editor !== single;
            multi.hidden = editor !== multi;
            editorLabel.htmlFor = editor.id;
            editor.value = initial;
            if (field.maxLength >= 0) editor.maxLength = field.maxLength;
            else editor.removeAttribute('maxlength');
            caret = field.selectionStart ?? initial.length;
            stop = field.selectionEnd ?? caret;
            const name = (field.labels?.[0]?.innerText || field.getAttribute('aria-label') || field.placeholder || '').trim();
            heading.textContent = bilingual('Papan ketik', 'Keyboard') + (name ? ' · ' + name : '');
            languageText.textContent = bilingual('Bahasa papan ketik', 'Keyboard language');
            language.options[2].textContent = bilingual('Keyboard perangkat / bahasa lain', 'Device keyboard / other languages');
            editorText.textContent = bilingual('Teks', 'Text');
            pinyinText.textContent = bilingual('Suku kata Pinyin (contoh: ni)', 'Pinyin syllable (e.g. ni)');
            prev.textContent = bilingual('Sebelumnya', 'Previous');
            next.textContent = bilingual('Berikutnya', 'Next');
            space.textContent = bilingual('Spasi', 'Space');
            erase.textContent = bilingual('Hapus karakter', 'Backspace');
            apply.textContent = bilingual('Terapkan ke kolom', 'Apply to field');
            cancel.textContent = bilingual('Batal', 'Cancel');
            status.textContent = '';
            setLanguage(lastLanguage);
            editor.setSelectionRange(caret, stop);
            dialog.showModal();
        }, '⌨');
        b.className = 'sg-language-trigger';
        b.setAttribute('aria-haspopup', 'dialog');
        b.setAttribute('aria-controls', dialog.id);
        const updateLabel = () => {
            const name = (field.labels?.[0]?.innerText || field.getAttribute('aria-label') || field.placeholder || '').trim();
            b.title = bilingual('Papan ketik', 'Keyboard') + (name ? ' · ' + name : '');
            b.setAttribute('aria-label', b.title);
        };
        b.addEventListener('focus', updateLabel);
        updateLabel();
        (label || field).after(b);
    }

    function visit(node) {
        if (node.nodeType !== 1) return;
        if (node.matches(selector)) enhance(node);
        node.querySelectorAll(selector).forEach(enhance);
    }
    doc.body.append(dialog);
    visit(doc.body);
    const observer = new MutationObserver(records => {
        for (const mutation of records) for (const item of mutation.addedNodes) visit(item);
    });
    observer.observe(doc.body, {childList: true, subtree: true});
})(document);
