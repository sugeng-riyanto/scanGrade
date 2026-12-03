# ScanMeet Class: first-release scope

This is the ordinary class meeting delivery. The existing Live Exam mode and its flags are separate. No production flag or license is changed by this work.

- Guru: schedule and host meetings for an assigned class, admit attendees, share their screen and end the room. An assignment is not permission to take over another host's meeting.
- Admin Sekolah: schedule and assign a host within their school, cancel a schedule if needed. This is not authority to view a running classroom without an invitation.
- Murid: enter the waiting room for their own class and participate after approval. A forwarded link does not grant access.
- Super Admin: manage capacity, packages, and feature enrollment. Participation is possible only with an explicit room invitation plus host approval, not by holding that role.

First release: classroom scheduling, private join link, waiting room, camera and mic, host-only screen share, host-end, and a bounded pilot. No recording, public guests, personal messaging, or exam-mode activation. Membership, school and teacher-class assignment must be re-read from the database at media admission, not accepted from a browser or a stale session. Use same-origin SDK assets.

## Release checks

Scheduling and the waiting room now have a draft preview. Video start, closure and reconnection are not integrated; do not enable the production pilot flag from this commit. The school entitlement row serializes ordinary and exam capacity for capped plans. Expired and failed-deletion classroom rooms stay chargeable to the concurrency cap until SFU cleanup completes. Production requires an additive migration rehearsal and rollback, independently signed staging evidence, and explicit school selection for pilot enrollment.

The classroom SFU must not automatically create rooms from old join tokens. Require a dedicated project/server that supports explicit room creation and prove that a previously issued unexpired ticket cannot recreate an ended room. A private in-network SFU/browser smoke proves WebRTC delivery, not public TLS/TURN, phone interoperability or production capacity. Re-run exact candidate tests including cross-school denial, waiting room, screen-share grant, disconnect and failed-deletion recovery.

## Room types agreed on 3 December

Internal rollout: staff meetings (same NPSN teachers/officials), assigned-class meetings, and school assemblies led by the school admin or a delegated teacher. School-wide participants arrive muted. Cohort membership is rechecked before each ticket issuance.

Subsequent controlled rollout: student-led discussions with a sponsoring staff host and individual membership; public seminars approved by the school administrator, with anonymous viewers in a distinct view-only admission flow. Guest tokens must be unable to publish or access school data; presenter grants are explicit. Both kinds intentionally unavailable in the initial start transaction until their own abuse, moderation, and privacy controls pass.

For Exam Live, keep the existing independent feature flags and exam policy. Do not reuse the broader meeting admission and screen-share rules there.

## Collaboration and moderation

One accountable host plus explicitly appointed, same-school staff co-hosts. A co-host may admit/remove or mute members and present a screen; the primary host still owns room visibility, co-host assignment/removal and room end. None receive provider-admin privileges from a browser token. Use authenticated moderation endpoints with audit metadata, not invisible provider-side overrides.

Share links with one copy action; private URLs are identifiers, not bearer credentials. Buildings with mixed connectivity should be able to turn off video and screen share independently. Private room chat and shared annotation come after admission and moderation; bound payloads and retention, do not store message bodies in operational logs, and remove chat/annotation access when membership is revoked. Public events get moderated Q&A instead of unrestricted guest chat. Virtual blur and approved backgrounds run on device, with a clear off switch and graceful fallback on slower hardware. Do not upload camera video for this effect.

## Draft application preview

On an isolated host, apply migration 082 to the synthetic database, set
`SCANGRADE_LIVE_CLASS_ENABLED=true`, and explicitly enable
`class_mode_enabled` on the synthetic school's current license. Both flags
must stay off for ordinary production users until release. Visit the ScanMeet page
to see scheduling, cancellation, and waiting-room controls. Joining the
preview does not start a call. Camera/mic checks run on request and stop on
timeout, tab hide, or navigation without publishing any media.

Next media candidate: wire room start and durable closure to the separate SFU;
prove that a still-valid old ticket cannot recreate a closed room. Add audio-only
mode that stops unnecessary video subscriptions, connection status and reconnect
without resetting a valid admission decision. Do not store any live token in
persistent browser storage.
