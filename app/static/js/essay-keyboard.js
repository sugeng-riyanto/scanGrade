/* Offline, in-page keyboard. No spellchecking, dictionary definitions, network
 * lookups, or change to the device keyboard. Only an explicitly chosen
 * character enters the real essay editor and its existing autosave path. */
(function (root) {
    'use strict';

    var latin = ['qwertyuiop', 'asdfghjkl', 'zxcvbnm', '0123456789', '.,?!:;()-'];
    var arabic = [
        Array.from('ضصثقفغعهخحجد'), Array.from('شسيبلاتنمكط'),
        ['ئ', 'ء', 'ؤ', 'ر', 'لا', 'ى', 'ة', 'و', 'ز', 'ظ', 'ذ'],
        Array.from('أإآٱـ'), Array.from('ًٌٍَُِّْ'), Array.from('١٢٣٤٥٦٧٨٩٠،؛؟')
    ];

    function normalizePinyin(value) {
        return value.toLowerCase().replace(/u:|ü/g, 'v').normalize('NFD')
            .replace(/u\u0308/g, 'v').replace(/[\u0300-\u036f]/g, '')
            .replace(/[^a-z]/g, '').slice(0, 8);
    }

    function candidates(syllable) {
        var key = normalizePinyin(syllable);
        var index = root.SGOfflinePinyin;
        return key && index && Object.prototype.hasOwnProperty.call(index, key)
            ? Array.from(index[key]) : [];
    }

    function precedingIndex(text, offset) {
        var prefix = text.slice(0, offset);
        if (typeof Intl.Segmenter === 'function') {
            var segments = new Intl.Segmenter(undefined, {granularity: 'grapheme'}).segment(prefix);
            var tail = segments.containing(prefix.length - 1);
            return tail ? tail.index : offset;
        }
        // Older WebKit: preserve surrogate pairs plus any trailing combining marks.
        var tailPoints = Array.from(prefix).reverse();
        var units = 0;
        for (var point of tailPoints) {
            units += point.length;
            if (!/\p{Mark}/u.test(point)) break;
        }
        return offset - units;
    }

    function deleteBackward(editor) {
        var doc = editor.ownerDocument, sel = doc.defaultView.getSelection();
        if (!sel || !sel.rangeCount) return false;
        var range = sel.getRangeAt(0);
        if (!editor.contains(range.commonAncestorContainer)) return false;

        if (range.collapsed) {
            if (range.startContainer.nodeType === 3 && range.startOffset > 0) {
                range.setStart(range.startContainer,
                    precedingIndex(range.startContainer.data, range.startOffset));
            } else if (range.startContainer.nodeType === 1 && range.startOffset > 0
                    && range.startContainer.childNodes[range.startOffset - 1].nodeType === 3
                    && range.startContainer.childNodes[range.startOffset - 1].length > 0) {
                var text = range.startContainer.childNodes[range.startOffset - 1];
                range.setStart(text, precedingIndex(text.data, text.length));
                range.setEnd(text, text.length);
            } else if (typeof sel.modify === 'function') {
                var caret = range.cloneRange();
                sel.modify('extend', 'backward', 'character');
                if (!sel.rangeCount) return false;
                range = sel.getRangeAt(0);
                // Never join another answer, or delete from the browser chrome.
                if (range.collapsed || !editor.contains(range.commonAncestorContainer)) {
                    sel.removeAllRanges();
                    sel.addRange(caret);
                    return false;
                }
            } else {
                return false;
            }
        }
        range.deleteContents();
        range.collapse(true);
        sel.removeAllRanges();
        sel.addRange(range);
        return true;
    }

    function returnKeyboardFocus(event, target) {
        if (event.detail !== 0) return;
        if (target && target.isConnected) target.focus({preventScroll: true});
    }

    root.SGEssayKeyboard = {
        deleteBackward: deleteBackward,
        keyLabel: function (key) { return /^\p{Mark}$/u.test(key) ? '◌' + key : key; },
        returnKeyboardFocus: returnKeyboardFocus,
        state: function () {
            return {
                answerInputLanguage: '',
                answerKeyboardOpen: false,
                answerKeyboardShift: false,
                answerPinyin: '',
                answerPinyinPage: 0,
                setAnswerInputLanguage: function (language) {
                    if (!['', 'id', 'en', 'ar', 'zh-Hans'].includes(language)) return;
                    this.answerInputLanguage = language;
                    this.answerKeyboardOpen = language !== '';
                    this.answerKeyboardShift = false;
                    this.updateAnswerPinyin('');
                },
                updateAnswerPinyin: function (value) {
                    this.answerPinyin = normalizePinyin(value);
                    this.answerPinyinPage = 0;
                },
                answerPinyinCandidates: function () {
                    return candidates(this.answerPinyin);
                },
                answerPinyinPageKeys: function () {
                    return this.answerPinyinCandidates().slice(this.answerPinyinPage * 12,
                        (this.answerPinyinPage + 1) * 12);
                },
                answerKeyboardRows: function () {
                    if (this.answerInputLanguage === 'ar') return arabic;
                    var rows = latin.map(function (row) { return Array.from(row); });
                    if (this.answerInputLanguage === 'zh-Hans') {
                        return rows.slice(0, 4).concat([Array.from('ü。，！？；：（）')]);
                    }
                    if (this.answerKeyboardShift) {
                        return rows.map(function (row) {
                            return row.map(function (key) { return key.toUpperCase(); });
                        });
                    }
                    return rows;
                }
            };
        }
    };
})(typeof window !== 'undefined' ? window : this);
