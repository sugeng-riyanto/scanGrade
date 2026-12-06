/* ScanGrade Mandarin practice. No uploads, storage, external calls, or exam integration. */
(function (root) {
    'use strict';
    const hanzi = /^\p{Script=Han}{1,32}$/u;
    const levelId = /^[0-5]$/;
    const expectedHeader = 'level\thanzi\tpinyin\tmeaning';
    // Independently authored sample exercises, not copies of the official word list.
    const samples = [
        [['你', 'nǐ', 'kamu'], ['好', 'hǎo', 'baik'], ['我', 'wǒ', 'saya'], ['一', 'yī', 'satu'], ['二', 'èr', 'dua'], ['三', 'sān', 'tiga']],
        [['你好', 'nǐ hǎo', 'halo'], ['谢谢', 'xiè xie', 'terima kasih'], ['今天', 'jīn tiān', 'hari ini'], ['喝水', 'hē shuǐ', 'minum air'], ['是学生', 'shì xué sheng', 'adalah murid'], ['我爱妈妈', 'wǒ ài mā ma', 'saya menyayangi ibu']],
        [['从这里走', 'cóng zhè lǐ zǒu', 'jalan dari sini'], ['买一件衣服', 'mǎi yí jiàn yī fu', 'membeli sepotong pakaian'], ['早点儿起床', 'zǎo diǎnr qǐ chuáng', 'bangun sedikit lebih awal'], ['等公共汽车', 'děng gōng gòng qì chē', 'menunggu bus'], ['再说一次', 'zài shuō yí cì', 'katakan sekali lagi'], ['一起打篮球', 'yì qǐ dǎ lán qiú', 'main basket bersama']],
        [['提高水平', 'tí gāo shuǐ píng', 'meningkatkan kemampuan'], ['照顾家人', 'zhào gù jiā rén', 'merawat keluarga'], ['记住这个办法', 'jì zhù zhè ge bàn fǎ', 'ingat cara ini'], ['遇到困难', 'yù dào kùn nan', 'menghadapi kesulitan'], ['认真地回答', 'rèn zhēn de huí dá', 'menjawab dengan sungguh-sungguh'], ['发现问题', 'fā xiàn wèn tí', 'menemukan masalah']],
        [['解释原因', 'jiě shì yuán yīn', 'menjelaskan alasan'], ['减少浪费', 'jiǎn shǎo làng fèi', 'mengurangi pemborosan'], ['适应新的环境', 'shì yìng xīn de huán jìng', 'beradaptasi dengan lingkungan baru'], ['总结学习经验', 'zǒng jié xué xí jīng yàn', 'merangkum pengalaman belajar'], ['尊重不同的意见', 'zūn zhòng bù tóng de yì jiàn', 'menghormati pendapat yang berbeda'], ['保持联系', 'bǎo chí lián xì', 'tetap berhubungan']],
        [['承担责任', 'chéng dān zé rèn', 'memikul tanggung jawab'], ['分析现象', 'fēn xī xiàn xiàng', 'menganalisis fenomena'], ['采取措施', 'cǎi qǔ cuò shī', 'mengambil langkah'], ['提出合理的建议', 'tí chū hé lǐ de jiàn yì', 'mengajukan saran yang masuk akal'], ['评估长期影响', 'píng gū cháng qī yǐng xiǎng', 'menilai dampak jangka panjang'], ['考虑具体情况', 'kǎo lǜ jù tǐ qíng kuàng', 'mempertimbangkan keadaan yang sebenarnya']]
    ].flatMap((entries, level) => entries.map(([word, pinyin, meaning]) => ({level, word, pinyin, meaning})));

    function normalize(value) {
        return value.toLowerCase().replace(/u:|ü/g, 'v').normalize('NFD')
            .replace(/u\u0308/g, 'v').replace(/\p{Mark}/gu, '')
            .replace(/['’\s-]/g, '').replace(/[1-5]/g, '');
    }

    function parseTsv(value) {
        const [header, ...lines] = value.replace(/^\uFEFF/, '').trimEnd().split(/\r?\n/);
        if (header !== expectedHeader) throw Error('Header harus: level, hanzi, pinyin, meaning (dipisah Tab).');
        const rows = [], seen = new Set();
        for (const [i, line] of lines.entries()) {
            if (!line.trim()) continue;
            const parts = line.split('\t').map(part => part.trim());
            const [level, word, pinyin, meaning] = parts;
            if (rows.length >= 5000 || parts.length !== 4 || !levelId.test(level)
                || !hanzi.test(word) || !pinyin || pinyin.length > 100
                || !/^[a-z]+$/.test(normalize(pinyin)) || !meaning || meaning.length > 180) {
                throw Error('Periksa format atau batas data pada baris ' + (i + 2) + '.');
            }
            const key = [level, word, pinyin].join('\t');
            if (seen.has(key)) throw Error('Data duplikat pada baris ' + (i + 2) + '.');
            seen.add(key);
            rows.push({level: Number(level), word, pinyin, meaning});
        }
        if (!rows.length) throw Error('Daftar kosakata kosong.');
        return rows;
    }

    function lookup(rows, level, query) {
        const clean = query.trim();
        const key = normalize(clean);
        return rows.filter(row => row.level === level && (!clean ||
            row.word.includes(clean) || (key && normalize(row.pinyin).includes(key)) ||
            row.meaning.toLowerCase().includes(clean.toLowerCase())));
    }

    if (typeof module === 'object' && module.exports) {
        module.exports = {parseTsv, lookup, normalize, samples};
        return;
    }
    const panel = root.document.querySelector('[data-hsk-practice]');
    if (!panel) return;
    const get = id => panel.querySelector('#hsk-' + id);
    const doc = panel.ownerDocument;
    const list = get('list'), level = get('level'), query = get('query'), results = get('results');
    const answer = get('answer'), syllable = get('syllable'), candidates = get('candidates');
    let rows = samples, current = null, page = 0, past = -1, keyPage = 0, fileSeq = 0;
    const pageSize = 20;

    function cell(value, lang) {
        const span = doc.createElement('span');
        span.textContent = value;
        if (lang) span.lang = lang;
        return span;
    }

    function render() {
        const matching = lookup(rows, Number(level.value), query.value);
        const pages = Math.max(1, Math.ceil(matching.length / pageSize));
        page = Math.min(page, pages - 1);
        list.replaceChildren();
        for (const row of matching.slice(page * pageSize, (page + 1) * pageSize)) {
            const item = doc.createElement('li');
            item.append(cell(row.word, 'zh-Hans'), cell(row.pinyin, 'zh-Latn'), cell(row.meaning));
            list.append(item);
        }
        results.textContent = matching.length ? matching.length + ' entri · Halaman ' + (page + 1) + ' dari ' + pages :
            'Tidak ada entri yang cocok.';
        get('prev').disabled = page === 0;
        get('more').disabled = page + 1 >= pages;
        get('practice').disabled = !rows.some(row => row.level === Number(level.value));
    }

    function resetQuiz() {
        past = -1;
        current = null;
        get('exercise').hidden = true;
        get('practice').textContent = 'Mulai latihan';
        get('prompt').textContent = '';
        get('feedback').textContent = '';
        answer.value = '';
        syllable.value = '';
        renderKeys(true);
    }

    function renderKeys(reset) {
        if (reset) keyPage = 0;
        const index = root.SGOfflinePinyin;
        const key = normalize(syllable.value.trim());
        const valid = /^[a-z]{1,8}$/.test(key);
        const keys = valid && index && Object.prototype.hasOwnProperty.call(index, key) ? Array.from(index[key]) : [];
        candidates.replaceChildren();
        for (const char of keys.slice(keyPage * 12, (keyPage + 1) * 12)) {
            const button = doc.createElement('button');
            button.type = 'button';
            button.lang = 'zh-Hans';
            button.textContent = char;
            button.addEventListener('click', () => {
                const start = answer.selectionStart, end = answer.selectionEnd;
                if (answer.value.length - (end - start) + char.length > answer.maxLength) return;
                answer.setRangeText(char, start, end, 'end');
                syllable.value = '';
                syllable.focus();
                renderKeys(true);
            });
            candidates.append(button);
        }
        get('key-count').textContent = syllable.value && !keys.length ? 'Tidak ada pilihan. Masukkan satu suku kata.' :
            (keys.length ? keys.length + ' pilihan aksara' : '');
        get('key-prev').hidden = keyPage === 0;
        get('key-more').hidden = (keyPage + 1) * 12 >= keys.length;
    }

    get('prev').addEventListener('click', () => { page--; render(); });
    get('more').addEventListener('click', () => { page++; render(); });
    query.addEventListener('input', () => { page = 0; render(); });
    syllable.addEventListener('input', event => { if (!event.isComposing) renderKeys(true); });
    syllable.addEventListener('compositionend', () => renderKeys(true));
    syllable.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) event.preventDefault();
    });
    get('key-prev').addEventListener('click', () => { keyPage--; renderKeys(false); });
    get('key-more').addEventListener('click', () => { keyPage++; renderKeys(false); });
    level.addEventListener('change', () => { page = 0; query.value = ''; resetQuiz(); render(); });
    get('practice').addEventListener('click', () => {
        const pool = rows.filter(row => row.level === Number(level.value));
        if (!pool.length) return;
        const old = past;
        resetQuiz();
        past = (old + 1) % pool.length;
        current = pool[past];
        get('prompt').textContent = current.pinyin + ' · ' + current.meaning;
        get('exercise').hidden = false;
        get('practice').textContent = 'Soal berikutnya';
        get('reference').open = false;
        answer.focus();
    });
    get('exercise').addEventListener('submit', event => {
        event.preventDefault();
        if (!current) return;
        get('feedback').textContent = !answer.value.trim() ? 'Masukkan aksara dulu.' :
            answer.value.normalize('NFC').trim() === current.word ? 'Tepat! Pilih Soal berikutnya untuk lanjut.' :
                'Belum tepat. Coba lagi, atau lihat aksaranya.';
    });
    get('reveal').addEventListener('click', () => {
        if (!current) return;
        get('feedback').replaceChildren(cell('Jawaban: '), cell(current.word, 'zh-Hans'));
    });
    get('file').addEventListener('change', async event => {
        const file = event.target.files[0], seq = ++fileSeq;
        if (!file) return;
        try {
            if (file.size > 1000000) throw Error('Ukuran maksimal 1 MB.');
            const data = parseTsv(await file.text());
            if (seq !== fileSeq) return;
            rows = data;
            level.value = String(data[0].level);
            page = 0;
            query.value = '';
            resetQuiz();
            get('file-status').textContent = data.length + ' entri dipakai dari file ini. File tidak diunggah.';
            render();
        } catch (error) {
            if (seq === fileSeq) get('file-status').textContent = 'Daftar tidak diganti. ' + error.message;
        } finally {
            if (seq === fileSeq) event.target.value = '';
        }
    });
    get('reset').addEventListener('click', () => {
        ++fileSeq;
        get('file').value = '';
        rows = samples;
        page = 0;
        query.value = '';
        get('file-status').textContent = 'Daftar contoh ScanGrade dipakai.';
        resetQuiz();
        render();
    });
    renderKeys(true);
    render();
    panel.dataset.ready = 'yes';
})(typeof window !== 'undefined' ? window : globalThis);
