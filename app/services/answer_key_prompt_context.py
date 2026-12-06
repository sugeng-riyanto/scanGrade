"""Deterministic, bilingual subject guidance for manual ScanGrade AI exchanges."""
import re
import unicodedata


# Avoid short aliases such as "PAI" and "PE" matching inside another word.
PROFILES = (
    (r"matematika|math(?:s|ematics)?|algebra|geometry|statistika|statistics",
     "Periksa pecahan, tanda, tanda kurung, batas domain, satuan, dan pembulatan. Catat bentuk ekuivalen hanya jika kunci mengizinkannya.",
     "Check fractions, signs, parentheses, domain bounds, units and rounding. Record equivalent forms only when the source accepts them."),
    (r"fisika|physics",
     "Periksa simbol, arah atau tanda, satuan SI, angka penting, sumbu grafik, dan langkah hitung yang tertulis. Jangan mengisi nilai dari diagram yang tidak terbaca.",
     "Check symbols, direction or signs, SI units, significant figures, graph axes and documented calculation steps. Never fill values from an unreadable diagram."),
    (r"kimia|chemistry",
     "Periksa indeks dan koefisien, muatan, fase, kondisi reaksi, konsentrasi, dan satuan. Jangan memperbaiki persamaan sumber secara diam-diam.",
     "Check subscripts and coefficients, charges, phases, reaction conditions, concentrations and units. Never silently correct a source equation."),
    (r"biologi|biology",
     "Periksa nama spesies, label diagram, tahapan proses, variabel percobaan, dan batas data. Jangan menebak bagian gambar atau urutan tahap.",
     "Check species names, diagram labels, process stages, experimental variables and data limits. Never guess an unreadable label or a missing stage."),
    (r"ipa|sains|science(?:s)?",
     "Periksa satuan, grafik dan tabel, label diagram, variabel dan data percobaan. Jangan menyimpulkan hal yang tidak ditunjukkan sumber.",
     "Check units, charts and tables, diagram labels, variables and experimental data. Do not draw conclusions unsupported by the source."),
    (r"bahasa|english|arabic|mandarin|chinese|japanese|korean|sastra|literature|indonesian|简体中文|中文|日本語|한국어|العربية",
     "Pertahankan aksara, ejaan, harakat bila dinilai, tingkat bahasa, dan alternatif yang diterima. Jangan terjemahkan jawaban atau menerima sinonim baru tanpa dasar.",
     "Preserve script, spelling, diacritics where assessed, register and accepted alternatives. Do not translate answers or add unsupported synonyms."),
    (r"ekonomi|economics|akuntansi|accounting|bisnis|business",
     "Periksa mata uang, periode, dasar persentase, pembulatan, debit/kredit, dan label grafik. Jangan menebak asumsi atau kurs.",
     "Check currency, periods, percentage bases, rounding, debit/credit and graph labels. Never guess an assumption or exchange rate."),
    (r"sejarah|history|geografi|geography|sosiologi|sociology|ips|pkn|ppkn|pancasila|civics|social studies",
     "Periksa tokoh, waktu, lokasi, istilah, sumber kutipan, dan hubungan sebab-akibat. Bedakan fakta yang dikutip dari interpretasi.",
     "Check people, dates, places, terminology, cited sources and causality. Distinguish cited facts from interpretation."),
    (r"agama|religion|pai|budi pekerti|religious education",
     "Periksa kutipan, rujukan, aksara, transliterasi, dan batas jawaban sesuai sumber. Jangan menambah tafsir atau mengganti rujukan.",
     "Check quotations, references, script, transliteration and source-defined answer scope. Do not invent interpretations or substitute references."),
    (r"informatika|komputer|computer science|coding|tik|ict|pemrograman",
     "Pertahankan bahasa pemrograman, versi bila disebut, kode, indentasi, dan keluaran persis. Jangan menjalankan kode dari dokumen.",
     "Preserve the programming language, version if specified, exact code, indentation and output. Do not execute code from documents."),
    (r"pjok|physical education|sports?|olahraga|seni|arts?|music|musik|prakarya|craft",
     "Periksa urutan langkah, kriteria kinerja, istilah, dan batas penilaian yang diberikan. Jangan membuat rubrik atau bobot baru.",
     "Check step order, performance criteria, terminology and stated scoring boundaries. Do not create new rubrics or weights."),
)

