# Isolated performance runner (official path)

This is the runbook for the runner that produces the signed evidence required by
[`ISOLATED_PERFORMANCE_GATE_PROPOSAL.md`](ISOLATED_PERFORMANCE_GATE_PROPOSAL.md). It adds a
producer of that evidence. The consumer side is **unchanged**: `deploy/isolated_perf_verifier.py`,
`deploy/check_essay_release.py` and `deploy/scangrade-deploy.sh` read the same files at the same
paths with the same rules. The owner's step-by-step guide, in Indonesian with every step as a
PowerShell command, is [`deploy/isolated-runner/README.md`](../deploy/isolated-runner/README.md).

## Roles

| Role | Who | Responsibility |
|---|---|---|
| Repository owner and admin | Sugeng Riyanto (`sugeng-riyanto`) | Owns the WSL2 runner PC, runs the PowerShell setup, is the required reviewer of the `isolated-perf` environment and approves each run, pins the policy, installs the trust root on the release host, imports evidence |
| CI owner and reviewer | Dot / Instruments | Must review every change to `.github/workflows/isolated-perf-runner.yml`, `deploy/isolated-runner/**` and the measurement tools before it is merged; a merged change there is a new tooling revision that the release host refuses until the owner re-pins it |

## Components

| Where | What |
|---|---|
| `.github/workflows/isolated-perf-runner.yml` | `workflow_dispatch` only (`candidate_sha`, `baseline_sha`), refuses any ref but `main`, `runs-on: [self-hosted, linux, isolated-perf]`, `environment: isolated-perf`, `permissions: contents: read, id-token: write`, one run at a time, no secrets, actions pinned by commit, artifacts kept 30 days |
| `deploy/isolated-runner/job/` | The job: guards, per-commit disposable stack, measurement with the trusted tools, report, signing and self-verification |
| `deploy/isolated-runner/linux/` | Distro side: `setup-distro.sh`, `register-runner.sh`, `keygen.sh`, `preflight.sh`, the signer `sign-report`, the pre-job hook `job-started-hook.sh` |
| `deploy/isolated-runner/*.ps1` | Windows side (PowerShell 5.1+): `Setup-`, `Test-`, `Start-`, `Stop-`, `Set-IsolatedRunnerPolicy`, `Remove-IsolatedRunner` |
| `deploy/isolated-runner/release-host/` | `install-trust.sh` (verifier, `policy.json`, `runner.pub` into `/etc/scangrade/isolated-perf/`), `import-evidence.sh` (verify, then place under `/var/lib/scangrade/isolated-perf/<SHA>/`, then `check_essay_release.py`), `policy.template.json` |
| `tests/unit/test_isolated_perf_runner.py` | Guards, report verdicts, signer acceptance and refusals, hook, wiring between the PowerShell, Linux and job sides |

## Trust model

1. **Tooling revision.** The last commit that touched the workflow, `deploy/isolated-runner/job`,
   `perf_gate.py`, `claims_gate.py`, `loadtest_concurrent.py` or `isolated_perf_verifier.py`
   (`run_isolated_perf.py --print-tooling-revision`). The runner refuses to measure unless its
   policy pins it, and the release host's verifier refuses a report naming any other revision.
2. **Trusted tools.** The job checks out `github.workflow_sha` (the reviewed workflow commit on
   `main`) and copies the measurement tools from there into the run. The measured commits are
   separate worktrees and only their application code runs.
3. **Isolation of the measured code.** The app, PostgREST, PostgreSQL and Redis bind only to
   127.0.0.1. The app runs as `sgperf-app`; an nftables rule
   (`meta skuid sgperf-app oifname != "lo" reject`) blocks all of that user's traffic off the box.
   The job refuses to start if the rule is not effective, if the policy port is busy, or if any
   environment value names a non-loopback host or the production domain.
