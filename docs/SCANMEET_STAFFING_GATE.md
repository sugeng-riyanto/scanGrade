# ScanMeet staffing: current contract and active-mode acceptance gate

This note and test do not enable a route, change access, or modify a provider.
Scope: ordinary private staff/class/school rooms. Never Exam Live.

## Current draft behavior

- The **primary host** is the creating staff identity, stored on the room. No
  transfer exists. Only the primary host can view/manage scheduled co-host
  staffing and call the appointment/revocation RPC. Changing a submitted host
  or school ID does not change the checked authority.
- Before start, the panel lists active eligible same-school staff (current
  query fetches at most 100). The host can add/remove multiple co-hosts.
  Authorization is serialized against room start by the room-row lock in
  migration 084. The RPC rejects other-school staff, pupils, inactive staff,
  self-appointment, unauthorized room kinds, and changes after start.
- A co-host grant records an invitation and does not admit the user. Both
  invitation and lobby approval plus current eligibility are required before
  co-host powers. Scheduled revocation removes the elevated role only; the
  underlying invitation and lobby decision are distinct.
- Active appointment/revocation and host transfer are **not** supported. An
  old scheduled form hitting an active room still fails server-side. The
  LiveKit adapter currently creates/lists/deletes rooms; it does not implement
  participant token invalidation or permission reconciliation.

## Design gate before enabling active staffing

1. Keep changes host-only and server-verified, including fresh same-school
   employment/status and room ownership. For long lists, paginate active
   candidates independently of current co-host grants. Show existing stale
   grants separately for revocation only; never suggest ineligible accounts.
   Persist audited pending operations using versioned compare-and-set so that
   two host tabs cannot race with admission, room end, or another change.
2. For an active revocation, atomically disable elevated app operations and
   ticket issuance for this participant/revision. Queue provider work durably.
   A provider failure or timeout remains pending/blocked, never reports
   success or restores the old app grant. A participant allowed to return as
   ordinary must do so through a fresh lower-privilege grant only **after**
   the provider proves the old grants can no longer act. Demotion affects
   screen-share sources including already-published tracks.
3. LiveKit Cloud has a distinct explicit token revocation cutoff. Prove it on
   the isolated ordinary provider, including the SDK's refreshed reconnect
   tokens; do not infer it from a successful disconnect. Self-hosted LiveKit
   does not invalidate cached tokens on permission update or removal. Keep
   in-call staffing off there until a provider-enforced reconnect gate or
   generation-isolated room rollover has been verified. A short issued token
   TTL, application-only role swap, browser prompt or disconnect alone is
   insufficient. If no such control exists, end the room and create a new
   one through the normal schedule. Never silently restart a meeting.
4. Primary-host handoff is a separate future action: current primary host
   proposes a named eligible same-school staff member, the intended recipient
   explicitly accepts in the same room before a short expiry, then the server
   verifies ownership/version, eligibility and provider safety again. Reject
   self/cross-school proposals, wrong recipient, expiry, cancellation, replay,
   and races with room closure. Never offer a direct editing field for
   host_id. Keep one authoritative host; old owner loses host-only APIs after
   a completed handoff, independently of any co-host grant.

## Acceptance before activation

- Primary appoints two eligible co-hosts, a co-host cannot add or remove
  others, and a grant does not skip the lobby.
- Tampered room/tenant/target, revoked school memberships, stale UI actions,
  and simultaneous start/revoke fail closed.
- Connected co-host is already publishing screen and shares; revoke while
  joined. Prove the target can no longer publish screen or moderate, both on
  current connection and after replay of both initial and refreshed tokens on
  a separate device. Other participants should remain usable unless a
  separately acknowledged room rollover was required.
- Inject provider timeout, partial update, worker restart and half-complete
  handoff. Confirm pending/denied state persists and retries are idempotent.
  Verify no private enrollment or test token appears in logs.
- Audit records contain actor/target handles and status, not credentials or
  JWTs. Re-run these checks on the exact deployment candidate and get a signed
  ordinary transport pilot before enabling; no production/Pupil-data testing.

Provider reference: [LiveKit access tokens and grants](https://docs.livekit.io/frontends/reference/tokens-grants/)
and the [room-service API](https://docs.livekit.io/reference/other/roomservice-api/).
