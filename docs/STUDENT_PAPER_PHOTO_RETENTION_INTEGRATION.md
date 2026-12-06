# Student paper photos: preview and retention integration

The student dashboard's Exam Results link already opens the released result detail.
This preview puts photo links there, not on the main dashboard or any shared
report. Set both `STUDENT_PAPER_PHOTOS_PREVIEW=True` and an explicit
`STUDENT_PAPER_PHOTOS_PREVIEW_SCHOOLS` collection of **synthetic school IDs**
in the isolated staging app config. Neither value is configured by default.
Do not enable on real schools before the following policy integration. The
notice describes the intended rule and says deadlines and automatic removal
are not active. Preview images are metadata-free copies built on demand, never
persisted. Teacher review originals are unchanged.

## Isolated publication-proof component

`app/services/paper_photo_publication_proof.py` builds a deterministic minimum
report snapshot from the exact pupil-scoped, released submission, approved
transcripts and scoped photo inventory. Out-of-scope, duplicate or malformed keys
and missing reviewed transcripts reject the whole snapshot. The report serializes
without image keys, raw OCR or teacher ink; changes to ink still invalidate the
photo revision. It needs separate verified durability because text alone may not
preserve a graph or a correction written over the image. Its scheduled-view
adapter is exercised with synthetic data and composes with the shared
`FinalReportPublication` planner from #144; it is not connected to a live route.
An unmatched, missing, or held record gives no scheduled view.

## Persist the final revision and actual teacher publication time

Before production enablement:

1. Capture a pupil-readable final result snapshot on the teacher's authorized
   publish action. Keep official score, approved feedback and transcriptions,
   rubric revision and accessible correction independent of images. Record
   `school_id`, `exam_id`, `submission_id`, `student_id`, immutable
   `report_revision`, and `photo_revision` (digest of exact authorized object
   keys, order and scope). Verify existing historical photos before pupil
   sharing.
2. In the same transaction that publishes that revision, set `published_at`
   from the database UTC clock. Use a unique publication key on submission and
   both revisions; retries return the true original timestamp rather than
   extend the window. A deliberate, materially changed published revision owns
   a distinct timestamp and exact photo scope. Saving a draft, grading,
   correcting a typo without publication, opening the pupil result, and
   downloading an image/ZIP are not publication events. Never fall back to
   `graded_at`, client timestamps, or the current time when an actual teacher
   publication record is missing. Do not infer a schedule for legacy rows.
3. Give the record to #144's shared revision-bound publication planner. The
   same authoritative cutoff drives pupil and teacher notices, private images,
   teacher ZIP and the eventual worker. Accept school opt-in, verification that
   the durable result renders, and explicit hold/appeal state only from trusted
   records. A pupil page may show a date only when the publication record and
   current result/photo revisions validate. Show the actual date and time,
   with the school's timezone when configured.
4. Photo and teacher ZIP downloads stay available for 21 elapsed days from
   teacher publication. Begin reminders 72 hours before cutoff (day 19);
   close downloads at the exact cutoff (start of day 22) even if scoped storage
   cleanup retries. Holds and republishes need an explicit state; do not reuse
   an old cutoff for a replacement. Reading the result for the first time after
   the cutoff cannot restart the clock.
5. Test actual pupil and teacher browser access with synthetic accounts: wrong
   pupil/school, old token after replacement, unpublish, publish vs save/mark,
   repeat and concurrent publish, missing/legacy publication timestamp, late
   first pupil visit, reminder boundary, day-21 ZIP, day-22 denial including
   direct URL, hold, clock zone, and final result still visible with private
   objects removed. Verify exact-key-only deletion and cache/backup behavior
   before any production purge. Rollback disables the preview and scheduler,
   not the underlying final result.

This slice does not persist publication records, offer actual deadline dates,
close ZIP downloads, or remove data. It does not alter the copy-prompt work in
#145.
