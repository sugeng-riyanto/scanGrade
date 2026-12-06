# Isolated staging Certbot boundary (inactive)

This is a staging-only option for the #188 worker. It does **not** install
the helper, enable the worker/UI, claim production readiness, or change Caddy,
TURN, DNS, credentials, or shared ingress. Staging CA certificates are not in
the public trust store and must never be installed on public ports 443/5349.
The staging helper must never be wired to a production queue. Its loopback
proof is independent of the stricter #188 public 443/5349 proof, which remains
fail-closed for staging certificates. No public
endpoints or ACME APIs are needed for the synthetic tests.

## Isolated prerequisites (operator approval needed)

- Provision a dedicated staging host and local `scanmeet-tls-worker` UID.
  Install the reviewed provider script as root-owned 0644 at
  `/usr/local/libexec/scanmeet-tls-stage-provider.py`; the privileged systemd
  service invokes the absolute `/usr/bin/python3` in isolated mode, without
  a shell or a PATH lookup. Only on staging, install the separate
  `scanmeet_tls_stage_launcher.sh` as the root-owned 0755 regular file at
  `/usr/local/libexec/scanmeet-tls-helper` (not a symlink). The POSIX launcher
  uses fixed Python and provider paths and accepts only the two literal worker
  verbs; it cannot enter the privileged `serve` mode. The sample socket and
  service are not enabled.
- Provider accepts only the worker UID via Linux SO_PEERCRED and only two exact
  seqpacket verbs, with no request data beyond the verb. The unprivileged
  client checks that its socket peer is root. Use the example socket ownership
  and the read/write boundary for the stage directory; never use a shared
  certbot directory, credential, listener or worker.
- Root stages `/var/lib/scanmeet-tls-stage` and protected 0700 subdirectories
  `releases` and `staging-account`, plus the webroot. Provision a **staging** ACME
  account out of band; copy only its protected `private_key.json`, `regr.json`,
  and `meta.json` into `staging-account` with mode 0600. Put its exact
  32-character account ID in the protected `staging-account/id` file. Configure
  a distinct reviewed staging trust anchor at `staging-ca.pem`; no OS trust
  changes. Maintain a synchronized clock and a root-owned regular executable at
  `/usr/bin/certbot` (no symlink). No DNS credentials or wildcard.
- The owner must explicitly provision the one exact canonical host's
  HTTP-01 challenge route to the isolated webroot's
  `.well-known/acme-challenge/`, without redirect and without exposing any
  other state files. Only that subtree is made available to the staging
  HTTP process, with least-privilege access; the account and published private
  key must remain unreadable to it. The provider verifies a temporary challenge
  over the local fixed HTTP port 18080 under the canonical Host and verifies the
  same content is not served to a wrong Host. A loopback challenge does **not**
  prove public DNS/challenge reachability. Do not repoint the public service
  based on this runbook.
- On the isolated host, provision a fixed root-owned
  `/usr/local/libexec/scanmeet-tls-stage-listeners` executable with only
  read-only `probe`, isolated `reload`, and isolated `quiesce` operations.
  This adapter is **not supplied** because safe TLS wiring depends on the
  actual staging listener ownership. It must only control 127.0.0.1:14443
  and 127.0.0.1:15349, load the staged `current` generation from a protected
  store, and synchronously finish; no shared services, arbitrary commands,
  daemons that escape its process group, production keys, or listener ports.
- Only once these conditions are independently verified, the staging operator
  may create root-protected `isolated-staging-approved` with exact contents
  `ISOLATED_STAGE_V1` and a single trailing newline. This is an explicit
  staging gate, not proof of an external ACME validation path or trusted
  public certificate. If the marker, accounts, local route, or trusted
  listener adapter is missing, the helper refuses readiness.

## Issuance and failure

Uses only the [Certbot webroot mode](https://eff-certbot.readthedocs.io/en/stable/using.html)
and the [Let's Encrypt staging directory](https://letsencrypt.org/docs/staging-environment/).
Each acquisition starts fresh private Certbot config/work/log files, a blank
explicit config, only the pre-approved staging account and no directory
hooks. No shell or dynamic command is accepted. A candidate is checked
against the isolated trust anchor, exact canonical DNS SAN, matching private
key, and at least seven days remaining before staging publication. The same
candidate leaf must then be served on both loopback stage TLS ports. A render
or process exit alone is not evidence. Not-due requires an existing matching
served candidate with at least 21 days remaining.

A protected pending record precedes the atomic stage pointer replacement.
Errors restore and verify the old generation, or quiesce and verify closed
stage ports if there was no prior generation. If rollback cannot be verified
or the process crashes mid-transaction, the marker blocks further operations.
Leave the socket stopped and let the staging owner inspect current and pending
against both listeners, restore the last verified generation or quiesce the
ports, and only then clear the marker. Keep the active and previous verified
generations; apply isolated log/archive retention with operator review.

Server operation budgets are 5 seconds for probe, 113 for renew, with a separate
14-second rollback reserve; client deadlines are 7 and 145, shorter than #188
(8/160). Subprocesses run in a separate killed-on-return process group and the
unit uses cgroup stop containment. Commands/adapters must not escape it.
Peer disconnect stops forward work, with bounded rollback still required if
the stage pointer changed. Return codes are only 0, 10, 20, 21, 22. No cert,
key, provider output, runtime path or vendor details are returned to the worker.

## Proof and public hold

Run `python -m pytest -q tests/unit/test_scanmeet_tls_stage_provider.py` in
the repository. Synthetic acquisition provides ephemeral PEM fixtures,
exercises the real TLS chain/SAN matching and loopback listener probes and
tests failed proof, rejection and rollback without calling Certbot or ACME.

Public install remains operationally blocked until separately approved
webroot routing, verified unattended public issuance and narrowly scoped
shared-ingress/TURN install and rollback are demonstrated in the target
environment. Require an external chain/SNI check on **both** actual ports and
TURN negotiation/media proof before activation. This patch does not authorize
or perform those steps.