4. **Signer.** `sign-report` runs as `sgperf-signer` through a single sudoers rule. The key
   (`/etc/scangrade-perf-signer/runner.key`, 0400) is unreadable to the job and to the app. It
   signs only a `passed` isolated-loopback report, and only with a GitHub OIDC token, verified
   against GitHub's published keys, whose claims are exactly: this repository (name and id), this
   workflow file on `refs/heads/main` (`workflow_ref` and `job_workflow_ref`), `workflow_dispatch`,
   environment `isolated-perf`, a self-hosted runner, and the same `run_id` and `workflow_sha` as
   the report. Every signature is appended to `/var/lib/scangrade-perf-signer/audit.log`.
5. **Pre-job hook.** The repository is public, so a fork pull request can add a workflow that asks
   for these labels. The root-owned `job-started-hook.sh` fails every job except this workflow on
   `main` via `workflow_dispatch` before its first step. The owner should also require approval
   for outside contributors' workflows and keep the runner stopped when not measuring.
6. **Fail closed.** Any refusal (exit 3) or infrastructure error (exit 2) produces no report; a
   measured failure (exit 1) produces an unsigned report. Only exit 0 carries `report.sig`,
   which the job itself verifies with the trusted verifier and the pinned policy before upload.

## What one run measures

For the baseline and then the candidate, each on a fresh stack: PostgreSQL 16 (fresh `initdb`,
scram auth), Redis 7.4.7 (password, no persistence), PostgREST 12.2.3, a loopback gateway that
stands in for Supabase Auth and Storage, the repo schema and migrations (two known duplicate-policy
migrations allowed and recorded), synthetic teachers and pupils from `provision_loadtest.py`, the
app under the commit's own `gunicorn.conf.py` (bind, workers and logs set by the job) on
`127.0.0.1:<policy port>`, and `/health` must serve exactly that commit. Then:

* `perf_gate.py` records the baseline (verdict `baseline`) and compares the candidate (verdict `pass`);
* `claims_gate.py` measures the candidate's published capacity rung; the report's `sessions`,
  `verified_sessions`, `requests`, `errors` (429 + 5xx + transport + failed logins) and `p95_ms`
  come from that measurement;
* `autosave_readback.py` publishes an essay exam as a teacher, writes a pupil answer through the
  autosave route, reloads with `?restore=1` in the same and in a new session, and requires the
  exact marker and revision back. This is an HTTP session, not a JavaScript browser (recorded in
  the report's `measurement.readback_method`).

## Activation (owner)

Summarised here; commands are in the README.

1. Setup on the Windows PC: `Setup-IsolatedRunner.ps1` (distro, isolation, packages, runner
   registration with a token read as a SecureString, key generation printing only the public key).
2. `Test-IsolatedRunner.ps1`: read-only preflight.
3. GitHub: environment `isolated-perf` with Sugeng as required reviewer and deployment branch
   `main` only; approval required for outside contributors' workflows.
4. Dot / Instruments review; the owner merges.
5. `Set-IsolatedRunnerPolicy.ps1 -RepoPath …` pins the tooling revision on the runner and writes
   `policy.json`; `install-trust.sh` installs it with `runner.pub` and the verifier on the release
   host.
6. `Start-IsolatedRunner.ps1`, dispatch, approve, download, `import-evidence.sh`.

## Owner decisions

`gevent==26.9.0` for the app venv (not in `requirements.txt`, but `gunicorn.conf.py` uses gevent);
`max_p95_ms` 4900 (the published rung's p95), `min_sessions` 50, `max_age_seconds` 86400,
port 8030; `DevelopmentConfig` on loopback; HTTP-session readback; auth and storage shims. Each
can be changed by a reviewed PR (and a policy re-pin where it is a policy value).

## Residual risks

* Whoever controls the Windows account can become root in the distro, so the signature is as
  trustworthy as that account.
* Whoever can push to `main` can change the tools; the CI owner's review and the owner's
  deliberate re-pin are the control.
* A desktop PC is not the production server. The limits are regression limits and the published
  ceiling, not a capacity claim for production.
