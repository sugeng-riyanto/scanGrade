# ScanMeet public adult guest identity (dark foundation)
Only for explicitly allow-listed public-event sponsors. This revision implements
the storage and application primitives, not browser routes or email delivery.
Do not enable public pilot features from this migration.

- Keep this identity outside ScanGrade accounts and school profiles. Proof of
  email access is not parent/guardian verification; adulthood is self-attested,
  not independently verified or recorded as a date of birth.
- The planned mail link is high-entropy, room-bound, expires after 10 minutes,
  and requires an explicit confirmation POST to avoid GET link scanners
  consuming it. Do not log or put credentials in server request URLs; the
  redirect target is always the original event route. A dedicated app secret
  HMACs verification/session credentials separately. DB stores only digests,
  not supplied email addresses. Rate limits are per room and per address bucket.
- Successful verification yields a separate, short-lived room-only session.
  Use a distinct Secure, HttpOnly, SameSite cookie restricted to the event path.
  This session is not a meeting ticket: the normal four-digit code, mandatory
  meeting rules and host lobby remain additional gates.
- Before any release: wire the guest route and approved sender, integrate the
  separate guest principal with lobby decisions, test endpoint CSRF, expiration,
  scripted email-abuse defenses, cleanup/retention, host controls, and real
  isolated public-event video. Do not add a broad global signup or use a fake
  school/student profile in place of a verified guest.