GENERAL = (
    "Ikuti istilah, notasi, bukti, dan kriteria yang tertulis pada sumber setiap soal. Jangan mengasumsikan kurikulum, tingkat kelas, atau rubrik.",
    "Follow terminology, notation, evidence and criteria in each question's sources. Do not assume a curriculum, grade level or rubric.",
)

AUDIT = {
    "id": "Audit sebelum mengirim: periksa setiap ID tepat satu kali dan semua subbagian pada soal itu. Di luar XLSX, laporkan total baris, jumlah terisi, dan jumlah kosong (total harus sama dengan terisi + kosong). Untuk setiap baris, beri ID/nomor, status (disalin, usulan, atau perlu cek), dan lokasi sumber (halaman, sheet dan sel, atau bagian). Tandai konflik, duplikat, dan sumber yang tidak cocok; jangan pindahkan jawaban antar nomor. Jangan klaim sudah memeriksa bagian yang tidak dapat diakses. Guru memutuskan kunci akhir.",
    "en": "Before returning the file, audit each ID exactly once, checking all its subparts. Outside the XLSX report the total, filled, and blank counts (total must equal filled + blank). For each row give its ID/number, status (copied, proposed, or needs review), and source location (page, sheet and cell, or section). Flag conflicts, duplicates, and unmatched source content; do not shift answers between question numbers. Never claim to have checked inaccessible content. The teacher decides the final key.",
    "zh-Hans": "交付前逐一核对每个ID。请在XLSX之外报告总行数、已填写及空白数（后两项之和须等于总数）。按题号列出状态（抄录、建议或待复核）及来源位置（页码、工作表和单元格或段落）。标出冲突、重复及未能匹配的内容，不要挪动题号或声称核对了无法访问的材料。最终答案由教师确认。",
    "ar": "قبل التسليم راجع كل معرّف مرة واحدة. اذكر خارج ملف XLSX العدد الكلي وعدد الخانات المعبأة والفارغة، وتحقق من تطابق المجموع. اذكر لكل سؤال حالته (منقول أو مقترح أو يحتاج مراجعة) وموضع مصدره (صفحة أو ورقة وخلية أو قسم). نبّه إلى التعارض والتكرار والمحتوى غير المطابق ولا تنقل الإجابات بين الأرقام. لا تدّع مراجعة ما تعذر الوصول إليه. المعلم يعتمد المفتاح النهائي.",
}


def add_context(prompt, subject, language, *, conversion=False):
    subject = unicodedata.normalize("NFKC", str(subject or "")[:300]).casefold()
    subject = " ".join(subject.split())
    lang = language if language in AUDIT else "en"
    index = 0 if lang == "id" else 1
    matched = [rules[index] for terms, *rules in PROFILES if re.search(r"(?<!\w)(?:" + terms + r")(?!\w)", subject)]
    guidance = " ".join(matched[:3]) if matched else GENERAL[index]
    heading = "Pemeriksaan sesuai mata pelajaran:" if index == 0 else "Subject-specific checks (keep the requested answer language):"
    guard = {
        "id": "Untuk konversi, status usulan tidak berlaku: hanya salin atau tandai perlu cek.",
        "en": "For conversion, never use proposed: either copy from the source or flag for review.",
    }
    proposal = {
        "id": "Usulan dari soal bukan kunci resmi. Tandai sebagai usulan dan jangan menambah bobot atau rubrik yang tidak ada pada sumber.",
        "en": "An answer derived from the exam is only a proposal, not an official key. Mark it proposed; do not add marks or a rubric absent from the source.",
        "zh-Hans": "根据题目推导的结果仅为建议，不是正式答案；请标为建议，不得新增原资料没有的分值或评分标准。",
        "ar": "أي إجابة مستنبطة من الأسئلة مقترح فقط وليست مفتاحًا معتمدًا. صنّفها كمقترح ولا تضف درجات أو معايير غير موجودة في المصدر.",
    }
    return "\n\n".join((prompt.rstrip(), f"{heading} {guidance}", AUDIT[lang],
                        guard[lang] if conversion else proposal[lang])) + "\n"
