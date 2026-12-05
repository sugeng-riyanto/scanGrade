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

## Persist the exact release and first opening

Before production enablement:

1. Capture a pupil-readable final result snapshot before marking a revision
   published. Keep official score, approved feedback and transcriptions, rubric
   revision and the accessible correction independent of images. Record
   `school_id`, `exam_id`, `submission_id`, `student_id`, immutable
   `report_revision`, and `photo_revision` (digest of exact authorized object
   keys, order and scope). Verify existing historical photos before pupil
   sharing; do not backdate a receipt.
2. Persist `opened_at` as server UTC the first time the authenticated owning
   pupil opens this **visible** revision. Do not count a preview/prefetch,
   teacher read, print, image fetch or failed page. Use a short-lived,
   server-signed receipt token from the visible result, an owner-only CSRF
   protected acknowledgement, and a unique receipt key on submission and both
   revisions. Recheck current publication, ownership and school in the
   transaction and insert once; repeats must return the original timestamp.
3. Convert the persisted record to #144's `FinalReportReceipt`. The shared
   planner takes server-side school opt-in, verification that the durable result
   renders, and an explicit absence of holds or appeals. Use exactly one
   authoritative deadline for pupil and teacher notices, private images, the
   ZIP endpoint and the eventual worker. The pupil page may render an actual
   date only when that record and current revision both validate. Show the
   actual date and time with its timezone (school timezone if configured).
4. For 21 elapsed days from the first opening, permit pupil photo and teacher
   ZIP downloads. Begin reminders 72 hours before the cutoff (day 19). At the
   exact cutoff (start of day 22), deny downloads using the same server guard
   even if storage cleanup retries. Fail closed on an unavailable authoritative
   schedule, not on a generic placeholder deadline. Holds and reopening after a
   new published revision need an explicit state; never silently reuse a stale
   deadline or delete a replacement.
5. Test actual pupil and teacher browser access with synthetic school accounts:
   wrong pupil/school, old token after replacement, unpublish, first view vs
   prefetch, concurrent acknowledgement, reminder boundary, day-21 ZIP,
   day-22 denial including direct URL, hold, clock zone, and result still visible
   with private objects removed. Separately verify exact-key-only deletion
   and cache/backup behavior before any production purge. Rollback disables the
   preview and scheduler, not the underlying final result.

This slice does not persist receipts, offer actual deadline dates, close ZIP
downloads, or remove data. It does not alter the copy-prompt work in #145.
