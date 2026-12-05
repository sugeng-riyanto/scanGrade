# Large ScanMeet rooms: up to 300 simultaneous users

The local candidate includes the scheduling control, storage and start checks,
lobby capacity, role-specific media grants, and exact provider reservation.
It is not enabled in production. It needs migration 091 first; it cannot be
rolled out before the matching application and staging capacity pass.

## School admin flow

1. Open ScanMeet → School meetings → Schedule a meeting.
2. Choose School assembly. For an eligible school, enter 41 through the
   verified limit in Large event capacity. Leave blank for an ordinary session.
3. Save the schedule. The detail page shows the selected count, including host
   and cohosts. Start only after admission and capacity checks pass.

The operator (not the teacher or school admin) sets the school's paid
`class_event_limit` entitlement and deployment limit
`SCANMEET_EVENT_VERIFIED_LIMIT` after verification. Neither setting is enabled by
default. This is not a public seminar and does not change Exam Live.

## Product contract

- Keep the existing interactive classroom/staff mode and its ceiling of 40.
- Add an authenticated school event mode, scoped to the school's own NPSN.
  The school admin schedules it and chooses a limit up to the approved ceiling;
  the limit includes the host and cohosts. A large event is not a public seminar
  and does not alter Exam Live. Begin with only hosts/cohosts publishing; add a
  bounded presenter seat workflow separately, after testing real revocation.
- Do not reduce a selected capacity silently. The allowed limit is the minimum
  of 300, the school entitlement, and the capacity proven on dedicated media
  infrastructure. Persist the scheduling choice, then revalidate on startup and
  enforce the same number on the provider. Future UI must explain why an option
  is unavailable without letting a client request a larger provider room.
- Use the usual notification, lobby and verification rules. Count distinct
  admitted users atomically; avoid overbooking or double-counting on reconnect.
  Make waiting and full states explicit. Paginate/search the admitted roster,
  lobby, and attendance exports without dropping users after the first 40/200.
- Default to shared material or speaker view. Preserve light mobile/audio-only
  options. Server-side publication grants must not rely on whether a camera or
  mic control is visible.

## Staging and acceptance

Use a dedicated ScanMeet SFU and synthetic accounts, never live exams, JUMPA,
BCBookStudio or the production host. Test progressively at 40, 100, 200, and
300 concurrent identities (including presenters), with bursts of joins,
reconnects, and people on TURN or slower networks. Measure join success/time,
audio continuity, packet loss, reconnect time, node CPU/memory and bandwidth
with margin. Verify classroom regressions, exact 300-seat admission and the
301st refusal, cross-school denial, receive-only grants, and full attendance.
Sign a report for the exact application commit, media environment, workload,
and capacity accepted. 300 interactive publishers is a separate workload and
is not covered by this release mode.

Reference: [LiveKit benchmarking for a self-hosted room](https://docs.livekit.io/transport/self-hosting/benchmark/).

## Handoff: cloud first, operator last

| Where | Step | Evidence |
|---|---|---|
| Cloud checkout | Install repository test dependencies and optional `requirements-live.txt` in a test venv. Run `npm ci --ignore-scripts --prefix deploy/scanmeet-capacity`, then `deploy/scanmeet-capacity/run-offline.sh`. | Dependency versions, test totals, repeatable PostgreSQL fixtures, and exact Git tree. |
| Cloud/dedicated sandbox | Exercise 300 synthetic identities including all attendance pages. Keep the ordinary classroom media client on its existing vendored SDK. No new browser CDN or server recording component. | XLSX and PDF contain all 300 distinct synthetic names; old class mode still passes. |
| Dedicated staging | Use a pinned ordinary ScanMeet SFU and a separate load generator. Validate certificate, WSS, UDP, TURN/TLS, and real laptop/phone joins. Stage ramps 40/100/200/300, exercising host/cohost with camera/mic/share and audience receive-only. | Exact environment ID, build and node versions; accepted joins, rejected seat 301, p95 join/rejoin, drops, packet loss and headroom per round. Keep tokens and raw IDs out of the report. |
| Trusted PC + Commander | Check active/scheduled exams, confirm the protected staging target, sign the accepted report, then use the normal release workflow only during a quiet window. | Exact tested SHA, signer verified by existing release tooling, production smoke and rollback criteria. |

The local runner has no media target, database URL, or signing key input. Its
pass result never authorizes production. Do not invent a placeholder signature
or reuse a report for another commit. Do not put load on production or shared
services. Stop a staging ramp if the lower step fails or the dependency
environment differs from the protected staging definition.
