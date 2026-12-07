# ScanMeet Class: first-release scope

This is the ordinary class meeting delivery. The existing Live Exam mode and its flags are separate. No production flag or license is changed by this work.

- Guru: schedule and host meetings for an assigned class, admit attendees, share their screen and end the room. An assignment is not permission to take over another host's meeting.
- Admin Sekolah: schedule and assign a host within their school, cancel a schedule if needed. This is not authority to view a running classroom without an invitation.
- Murid: enter the waiting room for their own class and participate after approval. A forwarded link does not grant access.
- Super Admin: manage capacity, packages, and feature enrollment. Participation is possible only with an explicit room invitation plus host approval, not by holding that role.

First release: classroom scheduling, private join link, waiting room, camera and mic, host-only screen share, host-end, and a bounded pilot. No recording, public guests, personal messaging, or exam-mode activation. Membership, school and teacher-class assignment must be re-read from the database at media admission, not accepted from a browser or a stale session. Use same-origin SDK assets.

## Release checks

Scheduling, the waiting room and the real-media flow are draft candidates. Do not enable the production pilot flag until integrated staging and rollout acceptance pass. The school entitlement row serializes ordinary and exam capacity for capped plans. Expired and failed-deletion classroom rooms stay chargeable to the concurrency cap until SFU cleanup completes. Production requires an additive migration rehearsal and rollback, independently signed staging evidence, and explicit school selection for pilot enrollment.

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
to see scheduling, cancellation, and waiting-room controls. Without separate SFU confirmation, the
preview does not start a call. Camera/mic checks run on request and stop on
timeout, tab hide, or navigation without publishing any media.

Verify room start, durable closure and audio-only/reconnect across multiple
browsers against the separate SFU. Do not persist any live token in browser storage.

## Ordinary-room media worker (candidate only)

Migrations 082 and 083 add room/lobby tables and durable reconciliation state.
Stage both with synthetic users; do not apply them on the basis of CI alone.
Web routes reserve and authorize a room; only the designated worker host
runs the provider create/delete operations. The worker needs a writable
private lock directory; run one `python -m deploy.scanmeet_class_worker`
pass at short intervals under one service identity, on one host. It must
remain running during wind-down, including after disabling new room starts.
Do not scale workers to multiple host filesystems with this local lock.

Use a dedicated self-hosted or independently isolated LiveKit endpoint with
automatic room creation disabled, valid HTTPS/WSS, and tested TURN. Keep its
URL, key and secret under the `SCANMEET_CLASS_LIVEKIT_*` variables and separate
from the exam project. `SCANMEET_CLASS_SFU_CONFIRMED` remains off until actual
room create/delete and previously authorized rejoin after closure are tested.
The two scheduler access flags remain off by default; none of these values
may be hard-coded. Video waits for provider creation to be confirmed. If the
provider loses an already-ready room, fail closed and end it instead of
recreating it under the same provider name.

The candidate meeting panel offers muted entry, local camera/mic controls,
host/co-host screen sharing where the browser supports it, forced audio-only
subscriptions and LiveKit reconnection. After a terminal disconnect, the
same admission can be reused only after the protected ticket endpoint checks
current school/class and lobby state. Ticket responses are not cached. The
user can manually enable audio if autoplay is blocked.

A primary host can appoint or remove multiple same-school staff co-hosts while
the room is scheduled. The transaction locks the same room row used by Start,
so changing the roster cannot race into an active meeting. Co-hosts still pass
the waiting room and their current grade/school role is checked at admission;
they can control admission and screen sharing, not end the room for everyone.
During the first pilot, change the co-host roster before starting; the draft
does not promise instant revocation of an already-connected media participant.

The designated Linux worker can use
[the example unit](../deploy/scanmeet-class/class-worker.service.example). Use an isolated service
account, versioned checkout, private settings file, validated dedicated
LiveKit settings, and `--interval 5` on the intended host. Stage this service;
do not install it on an exam worker by default. The loop starts Flask once,
allows a brief backoff if the database/provider fails, and uses a private file
lock to avoid a second local reconciler. Keep DB and provider credentials
installed during drain even when new classes are disabled.

