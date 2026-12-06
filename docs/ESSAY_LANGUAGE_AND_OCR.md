# Essay language, ink, and photo transcription

- **Student essay text:** The answer-language selector changes the in-app
  keyboard, not the OS keyboard, exam language, or recorded answer. Arabic uses
  RTL while Indonesian, English, and Mandarin use LTR. The Mandarin panel
  suggests Simplified Chinese characters for one toneless Pinyin syllable at a
  time; it is not a phrase predictor. A device's native IME can still be used.
- **Student Math / Physics pad:** Write one symbol in each numbered box. A
  draft is assembled locally as each stroke finishes; uncertain glyphs stay
  marked for correction. Visually identical crosses are intentionally not
  guessed as either x or multiplication. The palettes and freely editable
  draft are available without handwriting. The pad does not solve equations,
  translate, interpret arbitrary symbols, or recognize stacked fractions or
  matrices. Use slash notation, Unicode, or the regular drawing canvas for
  complex work. Inserting the draft uses the ordinary answer and autosave;
  uninserted scratch strokes do not count as an answer or survive a reload.
- **Teacher paper photos:** Choose the OCR language on upload or retry a
  single photo. The subject option uses the exam subject as a hint, not image
  language detection. The original remains private. A teacher can inspect the
  photo and correct its text. Export includes the original, using teacher-
  reviewed text in preference to the OCR draft. The draft is not a grade.
  OCR works best on clear printed text; cursive, complex notation, and poor
  images need review. It uses local Tesseract, never a cloud OCR service.

## Release checks

Provision the local Tesseract models for `eng`, `ind`, `ara`, and `chi_sim`
in the image or isolated environment before verification. Confirm with
`tesseract --list-langs`. A missing model is reported to the teacher instead of
falling back silently to another language; the original and manual text
correction remain usable.

Use synthetic papers only. Exercise a multilingual essay and a canvas-only
essay in portrait and landscape; test Arabic direction, Mandarin candidates
and native IME, switching questions, correction, autosave/reload, and the
teacher's rendering. Try stylus and touch in Safe Exam Browser on actual
school devices. Exercise multilingual printed OCR and mixed handwriting, then
check that the grading ZIP contains the unchanged originals and reviewed
Markdown with correct scope. The normal signed isolated performance gate
still governs promotion to production.

### Read-only operator preflight

Run this with the same executable path and Tesseract language-data configuration
as the ScanGrade service. On an isolated host while setting up OCR:

```sh
python deploy/check_essay_release.py --ocr-only
```

On the release host, once the authorized isolated runner has produced and the
operator has imported signed evidence for the exact candidate:

```sh
python deploy/check_essay_release.py --candidate <full-40-character-candidate-sha>
```

A language must report `loads`, not merely appear in a list. The full check
must also report `isolated_evidence: verified`. The checker uses the installed
verifier and exits nonzero when any selected check fails. It cannot create
evidence, start a deployment, or make public requests. `--ocr-only` verifies
only that models load. It does not establish recognition accuracy or production
readiness. Use the SHA the release runner is actually verifying, not an earlier
PR-head SHA whose code was later merged differently.

If evidence is missing or rejected, keep production on the last healthy
release. Follow the [isolated performance runbook](ISOLATED_PERFORMANCE_GATE_PROPOSAL.md)
rather than relaxing the gate or running a capacity probe against production.
After normal deployment, check that `/health` reports the expected full
commit and a uniform worker set. If planned exams or the quiet window block
changes, leave the normal freeze in place.
