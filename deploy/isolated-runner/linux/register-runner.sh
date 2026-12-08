#!/usr/bin/env bash
# Register this distro as the repository's self-hosted runner and install it as a service.
# Run as root inside the distro. The one-time registration token is read from STDIN (the
# PowerShell wrapper pipes it from Read-Host -AsSecureString); it is handed to the runner's
# own config through its environment input, never on a command line, never in a file, never
# echoed. The token expires an hour after GitHub issues it.
#
#   printf '%s' "$TOKEN" | register-runner.sh [runner-name]
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "register-runner.sh: run as root" >&2; exit 1; }
RUNNER_VERSION=2.338.2
RUNNER_SHA256=baebf204307bac6193480852732f0aba2ae97b6c5597c244f4d5558390147c40
REPO_URL=https://github.com/sugeng-riyanto/scanGrade
LABELS=isolated-perf
NAME="${1:-scangrade-perf-$(hostname)}"
DIR=/home/sgperf/actions-runner

IFS= read -r TOKEN || true
if [ -z "${TOKEN:-}" ]; then
  echo "register-runner.sh: no registration token on stdin" >&2; exit 2
fi

if [ -f "$DIR/.runner" ]; then
  echo "register-runner.sh: already registered ($DIR/.runner). Remove it first with unregister (see README)." >&2
  exit 3
fi

if [ ! -x "$DIR/config.sh" ]; then
  tmp="$(mktemp -d)"
  curl -fsSL "https://github.com/actions/runner/releases/download/v$RUNNER_VERSION/actions-runner-linux-x64-$RUNNER_VERSION.tar.gz" -o "$tmp/runner.tgz"
  echo "$RUNNER_SHA256  $tmp/runner.tgz" | sha256sum -c -
  install -d -m 0750 -o sgperf -g sgperf "$DIR"
  tar -xzf "$tmp/runner.tgz" -C "$DIR"
  chmod 0750 "$DIR"
  chown -R sgperf:sgperf "$DIR"
  rm -rf "$tmp"
  "$DIR/bin/installdependencies.sh" >/dev/null
fi

# The runner reads ACTIONS_RUNNER_INPUT_<NAME> for any config option, so the token never
# appears in `ps` output. sudo keeps only the variable named here.
cd "$DIR"
ACTIONS_RUNNER_INPUT_TOKEN="$TOKEN" sudo -u sgperf --preserve-env=ACTIONS_RUNNER_INPUT_TOKEN \
  ./config.sh --unattended --url "$REPO_URL" --name "$NAME" --labels "$LABELS" \
  --work _work
unset TOKEN

# Only the reviewed workflow may run here (see job-started-hook.sh); the runner reads .env.
HOOK=/usr/local/lib/scangrade-perf/job-started-hook.sh
[ -x "$HOOK" ] || { echo "register-runner.sh: $HOOK missing; run setup-distro.sh first" >&2; exit 3; }
touch .env
grep -q '^ACTIONS_RUNNER_HOOK_JOB_STARTED=' .env && sed -i '/^ACTIONS_RUNNER_HOOK_JOB_STARTED=/d' .env
echo "ACTIONS_RUNNER_HOOK_JOB_STARTED=$HOOK" >> .env
chown sgperf:sgperf .env

./svc.sh install sgperf
./svc.sh start
./svc.sh status | sed -n '1,5p'
echo "Runner '$NAME' registered with labels: self-hosted, Linux, X64, $LABELS"