Migration 085 also records the last successful provider observation separately
from a scheduled retry. The app refuses new media tickets if that observation is
missing or over 75 seconds old; restarting/recovering the worker restores
admission only after it confirms the room actually exists. This gate affects
new admission, not automatic termination of existing media; the worker still
performs durable provider closure when a room is ended.

## Internal pilot on a shared VPS

Class provisioning defaults to at most eight participants per room, including
hosts. Operators can increase the ordinary-class limit only after measuring the
shared host under the intended load. This is independent of the purchased
package's existing Exam Live participant limit.

For an explicitly enrolled school with an expired but not revoked entitlement,
operators may set a class-only pilot expiry. Until the pilot expires, it permits
one ordinary room, up to eight participants and 45 minutes, without changing
payment status, paid allowance or Exam Live eligibility. Pilot and paid starts
still take the same school-row lock and cannot occupy that school's existing
capped room simultaneously. No tenant is enrolled by migration. Use the class
flag to terminate eligibility during incidents, and keep the worker available
to drain existing provider rooms.

## Room collaboration candidate

After the ordinary room pilot, a separate disabled-by-default setting
`SCANMEET_COLLAB_ENABLED` exposes in-room chat and temporary materials.
Migration 087 must be rehearsed before the setting is enabled. All handlers
reuse the current room admission checks; a shared URL cannot grant access.
Only hosts and co-hosts post files, while admitted participants can download
and chat. The pilot allows PDF, PNG and JPEG up to 4 MiB each, 8 files and
250 messages in the room, with a shared per-author send cooldown. Uploads
are offered as downloads, never embedded or previewed. File type checks are
not malware scanning; hosts should share only trusted materials.

The server stores data in a service-only table, not public links or browser
storage. Closing a room clears both chats and files transactionally; expired
rooms cannot be read while the existing room worker drains them. Do not use
this as a file archive or collect real pupil data in pre-production tests.
There is no effect on recording, Exam Live, plans, or public guest rooms.

## Attendance candidate, separate from Exam Live

Migration 088 adds a private event table. In isolated staging configure the
**dedicated ordinary ScanMeet SFU** to send signed events to
`/webhook/scanmeet-attendance`. Do not point the exam provider at it.
`SCANMEET_ATTENDANCE_ENABLED` opens the signed handler and report routes.
Prove valid media joins, leave/rejoin, duplicate delivery, expired event,
missing leave, and wrong-project signature. Hosts and currently admitted,
appointed co-hosts of the same school can see/print/download the tracker and
its XLSX/PDF. A lobby visit is not attendance. Missing leave times stay blank;
a partial row does not imply absence. Verify settings separately per process.

Reports are visible for up to 30 days. After migration, enable
`SCANMEET_ATTENDANCE_RETENTION_ENABLED` on the dedicated worker for bounded
cleanup, including while new attendance capture is paused. Do not turn on
capture without the simultaneously configured pruning worker and confirmed
webhook delivery in staging. No participant data is sent to a spreadsheet or
storage provider. Reports contain names and connection times, not recordings
or IP addresses; distribute only to staff with an educational need.

## Shared annotation board candidate

Apply migration 089 in isolated staging and enable `SCANMEET_BOARD_ENABLED`
for app workers plus `SCANMEET_BOARD_RETENTION_ENABLED` for cleanup on the
dedicated application worker. Both flags default off. The independently
rendered whiteboard does not draw on the screen-share stream or on uploaded
documents. Host and current co-hosts can draw or edit; admitted participants
observe. Strokes, text, arrows, outlines and solid paths are validated and
bounded; concurrent stale writes are rejected rather than overwriting
another editor. Open shared files from the board if collaboration is enabled.

Sharing publishes an explicit copy for 30 days. The room result link points
to the *last explicitly shared* copy, not in-progress edits. A regular edit
does not change it. Every result/PDF access requires the current authenticated
school and room rights; no anonymous access or bearer links. For devices,
verify touch stylus behavior, external clipboard permission and dark-mode
contrast in the actual web app, not just a Chrome viewport.

## Local camera backgrounds candidate

