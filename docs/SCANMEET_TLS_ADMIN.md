# Super Admin: ScanMeet media certificate

This manages only certificate renewal on the separate ScanMeet media service.
It does not activate any school, publish ScanMeet, deploy an app build, modify
shared ingress, or alter exams, billing, DNS or payment settings.

## Operator setup and safety

- Apply migration 099 in an isolated synthetic environment and verify the
  application service role has only the request/status RPCs. Provision the
  dedicated PostgreSQL operator login separately, as an inheriting member of
  NOLOGIN `scanmeet_tls_operator`. Never give it the web application's service
  role credential, direct table grants, or another database role. Store the
  operator credential only in the dedicated operator environment.
- Configure and verify the dedicated operator service against the fixed media
  provider and the fixed hostname. Only this service can send a readiness
  heartbeat, claim a lease, or record an outcome. A fresh heartbeat is not a
  TLS success; only the operator's verified receipt can report a successful
  renewal or that the certificate did not need renewal.
- `SCANMEET_TLS_ADMIN_ENABLED` defaults off. Enable it only after rehearsing
  the separate renewal, provider failure, lease expiry and audit paths. Without
  a recent positive heartbeat, new requests are not accepted. The application
  never executes a shell command or accepts alternate hostnames or URLs.
- Rehearse with a synthetic Super Admin and confirm school admins/teachers
  cannot see or request the operation. Check the general journal for both
  the request and the operator receipt; both are committed atomically with
  their relevant state change.

## Super Admin flow

Open **Manage ScanMeet → Media certificate**. Confirm the scope and choose
**Request renewal**. Refresh to distinguish queued, running, expired without
confirmation, or the operator's result. The app cannot infer live app readiness
from a successful certificate operation. Ordinary pilot enablement and exact
staged, signed release evidence remain separate.

The queue accepts one operation at a time. An unclaimed request expires after
15 minutes, the operator lease after 10 minutes, and the heartbeat after 90
seconds. A repeated request must respect the cooldown and is not an automatic
retry. The worker enforces its own operation timeout and exclusive local lock.
Lease identifiers and provider diagnostics are never rendered by the web app.
