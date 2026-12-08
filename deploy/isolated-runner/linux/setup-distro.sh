#!/usr/bin/env bash
# Linux half of the isolated runner setup. Run as root INSIDE the dedicated WSL2 distro
# (Setup-IsolatedRunner.ps1 calls it as: wsl -d scangrade-perf -u root -- bash setup-distro.sh).
# Idempotent: safe to run again after an upgrade. It never touches GitHub and never sees a token.
#
# What it installs and why:
#   users        sgperf (runs the Actions runner), sgperf-app (runs the measured commit's
#                code, no internet), sgperf-signer (owns the signing key)
#   sudoers      sgperf -> sgperf-app (any command), sgperf -> sgperf-signer (sign-report only)
#   egress       nftables: sgperf-app may only talk on loopback
#   PostgreSQL   16.x from Ubuntu 24.04, the packaged cluster removed (every run makes its own)
#   Redis        7.4.7 built from the official tarball (sha256 pinned)
#   PostgREST    12.2.3 static binary (sha256 pinned)
#   signer       /usr/local/lib/scangrade-perf/sign-report, root-owned
#   job hook     /usr/local/lib/scangrade-perf/job-started-hook.sh, root-owned (refuses other jobs)
#   config       /etc/scangrade-perf-runner/config.json (from the template, if absent)
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
[ "$(id -u)" = 0 ] || { echo "setup-distro.sh: run as root" >&2; exit 1; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

REDIS_VERSION=7.4.7
REDIS_SHA256=c97e57b0df330a9e091cacff012bebe763c275398cf36ff44cdba876814b595b
POSTGREST_VERSION=12.2.3
POSTGREST_SHA256=9f71269e61ac3a940281e93ff415760f5957e430e475ba4c3889f3ede7d5527c
OPT=/opt/scangrade-perf

step() { printf '\n== %s\n' "$*"; }

step "checking the distro"
# shellcheck source=/dev/null
. /etc/os-release
if [ "${ID:-}" != ubuntu ] || [ "${VERSION_ID:-}" != "24.04" ]; then
  echo "expected Ubuntu 24.04, found ${PRETTY_NAME:-unknown}" >&2; exit 1
fi
if ! grep -qi microsoft /proc/sys/kernel/osrelease; then
  echo "note: not a WSL kernel ($(uname -r)); continuing (a plain Ubuntu 24.04 host works the same)"
fi
if [ "$(ps -o comm= -p 1)" != systemd ]; then
  echo "systemd is not PID 1. /etc/wsl.conf needs [boot] systemd=true, then: wsl --terminate scangrade-perf" >&2
  exit 1
fi

step "packages"
apt-get update -q
apt-get install -y -q --no-install-recommends \
  ca-certificates curl git sudo openssl nftables build-essential pkg-config \
  python3 python3-venv python3-dev python3-cryptography \
  postgresql-16 postgresql-client-16 libmagic1 libpq5 xz-utils procps iproute2 jq

step "removing the packaged PostgreSQL cluster (each run starts its own on 127.0.0.1)"
if pg_lsclusters -h 2>/dev/null | grep -q .; then
  pg_lsclusters -h | while read -r ver name _; do pg_dropcluster --stop "$ver" "$name"; done
fi
systemctl disable --now postgresql >/dev/null 2>&1 || true

step "Redis $REDIS_VERSION"
if ! "$OPT/redis/bin/redis-server" --version 2>/dev/null | grep -q "v=$REDIS_VERSION"; then
  tmp="$(mktemp -d)"
  curl -fsSL "https://download.redis.io/releases/redis-$REDIS_VERSION.tar.gz" -o "$tmp/redis.tgz"
  echo "$REDIS_SHA256  $tmp/redis.tgz" | sha256sum -c -
  tar -xzf "$tmp/redis.tgz" -C "$tmp"
  make -C "$tmp/redis-$REDIS_VERSION" -j"$(nproc)" BUILD_TLS=no >/dev/null
  make -C "$tmp/redis-$REDIS_VERSION" PREFIX="$OPT/redis" install >/dev/null
  rm -rf "$tmp"
fi
"$OPT/redis/bin/redis-server" --version
systemctl disable --now redis-server >/dev/null 2>&1 || true

step "PostgREST $POSTGREST_VERSION"
if ! "$OPT/bin/postgrest" --version 2>/dev/null | grep -q "$POSTGREST_VERSION"; then
  tmp="$(mktemp -d)"
  curl -fsSL "https://github.com/PostgREST/postgrest/releases/download/v$POSTGREST_VERSION/postgrest-v$POSTGREST_VERSION-linux-static-x64.tar.xz" -o "$tmp/postgrest.tar.xz"
  echo "$POSTGREST_SHA256  $tmp/postgrest.tar.xz" | sha256sum -c -
  install -d -m 0755 "$OPT/bin"
  tar -xJf "$tmp/postgrest.tar.xz" -C "$OPT/bin" postgrest
  chmod 0755 "$OPT/bin/postgrest"
  rm -rf "$tmp"
fi
"$OPT/bin/postgrest" --version

step "users"
id sgperf >/dev/null 2>&1 || useradd --create-home --shell /bin/bash sgperf
id sgperf-app >/dev/null 2>&1 || useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin sgperf-app
id sgperf-signer >/dev/null 2>&1 || useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin sgperf-signer
passwd -l sgperf >/dev/null

step "sudoers (narrow)"
cat > /etc/sudoers.d/scangrade-perf <<'SUDO'
# The runner may run the measured app as sgperf-app, and ask the signer for a signature.
# Nothing else: no root, no shell as the signer.
Defaults:sgperf !requiretty, env_reset
sgperf ALL=(sgperf-app) NOPASSWD: ALL
sgperf ALL=(sgperf-signer) NOPASSWD: /usr/local/lib/scangrade-perf/sign-report
SUDO
chmod 0440 /etc/sudoers.d/scangrade-perf
visudo -cf /etc/sudoers.d/scangrade-perf

step "signer"
install -d -m 0755 /usr/local/lib/scangrade-perf
install -m 0755 -o root -g root "$HERE/sign-report" /usr/local/lib/scangrade-perf/sign-report
# The repo copy says `#!/usr/bin/env -S python3 -I` (portable); the installed signer, run by
# sudo, names the system interpreter outright so nothing on PATH can stand in for it.
sed -i '1s|.*|#!/usr/bin/python3 -I|' /usr/local/lib/scangrade-perf/sign-report
install -m 0755 -o root -g root "$HERE/job-started-hook.sh" /usr/local/lib/scangrade-perf/job-started-hook.sh
# An already registered runner (setup rerun after an update) gets the hook wired too.
if [ -f /home/sgperf/actions-runner/.runner ] \
   && ! grep -qx 'ACTIONS_RUNNER_HOOK_JOB_STARTED=/usr/local/lib/scangrade-perf/job-started-hook.sh' /home/sgperf/actions-runner/.env 2>/dev/null; then
  sed -i '/^ACTIONS_RUNNER_HOOK_JOB_STARTED=/d' /home/sgperf/actions-runner/.env 2>/dev/null || true
  echo 'ACTIONS_RUNNER_HOOK_JOB_STARTED=/usr/local/lib/scangrade-perf/job-started-hook.sh' >> /home/sgperf/actions-runner/.env
  chown sgperf:sgperf /home/sgperf/actions-runner/.env
  echo "wired the job hook into the existing runner; restart it (Stop-/Start-IsolatedRunner.ps1)"
fi
install -d -m 0700 -o sgperf-signer -g sgperf-signer /var/lib/scangrade-perf-signer

step "egress block for sgperf-app (loopback only)"
APP_UID="$(id -u sgperf-app)"
cat > /etc/scangrade-perf-egress.nft <<NFT
#!/usr/sbin/nft -f
# sgperf-app runs the measured commit: it may reach 127.0.0.1 and nothing else.
table inet scangrade_perf
delete table inet scangrade_perf
table inet scangrade_perf {
  chain out {
    type filter hook output priority 0; policy accept;
    meta skuid $APP_UID oifname != "lo" counter reject
  }
}
NFT
cat > /etc/systemd/system/scangrade-perf-egress.service <<'UNIT'
[Unit]
Description=Loopback-only egress for sgperf-app (isolated performance runner)
Before=network-pre.target actions.runner.service
Wants=network-pre.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/scangrade-perf-egress.nft

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now scangrade-perf-egress.service
systemctl restart scangrade-perf-egress.service
nft list table inet scangrade_perf >/dev/null

step "work directory and runner config"
install -d -m 0755 -o sgperf -g sgperf /var/lib/scangrade-perf
install -d -m 0755 /etc/scangrade-perf-runner
if [ ! -f /etc/scangrade-perf-runner/config.json ]; then
  install -m 0644 "$HERE/../runner.config.example.json" /etc/scangrade-perf-runner/config.json
  echo "wrote /etc/scangrade-perf-runner/config.json from the template (policy.workflow_revision still empty)"
fi

step "done"
echo "Next (Setup-IsolatedRunner.ps1 does both): linux/register-runner.sh, then linux/keygen.sh."
