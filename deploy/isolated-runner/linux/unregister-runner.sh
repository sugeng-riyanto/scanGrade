#!/usr/bin/env bash
# Stop and remove the runner service, then deregister it. The removal token (Settings ->
# Actions -> Runners -> the runner -> Remove) is read from STDIN like the registration token.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "unregister-runner.sh: run as root" >&2; exit 1; }
DIR=/home/sgperf/actions-runner
IFS= read -r TOKEN || true
[ -n "${TOKEN:-}" ] || { echo "unregister-runner.sh: no removal token on stdin" >&2; exit 2; }
cd "$DIR"
./svc.sh stop || true
./svc.sh uninstall || true
ACTIONS_RUNNER_INPUT_TOKEN="$TOKEN" sudo -u sgperf --preserve-env=ACTIONS_RUNNER_INPUT_TOKEN ./config.sh remove
unset TOKEN
echo "runner removed"
