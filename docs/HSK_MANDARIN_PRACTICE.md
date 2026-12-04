# Mandarin practice and keyboard coverage

ScanGrade's independent practice page is `/latihan/mandarin`. It provides 36
ScanGrade sample drills across six bands: Pra-HSK (an informal starting level)
and HSK 1–5. This is not an official mock exam or a full vocabulary collection.
The public [HSK 3.0 overview](https://www.chinesetest.cn/HSK?lang=en) is the
reference. Do not add this practice page or its study lists to any active
assessment template. The existing in-exam keyboard is unchanged.

Schools may load their own UTF-8 TSV, with the columns
`level`, `hanzi`, `pinyin`, and `meaning`, using the downloadable example.
The selected file replaces the starter rows for the current page only; nothing
is sent to the server or written to local or session storage. There is no
student tracking. The same Pinyin character chooser is used for writing
practice and also accepts typed answers from a native IME.

## Verification

A local coverage comparison used the November 2025 HSK 3.0 syllabus
transcription at `https://github.com/chelsea6502/hsk-2025-data`. The input files
are not distributed. Run `python deploy/audit_hsk_pinyin.py recognition.tsv
writing.tsv vocabulary.tsv` against the corresponding TSV files
(`hanzi_recognition.tsv`, `hanzi_writing.tsv`, `vocabulary.tsv`).
The output fingerprints each input and checks level counts. For levels 1–5
the comparison found zero missing Hanzi across recognition, writing, and
vocabulary rows (3,600 cumulative rows at HSK 5). This tests character
availability through at least one reading; it does not validate every
pronunciation, certify the transcription, support whole-word composition, or
imply HSK certification.
