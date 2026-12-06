/* Small offline handwriting transcriber, not a solver or general formula OCR.
 * Input never leaves this sitting's browser. */
(function (root) {
    'use strict';
    const glyphs = {
        '0': ['503 202 013 006 027 508 827 909 907 903 702 503'],
        '1': ['204 503 508', '502 508', '002 300 403 407 409'],
        '2': ['102 201 400 601 702 604 407 108 009 409 809', '102 400 700 901 903 605 107 008 908', '201 303 304 205 006 007 507 906'],
        '3': ['101 800 903 704 504 805 907 709 109'],
        '4': ['601 203 005 907;704 709', '601 105 805;702 709'],
        '5': ['900 200 104 504 805 907 709 109'],
        '6': ['800 302 104 006 108 409 709 908 906 704 404 106'],
        '7': ['001 901 605 409', '001 901 605 409;306 706'],
        '8': ['505 203 102 301 601 802 703 505 206 108 309 709 908 806 505'],
        '9': ['806 505 205 003 102 400 700 902 904 706 309'],
        '+': ['005 905;500 509'],
        '−': ['005 905'],
        '=': ['003 903;006 906', '003 402 902;206 405 605 806'],
        '×': ['001 908;901 008'],
        '/': ['901 008'],
        '÷': ['105 805;401 501;409 509'],
        '(': ['701 403 305 407 709'],
        ')': ['301 603 705 607 309'],
        'x': ['102 808;802 108', '302 706 809;802 505 309', '202 504 708;702 505 308'],
        'y': ['001 205 605;803 607 409'],
        'a': ['806 603 303 105 107 309 609 807;803 809'],
        'b': ['101 109 509 807 805 503 203'],
        'm': ['109 104 303 504 509;504 703 904 909', '009 201 104;104 200 303 405 506 604 702 802 904 909', '009 001 301 403 405 501 601 801 903 909'],
        'v': ['103 509 903'],
        't': ['501 507 609 809;204 804'],
        'c': ['902 701 401 203 005 107 309 609 808', '803 602 402 203 105 107 309 609 809', '901 701 502 203 005 007 209 509 909'],
        'E': ['101 104 109;101 501 901;104 504 804;109 509 909', '901 101 109 909;104 704', '101 106 208 409 609 908;001 402 801;104 404 704',
            '101 105 107 308 509 707 909;001 201 500 800;105 304 603'],
        'F': ['109 101 901;104 704'],
        'H': ['101 109;901 909;105 905', '102 108;802 809;105 805'],
        'h': ['101 109;105 304 503 704 806 809', '101 109;106 305 504 706 709'],
        'N': ['109 101;101 909;909 901', '109 101 909 901'],
        'n': ['104 109;104 304 503 704 806 809', '109 104 304 503 704 806 809'],
        'O': ['502 302 104 007 209 509 809 907 904 702 502',
              '501 301 102 004 006 108 309 709 908 906 904 802 701 501'],
        '→': ['005 905;603 905 607', '005 905;602 905;905 608'],
        'Δ': ['501 009 909 501'],
        'π': ['103 903;403 309;703 709'],
        '√': ['005 206 309 601 901'],
        '^': ['008 501 908'],
        'θ': ['501 202 105 208 509 808 905 802 501;105 905'],
    };
    // Keep geometrical proportions; a narrow digit is not a loop, and two
    // stacked lines are not one. Resampling each segment also removes timing,
    // direction, and pen-lift order from the comparison.
    function cloud(strokes) {
        const pts = strokes.flat();
        if (!pts.length) return [];
        const minX = Math.min(...pts.map(p => p[0])), maxX = Math.max(...pts.map(p => p[0]));
        const minY = Math.min(...pts.map(p => p[1])), maxY = Math.max(...pts.map(p => p[1]));
        const scale = Math.max(maxX - minX, maxY - minY) || 1;
        const norm = p => [(p[0] - (maxX + minX) / 2) / scale, (p[1] - (maxY + minY) / 2) / scale];
        const out = [];
        for (const stroke of strokes) {
            if (!stroke.length) continue;
            let prev = norm(stroke[0]);
            out.push(prev);
            for (const pt of stroke.slice(1)) {
                const next = norm(pt);
                const count = Math.max(1, Math.ceil(Math.hypot(next[0] - prev[0], next[1] - prev[1]) * 24));
                for (let j = 1; j <= count; j++) out.push([
                    prev[0] + (next[0] - prev[0]) * j / count,
                    prev[1] + (next[1] - prev[1]) * j / count,
                ]);
                prev = next;
            }
        }
        // Uniform raster bins prevent an event-heavy corner from dominating.
        return [...new Map(out.map(p => [[Math.round(p[0] * 20), Math.round(p[1] * 20)].join(':'), p])).values()];
    }
    const signatures = Object.entries(glyphs).flatMap(([char, samples]) => samples.map(sample => [
        char, cloud(sample.split(';').map(line => line.split(' ').map(token => [+token[0], +token[2]]))),
        sample.split(';').length,
    ]));
    // Round and tall loop sketches are alternatives for the same ambiguous
    // symbol. A triangle with real corners must still compete on its shape.
    for (const ratio of [.40, .55, .67, .82, 1, 1.25, 1.55]) {
        const oval = Array.from({length: 17}, (_, i) => {
            const angle = i * Math.PI / 8;
            return [ratio * Math.cos(angle), Math.sin(angle)];
        });
        signatures.push(['O', cloud([oval]), 1]);
    }
    function distance(a, b) {
        return a.reduce((sum, p) => {
            let nearest = Infinity;
            for (const q of b) nearest = Math.min(nearest, (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2);
            return sum + nearest;
        }, 0) / a.length;
    }
    function recognize(strokes) {
        if (!strokes.length) return '';
        const points = cloud(strokes);
        if (points.length < 3) return '□';
        const scores = new Map();
        signatures.forEach(([char, sample, penCount]) => {
            const dist = (distance(points, sample) + distance(sample, points)) / 2
                + Math.abs(penCount - strokes.length) * .006;
            scores.set(char, Math.min(scores.get(char) ?? Infinity, dist));
        });
        const ranked = [...scores].sort((a, b) => a[1] - b[1]);
        const [winner, score] = ranked[0];
        // A closed handwritten loop is often shared by O, o and 0. Size and
        // vocabulary do not resolve it reliably, so ask the pupil rather than
        // silently choosing the letter in chemistry or the digit in maths.
        if (winner === 'O' || winner === '0') return '□';
        if (winner === '→') {
            // A nearby character may accidentally join two short '=' bars,
            // making the overall silhouette arrow-like. Require ink evidence
            // of a long shaft; don't change the meaning of the equation.
            const body = bounds(strokes.flat());
            const hasShaft = strokes.some(stroke => {
                const strokeBox = bounds(stroke), width = strokeBox.right - strokeBox.left;
                return width >= (body.right - body.left) * .62 &&
                    strokeBox.bottom - strokeBox.top <= width * .24;
            });
            if (!hasShaft) return '□';
        }
        return score <= 0.014 && ranked[1][1] - score >= 0.0011 ? winner : '□';
    }
    function bounds(stroke) {
        return stroke.reduce((b, [x, y]) => ({
            left: Math.min(b.left, x), right: Math.max(b.right, x),
            top: Math.min(b.top, y), bottom: Math.max(b.bottom, y),
        }), {left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity});
    }
    function lineDraft(strokes, positionedDigits = false) {
        const items = strokes.filter(s => s.length).map(stroke => ({stroke, ...bounds(stroke)}));
        const parents = items.map((_, i) => i);
        const rootOf = i => {
            while (parents[i] !== i) i = parents[i];
            return i;
        };
        for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
            const a = items[i], b = items[j];
            const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
            const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
            if (overlapX < 0) {
                const crossbarGap = (horizontal, vertical) => {
                    const width = horizontal.right - horizontal.left;
                    const height = vertical.bottom - vertical.top;
                    const midY = (horizontal.top + horizontal.bottom) / 2;
                    return width > (horizontal.bottom - horizontal.top) * 5 &&
                        height > (vertical.right - vertical.left) * 5 &&
                        midY >= vertical.top && midY <= vertical.bottom &&
                        -overlapX <= Math.min(width, height) * .045;
                };
                if (!crossbarGap(a, b) && !crossbarGap(b, a)) continue;
            }
            const narrow = Math.min(a.right - a.left, b.right - b.left);
            const short = Math.min(a.bottom - a.top, b.bottom - b.top);
            // A small side overlap is not enough to join different glyphs.
            // Crossbars/dots still join by genuine horizontal overlap, and a
            // raised digit can overhang the base without joining its strokes.
            if (overlapX >= 0 && overlapX < narrow * .025) {
                const extent = p => Math.max(p.right - p.left, p.bottom - p.top);
                const tolerance = Math.min(extent(a), extent(b)) * .055;
                const closeToInk = (p, line) => line.some((end, k) => {
                    const start = line[Math.max(0, k - 1)];
                    const dx = end[0] - start[0], dy = end[1] - start[1];
                    const t = Math.max(0, Math.min(1, ((p[0] - start[0]) * dx +
                        (p[1] - start[1]) * dy) / (dx * dx + dy * dy || 1)));
                    return Math.hypot(p[0] - start[0] - t * dx, p[1] - start[1] - t * dy) <= tolerance;
                });
                const touches = (p, q) => [p[0], p[p.length - 1]].some(end => closeToInk(end, q));
                if (!touches(a.stroke, b.stroke) && !touches(b.stroke, a.stroke)) continue;
            } else if (overlapX >= 0 && overlapX < narrow * .25 && overlapY < short * .45) continue;
            parents[rootOf(j)] = rootOf(i);
        }
        const connected = new Map();
        items.forEach((item, i) => {
            const key = rootOf(i), group = connected.get(key);
            if (!group) connected.set(key, {...item, strokes: [item.stroke]});
            else {
                group.left = Math.min(group.left, item.left);
                group.right = Math.max(group.right, item.right);
                group.top = Math.min(group.top, item.top);
                group.bottom = Math.max(group.bottom, item.bottom);
                group.strokes.push(item.stroke);
            }
        });
        const groups = [...connected.values()].sort((a,b) => a.left - b.left);
        const superscripts = '⁰¹²³⁴⁵⁶⁷⁸⁹', subscripts = '₀₁₂₃₄₅₆₇₈₉';
        const chars = groups.slice(0, 24).map(group => group.strokes.length > 8 ? '□' : recognize(group.strokes));
        return chars.map((char, i) => {
            if (!positionedDigits || !/^[0-9]$/.test(char) || !i) return char;
            const group = groups[i], prev = groups[i - 1];
            const height = prev.bottom - prev.top, digitHeight = group.bottom - group.top;
            if (!/^[a-zA-Z0-9θπΔ)]$/.test(chars[i - 1]) || height <= 0 ||
                digitHeight > height * .72 || group.left - prev.right >= height * .65) return char;
            // Only the geometry places a digit. An ordinary short digit on the
            // baseline is never made an exponent or subscript by a formula name.
            const elevated = group.bottom < prev.bottom - height * .35 &&
                group.top < prev.top - height * .12;
            const lowered = group.top > prev.top + height * .42 &&
                group.bottom > prev.bottom + height * .22 &&
                group.bottom < prev.bottom + height * .65;
            if (elevated) return superscripts[Number(char)];
            if (lowered) return subscripts[Number(char)];
            return Math.abs(group.bottom - prev.bottom) > height * .18 ? '□' : char;
        }).join('') + (groups.length > 24 ? '□' : '');
    }
    // Guides help layout; they are not hard boundaries for handwriting.
    // Keep a shallow, one-sided overhang in the same lane and never cut a
    // stroke. Large or genuinely ambiguous overlaps still require review.
    function multilineDraft(strokes) {
        const rows = [[], [], []], ambiguous = [false, false, false];
        const lane = y => Math.max(0, Math.min(rows.length - 1, Math.floor(y * rows.length)));
        for (const stroke of strokes) {
            if (!stroke.length) continue;
            const {top, bottom} = bounds(stroke), first = lane(top), last = lane(bottom);
            if (first === last) {
                rows[first].push(stroke);
                continue;
            }
            if (last === first + 1) {
                const guide = last / rows.length;
                const overhang = Math.min(guide - top, bottom - guide);
                const span = bottom - top;
                // Treat at most ~7% of a writing lane as natural overshoot,
                // and only if at least 80% of the stroke span is on one side.
                const allowance = .07 / rows.length;
                if (overhang <= allowance && overhang <= span * .20) {
                    rows[lane((top + bottom) / 2)].push(stroke);
                    continue;
                }
            }
            for (let k = first; k <= last; k += 1) ambiguous[k] = true;
        }
        return rows.map((row, i) => lineDraft(row, true) + (ambiguous[i] ? '□' : ''))
            .filter(Boolean).join('\n');
    }
    function transcribe(strokes, structure) {
        if (!strokes.length) return {first: '', second: ''};
        if (structure === 'multiline') return {first: multilineDraft(strokes), second: ''};
        if (structure !== 'fraction') return {first: lineDraft(strokes, structure === 'line'), second: ''};
        const rows = strokes.filter(s => s.length).map(stroke => ({stroke, ...bounds(stroke)}));
        const bars = rows.filter(row => row.right - row.left >= .16 &&
            row.right - row.left > (row.bottom - row.top) * 7)
            .sort((a, b) => (b.right - b.left) - (a.right - a.left));
        for (const bar of bars) {
            const above = [], below = [];
            let unclear = false;
            for (const row of rows) {
                if (row === bar) continue;
                if (row.right < bar.left - .05 || row.left > bar.right + .05) { unclear = true; break; }
                if (row.bottom < bar.top - .014) above.push(row.stroke);
                else if (row.top > bar.bottom + .014) below.push(row.stroke);
                else { unclear = true; break; }
            }
            if (!unclear && above.length && below.length) {
                // Both sides are independent writing lines; keep positioned digits.
                return {first: lineDraft(above, true), second: lineDraft(below, true)};
            }
        }
        return {first: '□', second: '□'};
    }
    function component(options = {}) {
        return {
            autoDetect: options.auto !== false,
            insertedTarget: '',
            structure: 'line',
            second: '',
            guessSecond: '',
            stemsOwnLine: 'inline',
            inkInsertError: '',
            strokes: [],
            pastInk: [],
            futureInk: [],
            pointer: null,
            recognitionTimer: null,
            manual: false,
            draft: '',
            guess: '',
            inserted: false,
            get splitInk() { return this.structure === 'fraction' || this.structure === 'power' || this.structure === 'subscript'; },
            get unknown() { return this.draft.includes('□') || (this.splitInk && this.second.includes('□')); },
            get notation() {
                const a = this.draft.trim(), b = this.second.trim();
                if (!a || this.unknown || (this.splitInk && !b)) return '';
                if (this.structure === 'multiline') return a;
                if (this.structure === 'fraction') return '(' + a + ') / (' + b + ')';
                if (this.structure === 'power') return '(' + a + ')^(' + b + ')';
                if (this.structure === 'subscript') return '(' + a + ')_(' + b + ')';
                if (this.structure === 'root') return '√(' + a + ')';
                return a;
            },
            toggleAutoDetect() {
                this.autoDetect = !this.autoDetect;
                clearTimeout(this.recognitionTimer); this.recognitionTimer = null;
                if (this.autoDetect) this.guessInk();
                else {
                    this.guess = '';
                    this.guessSecond = '';
                }
            },
            guessInk() {
                clearTimeout(this.recognitionTimer); this.recognitionTimer = null;
                this.inserted = false;
                if (!this.autoDetect || this.pointer !== null) return;
                const result = transcribe(this.strokes, this.structure);
                this.guess = result.first;
                this.guessSecond = result.second;
                if (!this.manual) this.useGuess();
            },
            // Each entry is a shallow stroke-list snapshot. Only the active
            // pointer appends points, to a new stroke that no snapshot contains.
            rememberInk() {
                this.pastInk.push(this.strokes.slice());
                if (this.pastInk.length > 80) this.pastInk.shift();
                this.futureInk = [];
            },
            restoreInk(strokes) {
                const insertedNotation = this.inserted ? this.notation : null;
                this.strokes = strokes;
                this.paintInk();
                this.guessInk();
                if (insertedNotation && this.notation === insertedNotation) this.inserted = true;
            },
            canvasKey(event) {
                if (event.defaultPrevented || event.isComposing || event.altKey ||
                    event.target !== event.currentTarget || !event.currentTarget.getClientRects().length) return;
                const key = event.key.toLowerCase();
                let action;
                if ((event.ctrlKey || event.metaKey) && key === 'z') {
                    action = event.shiftKey ? 'redoInk' : 'undoInk';
                } else if ((event.ctrlKey || event.metaKey) && !event.shiftKey && key === 'y') {
                    action = 'redoInk';
                } else if (!event.ctrlKey && !event.metaKey && !event.shiftKey && key === 'delete') {
                    action = 'clearInk';
                }
                if (!action) return;
                event.preventDefault();
                event.stopPropagation();
                this[action]();
            },
            undoInk() {
                if (this.pointer !== null || !this.pastInk.length) return;
                this.futureInk.push(this.strokes);
                this.restoreInk(this.pastInk.pop());
            },
            redoInk() {
                if (this.pointer !== null || !this.futureInk.length) return;
                this.pastInk.push(this.strokes);
                this.restoreInk(this.futureInk.pop());
            },
            clearInk() {
                if (this.pointer !== null || !this.strokes.length) return;
                this.rememberInk();
                this.restoreInk([]);
            },
            useGuess() { this.manual = false; this.inserted = false; this.draft = this.guess; this.second = this.guessSecond; },
            editDraft() { this.manual = true; this.inserted = false; },
            addKey(key) { this.editDraft(); this.draft = (this.draft + key).slice(0, 240); },
            inkPoint(event) {
                const canvas = event.currentTarget, rect = canvas.getBoundingClientRect();
                const cap = n => Math.max(0, Math.min(1, n));
                return [cap((event.clientX - rect.left) / (rect.width || 1)) * canvas.width / canvas.height,
                    cap((event.clientY - rect.top) / (rect.height || 1))];
            },
            startInk(event) {
                if (this.pointer !== null || event.button !== 0 || this.strokes.length >= 70) return;
                clearTimeout(this.recognitionTimer); this.recognitionTimer = null;
                const canvas = event.currentTarget;
                canvas.setPointerCapture(event.pointerId);
                this.rememberInk();
                this.pointer = event.pointerId;
                this.strokes = [...this.strokes, [this.inkPoint(event)]];
                this.inserted = false;
            },
            moveInk(event) {
                if (this.pointer !== event.pointerId) return;
                const stroke = this.strokes[this.strokes.length - 1];
                if (!stroke || stroke.length >= 128) return;
                const canvas = event.currentTarget, start = stroke[stroke.length - 1], end = this.inkPoint(event);
                if (Math.hypot(start[0] - end[0], start[1] - end[1]) < .004) return;
                stroke.push(end);
                this.drawInk(canvas.getContext('2d'), canvas, [start, end]);
            },
            drawInk(ctx, canvas, points) {
                ctx.beginPath(); ctx.strokeStyle = '#141924'; ctx.lineWidth = 4; ctx.lineCap = 'round'; ctx.lineJoin = 'round';
                ctx.moveTo(points[0][0] * canvas.height, points[0][1] * canvas.height);
                if (points.length === 1) ctx.lineTo(points[0][0] * canvas.height + .1, points[0][1] * canvas.height);
                else points.slice(1).forEach(point => ctx.lineTo(point[0] * canvas.height, point[1] * canvas.height));
                ctx.stroke();
            },
            paintInk() {
                const canvas = this.$refs.notationPad;
                const ctx = canvas.getContext('2d');
                ctx.clearRect(0, 0, canvas.width, canvas.height);
                this.strokes.forEach(stroke => this.drawInk(ctx, canvas, stroke));
            },
            endInk(event) {
                if (this.pointer !== event.pointerId) return;
                this.pointer = null;
                const canvas = event.currentTarget, stroke = this.strokes[this.strokes.length - 1];
                if (stroke?.length === 1) this.drawInk(canvas.getContext('2d'), canvas, stroke);
                if (this.autoDetect) this.recognitionTimer = setTimeout(() => this.guessInk(), 250);
            },
        };
    }
    root.sgStemInk = component;
    if (typeof module !== 'undefined') module.exports = {recognize, transcribe, component};
})(typeof window === 'undefined' ? globalThis : window);
