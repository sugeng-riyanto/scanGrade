#!/usr/bin/env bash
# Generate the runner's Ed25519 signing key, as root, inside the dedicated distro.
# The private key stays at /etc/scangrade-perf-signer/runner.key (0400, sgperf-signer);
# only the PUBLIC key is printed and copied to /etc/scangrade-perf-runner/runner.pub.
# Refuses to overwrite an existing key unless --rotate is given (README, 'Rotasi kunci'):
# --rotate shreds the old private key first; reports signed with it stop verifying once the
# release host has the new runner.pub.
set -euo pipefail
umask 077
[ "$(id -u)" = 0 ] || { echo "keygen.sh: run as root" >&2; exit 1; }
KEYDIR=/etc/scangrade-perf-signer
KEY=$KEYDIR/runner.key
PUB=/etc/scangrade-perf-runner/runner.pub
ROTATE=0
case "${1:-}" in
  "") ;;
  --rotate) ROTATE=1 ;;
  *) echo "usage: keygen.sh [--rotate]" >&2; exit 2 ;;
esac
if [ -e "$KEY" ] && [ "$ROTATE" = 1 ]; then
  echo "keygen.sh: rotating; shredding the old private key" >&2
  shred -u "$KEY"
  rm -f "$PUB"
fi
if [ -e "$KEY" ]; then
  echo "keygen.sh: $KEY already exists; not overwriting (see README, 'Rotasi kunci')" >&2
  echo "Public key in use:" >&2
  /usr/bin/openssl pkey -in "$KEY" -pubout
  exit 0
fi
install -d -m 0750 -o root -g sgperf-signer "$KEYDIR"
/usr/bin/openssl genpkey -algorithm ED25519 -out "$KEY"
chown sgperf-signer:sgperf-signer "$KEY"
chmod 0400 "$KEY"
install -d -m 0755 /etc/scangrade-perf-runner
/usr/bin/openssl pkey -in "$KEY" -pubout > "$PUB"
chmod 0644 "$PUB"
echo "=== runner.pub (copy this to the release host as /etc/scangrade/isolated-perf/runner.pub) ==="
cat "$PUB"
