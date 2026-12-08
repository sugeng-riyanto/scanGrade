# Isolated performance evidence for deployment

This review does not enable the gate, merge the application, or authorize load
against production. An installed older launcher and the legacy installer can
still target the public service. Do not run either to test this change. Review
and exercise the exact activation and rollback on an isolated host first.

## Runner and evidence

The runner that implements this section is documented in
[`ISOLATED_PERFORMANCE_RUNNER.md`](ISOLATED_PERFORMANCE_RUNNER.md); the owner's setup guide is
[`deploy/isolated-runner/README.md`](../deploy/isolated-runner/README.md).

Run published-capacity and previous-release comparisons on equivalent ephemeral
resources, with a disposable PostgreSQL/Redis pair, synthetic teachers and
pupils, and authenticated answer write, reload, and readback. In-memory results
are diagnostic only. Keep the signer outside the candidate checkout; the
trusted workflow must pin its inputs and enforce loopback-only traffic and
the existing comparison limits before signing the exact candidate SHA.

Install the verifier separately as root at
`/etc/scangrade/isolated-perf/verifier.py`, with its trusted Ed25519 public
key and pinned workflow policy in the same root-owned directory. A trusted
operator imports the report and detached signature under
`/var/lib/scangrade/isolated-perf/<full SHA>/`. Do not put private keys,
student data or roster credentials in the repo or evidence. A new baseline
can only be measured and signed on the isolated runner; retrying from the
production status page cannot measure or authorize a baseline.

## Launcher behavior

The launcher validates before destructive checkout, snapshot and merge work;
it fast-forwards to the same immutable commit it validated. Missing or refused
evidence is recorded as `isolated_evidence_refused`, with no checkout change.
After existing health and functional checks, it verifies the checkout SHA
and signed evidence again before writing success. Failure goes through the
normal restore and reload, with the verifier output saved as the reason.
No capacity or performance harness runs from the deploy launcher.
