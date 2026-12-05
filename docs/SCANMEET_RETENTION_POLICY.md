# ScanMeet: day-30 notice, day-31 deletion

Draft runtime integration. Migration 090, archive index/download, private notice outbox/indicator, and worker cleanup are implemented, but SCANMEET_ARCHIVE_RETENTION_ENABLED remains off. Existing rooms are not enrolled. Do not change current deployments until dedicated staging proves the full lifecycle including cache and backup restore.

## Scope and timing

Only explicitly enrolled rooms. Use the verified end timestamp, not the time of a read, download, or edit. Day 30 is end + 30 elapsed days, when one in-app backup reminder is due for each recipient who can still download something. Day 31 is end + 31 elapsed days, when reads must end and server-managed copies must be deleted, regardless of role, notice status, or backup status. Missing, naive, or inconsistent timestamps must never drive deletion.

Scope: chat, shared files, board drafts and results, attendance, generated exports, notices, and managed cache objects. Backup rights never increase. Participants keep only their allowed room content and published board view; attendance export remains host/co-host only. School or platform admins do not get a content bypass. Do not send external notices. Recheck room role and school membership at notice and download time, and do not include chat or attendance information in the notice.

## Integration gates

- Enroll before room close, with no retrospective activation. Authenticate archive routes by room and school. Reject reads at expiry even if physical cleanup is still retrying.
- Put one in-app notice per room, recipient, and deadline using a transactional uniqueness rule. Don't queue a notice after expiry. Keep audit metadata minimal and free of content.
- Test bounded idempotent deletion against isolated multi-school fixtures, including DB rows, files, previews, exports and service-managed cache. Private user content must use no-store and must not persist in a service worker. Test source-specific cache eviction and restore filtering; old backups must not revive expired content. External and already-downloaded copies remain outside the service's control.
- ScanMeet does not archive audio/video, recordings, or YouTube stream keys. No auto-upload. Host-held files and YouTube archives stay outside the service.
- Do not turn this policy on until dedicated staging proves tenant isolation, reminders, expiry, cleanup of managed copies and restore behavior. No destructive testing against real rooms, students or Exam Live.

## One room ZIP

Generate on authenticated request from one complete consistent room snapshot, with no persisted bundle. Attach one file named like ScanMeet_Arsip_Rapat-Guru_2026-12-04_2000-WIB.zip. Include a generated index, chat export, each permitted shared file, published board PDF and attendance in XLSX/PDF when permitted. Never list denied items in the index. Enforce tenant and per-item membership twice: before opening a source and again at archive response time. Return private no-store, never public/cacheable URLs. No downloads at day 31 regardless of cache state or role. If a permitted row is missing, invalid, or crosses a size limit, do not signal that a partial archive is complete. The authenticated ScanMeet archive route now uses this builder. Older separate reports retain their original constraints; use the single ZIP for the enrolled archive window. A notice indicator appears in ScanMeet while an authorized private outbox record is current.
