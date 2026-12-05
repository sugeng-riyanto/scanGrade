# ScanMeet: database and RBAC contract

This is a module within the **ScanGrade** database. The supplied migrations use a dedicated
`scanmeet_*` table namespace in PostgreSQL's `public` schema (the schema currently served
by PostgREST). This is logical separation, not a separate server. Do not move tables into a
new SQL schema independently of Flask, PostgREST, migration checks and a rollback plan.
Do not write to the databases belonging to BCBookStudio or Jumpa.

## Stable IDs across UI, Flask, and PostgreSQL

| What the UI selects | Server contract | Database identity |
| --- | --- | --- |
| Room or invitation link | `/scanmeet/rooms/<room_id>`; validate UUID, reload room and check entitlement and admission | `scanmeet_class_rooms.id`; server controls host, school and class |
| Member, waiting-room approval, cohost assignment | Resolve the signed-in actor from the session; verify the target and role on the server | `scanmeet_class_lobby` has composite key `(room_id, user_id)`, referencing the room and the profile |
| Chat item or shared file | Load by room plus item ID; check admission again on download | `scanmeet_room_activity.id` is a UUID; `room_id` and `author_id` are foreign keys |
| Attendance export | Accept verified media events, never a browser's attendance claim | `scanmeet_room_attendance` references room and profile; `(room_id, event_key)` blocks duplicate delivery |
| Whiteboard | Compare expected revision before saving; a stale edit must not overwrite a newer one | `scanmeet_whiteboards.room_id` is both primary and foreign key; `revision` is a counter, not a room ID |
| Expiry notice | Calculate recipients and expiry from verified room status on the server | `scanmeet_room_retention_notices` references room and user, one reminder per room/user |

School scope is derived from `school_id` in the verified profile and room. NPSN identifies
the school for people; it is not an authorization token. The UI must use server-issued
UUIDs and URLs, not the index of a card, a display name, or a client-supplied role.
Media identifiers are scoped to the media session; they do not replace profile UUIDs.

## Who can do what

- **Teacher:** may schedule and host an assigned class or an eligible staff room. School-wide
  rooms require the applicable school authorization.
- **School admin:** may manage schedules in their own school. Schedule access is not automatic
  media access. Principal and vice-principal use the staff rules.
- **Host and cohost:** moderation and editing follow room permissions, admission and flags.
  Changing cohost grants is a host action under the scheduled-room policy; no implication
  that active tokens can be revoked safely. Cancellation and ending use explicit actions,
  not hard deletion of a live room.
- **Student:** may request access to an eligible class or school room; no host privileges
  merely because a student has a link. Public seminars and student-hosted rooms are not
  enabled by this ordinary-room release.
- **Super admin:** no implicit access to another school's room; the ordinary room route
  requires an invitation. A platform role is not a bypass for export or media admission.
- **Database:** anonymous and authenticated browser roles do not get direct access to
  private ScanMeet tables. RLS stays enabled; the server performs role and scope checks
  before using the service role. Credentials are not sent to the browser.

## Rollout and expansion

1. Verify exact migrations 082, 083, 084, 085, 087, 088, 089 and 090 in an isolated
   PostgreSQL instance and the ScanGrade staging database. Verify apply, repeat and
   rollback, then test the authorized CRUD and denial paths through the actual server.
2. Before touching production, verify the target database, a usable backup and restore
   procedure, the production exam quiet window and the schema verifier. Leave media,
   moderation, archive and whiteboard activation off until the pilot passes.
3. Use a dedicated feature branch for expansion. Select the next unused migration
   number on the latest main at implementation time; do not add an empty placeholder
   or reserve one permanently. Each migration must be scoped, forward compatible,
   repeatable and tested for restore. New child records use a room foreign key;
   new optional features are off by default and do not reuse existing IDs.
4. Future slots: public seminar admission, student-led rooms with an assigned staff owner,
   recording metadata (not the recordings), and the staged capacity profile up to 300.
   A configurable number is not a verified media capacity. Keep retention, privacy, role
   tests and any YouTube credentials separate from room schema changes.

Minimum acceptance: real route IDs match database UUIDs; host/cohost permissions are
distinct; cross-school, wrong-class, uninvited and wrong-room access is denied; attendance
events are deduplicated; whiteboard stale revision conflicts are handled; exports do
not expose records to an unauthorized role. Test with synthetic data.
