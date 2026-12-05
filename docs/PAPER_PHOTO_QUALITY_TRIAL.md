# Paper-photo quality trial (offline only)

Do not replace, publish or delete original photos based on this trial. It has no
production route, database access, storage writes or grading action. Use
synthetic data or an explicitly approved, de-identified sample.

`app.services.paper_photo_quality_trial.compare` returns an optional JPEG
candidate for manual A/B comparison. It keeps color, corrects EXIF orientation,
does not upscale, drops private metadata in the candidate, and skips cases
where savings are small. If given an OCR callback, it compares the source and
candidate drafts without normalizing away case, powers, subscripts or signs.
Agreement alone is not evidence that either draft is correct.

## Preliminary measured results

- 12 synthetic printed A4 pages across Indonesian, English, Arabic and
  Simplified Chinese. Median JPEG size fell from 2223.5 KiB at quality 96 and
  3508 px to 181 KiB at quality 82 and 2400 px in the original pilot. WebP 82
  at 2400 px reached 36 KiB median but Arabic results were less consistent.
  The initial pilot used default JPEG chroma settings, not this trial's
  explicit color-preserving 4:4:4 profile; remeasure sizes for this helper.
- Tesseract matched the printed Indonesian, English and Simplified Chinese
  text on those samples, but Arabic varied and STEM lines lost signs/indices.
- Offline PP-FormulaNet_plus-S recognized several printed exercises, but
  dropped the base x from one resized JPEG exponent and misread a chemical
  reaction even from PNG. This does not establish handwriting accuracy or
  capacity on the product server.

## Next acceptance check

Compare photographs containing small actual pen-like strokes, multi-column
workbooks, fractions, exponents, charge and reaction symbols, decimals, graphs
and mixed Latin/Arabic/Mandarin. Score against a human reference twice: literal
critical symbols and teacher readability, not just average OCR character error.
Retain color and retain the more legible original when uncertain. Test chart
axes and highlighting. Do not set a hard universal file-size target.
Run any optional FormulaNet crop experimentation in a private isolated process,
separate from exam traffic; no automatic grading and no third-party photo
transfer. Missing/uncertain results remain manual review, not zero marks.
