# Paper answers: retain learning results, not disposable images

Status: proposed, disabled. This policy is for ScanGrade paper-answer photos, not
ScanMeet's day-31 room retention. Do not delete existing files under this proposal.

## Durable result first

1. Keep the official score, teacher feedback, approved answer transcription, rubric
   version and a copy of the student-facing correction in the correct submission.
   Keep the report usable without the original photograph. A draft OCR transcript
   or an AI suggestion is not a result. A page that cannot be transcribed (for example
   a physics graph or an unreadable derivation) needs teacher review or a retention
   hold; never infer or invent its content to meet a cleanup deadline.
2. Publish only to the authorized pupil. Record that the exact report version was
   published and that the same pupil opened it in ScanGrade. "Sent" alone does not
   prove the pupil received it. An older view does not acknowledge an updated report.
3. Before scheduling deletion, validate that the persisted report can be rendered
   without the original, the school policy is enabled, the configured grace period
   has elapsed, and there is no teacher hold or open review/appeal. Leave unviewed
   results alone. The grace interval still needs confirmation; seven days from the
   pupil's first opening of the final version is the proposed default.

## Cleanup boundaries

- Record the exact submission, school, report version and private object references.
  Recheck those and the hold before each deletion; never purge by shared filename or
  a bucket-wide prefix. Do not change another pupil's files or a replacement revision.
- Remove only the originals and their disposable thumbnails, OCR intermediates, and
  matching cache entries. Private results and photos must not be in a shared CDN
  cache. Existing signed URLs should be short-lived and orphaned previews must not be
  accessible after cleanup. Do not flush Redis, Linux page cache or unrelated data.
- Track confirmed storage deletion separately from report publication. If storage
  fails, retry idempotently and keep the item pending; a missing object is success
  only for the exact scheduled object. Keep a minimal non-content deletion audit.
- The score and reviewed report remain accessible. Do not claim the original photo,
  ink over paper or an exact image ZIP can be regenerated after deletion. Tell the
  teacher before deletion and allow an authorized download or hold if necessary.
- Start opt-in in isolated staging. Storage replicas/backups may have a separate
  retention policy; verify it before making a permanent-erasure promise.

## Ship tests

Use synthetic pupils only to check wrong school/student, changed report/attachment
revision, unviewed result, appeal/hold, failure then retry, duplicate job,
successful purge with report still readable, and no broad cache invalidation.
Verify math/physics and multilingual results render correctly without the originals.