Backgrounds are disabled by default by `SCANMEET_BACKGROUND_ENABLED`. The
client preserves a private preview, has a physical green screen, and can
replace or soften the background with the pinned MediaPipe portrait model.
It generates studio/office/cozy/solid art in the browser. A local PNG/JPEG/
WebP image or MP4/WebM clip (20 MB, video up to 30 s/1080p) stays in a
revocable browser object URL; neither the source file nor camera frames are
uploaded for processing. While in the call, the normal media stream carries
only the produced composite. Disable camera before changing a live effect.
If processing cannot start, do not publish an unfiltered camera under an effect.

Provision JS, WebAssembly, and model assets from the pinned sources into the
same-origin static directory. No CDN/asset requests are made outside the
ScanGrade origin at runtime. This prep is explicit; it is not run from the app.

```sh
npm --prefix deploy/scanmeet-background ci
curl -fLsS 'https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter_landscape/float16/1/selfie_segmenter_landscape.tflite' -o /tmp/selfie_segmenter_landscape.tflite
python deploy/scanmeet-background-assets.py \
  --npm-package deploy/scanmeet-background/node_modules/@mediapipe/tasks-vision \
  --model /tmp/selfie_segmenter_landscape.tflite
python deploy/scanmeet-background-assets.py --check
```

Follow [Google MediaPipe model documentation](https://developers.google.com/edge/mediapipe/solutions/vision/image_segmenter)
and preserve the applicable MediaPipe package/model licensing and notices for
any distributed assets. The feature has no cloud segmentation or face ID.
Before enabling: verify static MIME and policy, real camera, private preview,
slow/unsupported browser behavior, remote received content, audio-only and
camera-off behavior, and HTML/WebM/MP4 support on planned pilot devices.


## Explicit single-school ordinary pilot

After ordinary-media staging and approval only, set `SCANMEET_ORDINARY_PILOT_NPSN`
to the approved eight-digit NPSN on **all** ordinary app workers and the
dedicated reconciler. Leave it unset outside a single-school rollout. It never
enables the global flag, and a nonempty invalid, unknown or duplicate identifier
admits no school. Verify no other ordinary meeting is active before applying an
exclusive scope; the reconciler drains rooms outside it. Do not set this on
shared Exam Live services.

Super Admin → ScanMeet schools → select that NPSN → Private meeting pilot.
The action uses migration 098, requires confirmation and an active Super Admin,
and writes an atomic audit record. It needs an existing enabled and unarchived
trial/paid row; it does not create or renew a paid or Exam Live license. An
existing active ordinary room or independently enrolled ordinary school is not
converted into a pilot. The grant lasts up to 24 hours and permits one room with
at most 8 participants and 45 minutes. It does not reset a consumed allowance.
The pilot takes precedence over paid ordinary-room limits. Expiration or
revocation stops new admission and does not fall back to paid access; keep the
reconciler running until any open media has drained. The revoke transaction
immediately queues the school's active ordinary room for closure; `ending`
is not proof the SFU disconnected participants. Verify actual disconnect
and provider absence before reporting the room closed. The pre-existing shared
room-cap concurrency guard remains in force, so an existing Exam Live room may
prevent pilot start; do not end or change that exam to circumvent the guard.


## Go/no-go checks beyond browser compatibility

Run on the exact integrated build with synthetic accounts. Record timestamps,
build SHA, pass/fail and sanitized evidence; a skipped check does not pass.

- Network: prove audio-only and reconnect after a brief network interruption.
  Prove relay-only media, not merely a successful TURN TLS handshake. Test the
  school's actual network and a different network.
- Private pilot: prove all app workers use the same one-school scope and build.
  An invited learner can join; a forwarded link and an out-of-school account
  cannot. Keep public guests, recording, and Exam Live outside this release.
- Stop drill: while two clients are receiving media, revoke the pilot from
  Super Admin. Check admission fails, both clients disconnect, old tickets
  cannot restore the room, and the provider independently confirms it gone.
  Test worker/provider unavailability and recovery. If a room stays in
  closing, alert the operator; never report it ended or re-enable the pilot
  just to clear the state. Keep the reconciler running during rollback.
- Shared VPS: prove the configured pilot cap includes host/co-host, the next
  participant is refused, and concurrent synthetic ScanGrade exam traffic
  remains healthy. This is not evidence for a 300-person event.
- Deployment: rehearse migrations and rollback, collect signed staging
  evidence for the exact build, and reconfirm the exam quiet window before
  any production change. Do not use the H−1 reminder as proof of renewal.
