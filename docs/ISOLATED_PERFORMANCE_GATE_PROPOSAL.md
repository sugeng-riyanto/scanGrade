# Review proposal for isolated performance evidence

The deployment script currently launches the harness against PERF_BASE_URL. It does not import a GitHub Actions verdict. Changing main triggers this path, so activation needs a separate reviewed operator change before merging any application release.

Run the current harness on an ephemeral, nonproduction runner with a disposable database matching the deployed schema, synthetic teacher and pupil accounts and an exam. Restrict traffic to the job-local application and database. In-memory fixture results are diagnostic only because database round trips are absent. Run the base and candidate on comparable resources and evaluate the existing performance thresholds. Include an authenticated answer write, reload and read-back in a separate functional check.

A trusted workflow controlled independently of the candidate should attest the repository, full application commit, test policy version, comparable baseline, isolation mode, thresholds, measurements and final verdict. Pin the workflow and actions. Bound runtime and check runner billing before scheduling.

The production verifier must authenticate the attestation and trusted workflow identity, match the exact deployed SHA, reject stale, missing, failed or partial evidence and keep the previous release on any verification error. Never fall back to the public host. Exercise these rejection paths and rollback with synthetic releases before operator activation. Keep existing health, backup and rollback checks.
