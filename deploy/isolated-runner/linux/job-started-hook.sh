#!/usr/bin/env bash
# Pre-job hook of the isolated runner (ACTIONS_RUNNER_HOOK_JOB_STARTED in the runner's .env).
# Installed root-owned at /usr/local/lib/scangrade-perf/job-started-hook.sh. The runner runs
# it before every job; a non-zero exit fails the job before any of its steps run.
#
# The repository is public: a pull request from a fork can add its own workflow that asks
# for this runner's labels. This hook lets exactly one kind of job run here: the reviewed
# isolated-perf-runner.yml on main of this repository, dispatched by hand. GitHub sets the
# GITHUB_* variables below and workflows cannot override them.
set -u
want_repo="sugeng-riyanto/scanGrade"
want_repo_id="1249745644"
want_ref="refs/heads/main"
want_workflow_ref="$want_repo/.github/workflows/isolated-perf-runner.yml@$want_ref"
bad=""
[ "${GITHUB_REPOSITORY:-}" = "$want_repo" ] || bad="$bad repository=${GITHUB_REPOSITORY:-unset}"
[ "${GITHUB_REPOSITORY_ID:-}" = "$want_repo_id" ] || bad="$bad repository_id=${GITHUB_REPOSITORY_ID:-unset}"
[ "${GITHUB_WORKFLOW_REF:-}" = "$want_workflow_ref" ] || bad="$bad workflow_ref=${GITHUB_WORKFLOW_REF:-unset}"
[ "${GITHUB_REF:-}" = "$want_ref" ] || bad="$bad ref=${GITHUB_REF:-unset}"
[ "${GITHUB_EVENT_NAME:-}" = "workflow_dispatch" ] || bad="$bad event=${GITHUB_EVENT_NAME:-unset}"
if [ -n "$bad" ]; then
  echo "::error::isolated-perf runner: this runner only runs $want_workflow_ref (workflow_dispatch). Refused:$bad"
  exit 1
fi
echo "isolated-perf runner: job accepted ($GITHUB_WORKFLOW_REF, run ${GITHUB_RUN_ID:-?})"
