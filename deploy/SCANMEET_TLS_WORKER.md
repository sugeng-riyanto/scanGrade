# ScanMeet TLS worker (inactive, operator-only)

This package is not a renewal provider and must **not** be enabled on shared
ingress until its owner has approved and provisioned the backend. It changes
no Caddy, HTTP, TURN, DNS, firewall, application flag, or credentials. A
manual certificate, a successful loopback HTTPS request, or a working login
does not establish unattended renewal. A separate synthetic check from outside
the ingress must prove canonical hostname, TLS, TURN negotiation and media
before activation; the worker only verifies certificates, not UDP or media.

## Trust and queue

- The canonical identity is fixed in the reviewed worker:
  `scanmeet-media.scangrade.web.id`. Neither jobs nor forms can choose the
  hostname, ports, provider, executable, path or arguments. Migration 099
  defines the separate queue (owned by the application PR).
- Outside the web deployment, provision an unprivileged system user
  `scanmeet-tls-worker` (no interactive login), root-owned and nonwritable
  worker code and venv under `/opt/scanmeet-tls-worker`, and the sample unit.
  Install the project's pinned `psycopg2-binary` in that isolated venv. Do not
  import application settings or use a web/server or Supabase service secret.
- An authorized database operator provisions a dedicated PostgreSQL LOGIN named
  `scanmeet_tls_worker_login` with INHERIT, no superuser/role/database/
  replication rights, no BYPASSRLS, and membership only in the migration's
  NOLOGIN `scanmeet_tls_operator`. Grant only the required database CONNECT
  and public schema USAGE if not already allowed. No direct table, sequence,
  superuser, PostgREST or service-role grants. Verify effective permissions,
  including inherited PUBLIC grants; never grant this worker other memberships.
  Restrict the allowed database network path and rotate the credential under
  the database operator's normal process.
- Supply a root-owned 0400 conninfo file at
  `/etc/scanmeet/tls-worker-pg-conninfo` via systemd's protected credential
  facility, or replace that directive with the encrypted credential equivalent.
  The credential must include host, dbname, user, password, sslmode=verify-full,
  sslrootcert (explicit absolute trust-anchor path), and optionally port. Pass
  no libpq PG* environment defaults. Do not use a password on the command line,
  an `.env`, a copied server DSN, a connection pooler role with broader grants,
  or a URI in logs. No client private key is read by this worker.
- Fixed calls only: `scanmeet_tls_heartbeat(boolean)`,
  `scanmeet_tls_claim()` (exactly job UUID and lease nonce UUID), then
  `scanmeet_tls_finish(uuid, uuid, fixed_result)`. Claim commits before work.
  Missing helper/backend never reports readiness or claims a job. A rejected
  completion is not a success and is never retried as the same claim. The
  database's lease/freshness rules own recovery. Job IDs and nonces are not
  logged or passed to the helper.

## Out-of-band helper requirement

Provision **one** trusted, root-owned executable at
`/usr/local/libexec/scanmeet-tls-helper` and root-owned, nonwritable parent
directories. No symlinks, setuid or setgid. The worker executes it as its
unprivileged identity, with no secrets in its environment and only one of two
fixed arguments:

| Argument | Contract |
| --- | --- |
| `probe` | Exit 0 only if the real unattended backend is configured, available, able to renew for this exact name and authorized to perform the narrow install. Probe is read-only. Merely finding certbot/Caddy, an existing certificate, or a Unix socket is **not** sufficient. Return nonzero if incomplete. |
| `renew` | Perform the approved idempotent fixed-name renewal/install, or determine it is not due. Exit 0 for completed renewal/install, 10 for not due, 20 for unavailable provider, 21 for failed issuance/renewal, 22 for failed install. Unknown exits are failure. Timeouts are failures. Do not leave child processes or overlapping renewals after timeouts. |

If a privileged application of renewed material is required, isolate it in an
approved out-of-band service with a fixed local interface, peer-UID checks,
fixed destination/operations, and a single-flight operation. The helper must
not take path, command, provider credential, hostname, PEM or key text as
request data. Private keys stay in the existing approved certificate store.
Do not add sudo, server shell access, global DNS credentials, Caddy
configuration editing, or write permissions on active ingress to the worker.
The helper is intentionally **not bundled**: the approved renewal backend and
safe install/exposure method are still an operational prerequisite.

## Independent verification and rollout

A helper's zero exit does not equal success. For both completed and not-due
operations, check all resolved public A/AAAA endpoints on canonical 443 and
TURN-TLS 5349. Verify the chain against the OS trust store, require the
canonical DNS SAN with SNI, require at least seven days before expiry, and
compare exact leaf-certificate fingerprints across every listener. Keep the
worker host's trusted clock synchronized. Any
mismatch, missing port, local/private DNS resolution, bad trust, wrong
hostname, insufficient freshness or unreachable endpoint is
`verification_failed`. Retry only the fixed verification in a bounded window,
never the install arbitrarily. Do not infer public WAN reachability from the
worker host alone.

Before enabling anything, exercise a fake trusted helper and synthetic database
on a separate staging host, inspect failures (missing helper, denied database
role, invalid chain, hostname mismatch, expired/near-expiry leaf and 443/5349
mismatch), verify all alternate user roles cannot claim, and demonstrate
unattended renewal/reload with rollback in the approved environment. Align the
job lease with bounded helper and verification time. Only then may the
operator with shared ingress authority install the real adapter and unit,
confirm readiness and complete the separate external rollout checks.

Run the offline contract tests with `python -m pytest -q tests/unit/test_scanmeet_tls_worker.py`
(local OpenSSL generates ephemeral test certificates; nothing contacts live ingress).
