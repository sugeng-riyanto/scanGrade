# Release signer recovery rehearsal

This separate, local proposal does not change the live verifier, the signer,
any workflow, GitHub environment, key, main branch, or deployment. The tool
checks a rehearsal manifest and Git reference binding, not the authenticity of
human approvals. Do not treat its successful output as evidence.

## Stage A: review and isolation

1. The release owner designates an independent reviewer and a trusted operator.
   Record the full candidate, production baseline, reviewed workflow revision,
   immutable approval ref, review expiration, and reviewer identities. Use
   protected GitHub settings to enforce who may approve and to forbid updating
   the approved ref. Record the actual approvals independently of the manifest.
   The manifest itself is not an approval or permission grant.
2. Review the replacement workflow on a separate runner. Take trusted tooling
   only from the reviewed workflow revision and the candidate only from the
   exact approved ref. The signer and its private key must be isolated from
   both the candidate process and the candidate checkout; keep the operator
   account and trusted runner configuration outside the checkout. Do not give
   candidate code access to the host, OIDC token or signing key.
3. On WSL with synthetic data, measure the production policy: browser-driven
   autosave/readback, at least 51 verified sessions, zero errors, candidate
   p95 <= 4.9 s, and passed baseline and claims gates. Measure the approved
   SHA, not a substitute build. The old HTTP-only readback is not a browser run.

## Stage B: approval and release

4. Recover the existing key custody if independently verified; otherwise the
   release owner and reviewer must approve formal trust rotation, fingerprint
   check, and rollback. Preserve Ed25519 verification, exact SHA binding,
   expiry checks (four hours), and fail-closed behavior. No production rollout
   while the verifier's trusted policy and the operator's workflow disagree.
5. Run the real controlled workflow and have the authorized signer produce a
   fresh report and detached signature for that exact SHA. Verify with the
   official verifier. Negative acceptance: reject modified report, wrong SHA,
   wrong key, out-of-window report and missing report/signature. Keep artifacts
   out of the application repository. No unsigned substitution.
6. Only after normal release gates pass, advance main to the unchanged
   approved SHA. Let the existing timer deploy and verify a private pilot
   restricted to the approved school. Do not repeat the old hotspot or
   300-participant tests for this pilot.

Run the offline contract tests:

    python3 -m unittest discover -s deploy/isolated-runner/recovery -v

The tool only tests ref matching before main; it is not wired into the live
workflow. Example identities used in tests are synthetic and not authorized
reviewers. No keys or evidence are created by these tests.
