#!/usr/bin/env bash
# Read-only preflight of the isolated runner distro. Changes nothing. Run as root (it reads
# the key's owner and mode, and tests the egress block as sgperf-app):
#   wsl -d scangrade-perf -u root -- bash -s < preflight.sh     (Test-IsolatedRunner.ps1)
# Prints PASS/WARN/FAIL lines; exits 1 if any FAIL.
# shellcheck disable=SC2015  # pass/warn never fail, so "A && pass || fail" is a true if/else
set -uo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
FAILS=0
pass() { printf 'PASS  %-26s %s\n' "$1" "$2"; }
warn() { printf 'WARN  %-26s %s\n' "$1" "$2"; }
fail() { printf 'FAIL  %-26s %s\n' "$1" "$2"; FAILS=$((FAILS + 1)); }
CFG=/etc/scangrade-perf-runner/config.json

[ "$(id -u)" = 0 ] || { echo "preflight.sh: run as root (wsl -u root)"; exit 2; }

# shellcheck source=/dev/null
. /etc/os-release
[ "${ID:-}-${VERSION_ID:-}" = "ubuntu-24.04" ] && pass os "$PRETTY_NAME" || fail os "expected Ubuntu 24.04, found ${PRETTY_NAME:-?}"
grep -qi microsoft /proc/sys/kernel/osrelease && pass kernel "WSL2 $(uname -r)" || warn kernel "not a WSL kernel: $(uname -r)"
[ "$(ps -o comm= -p 1)" = systemd ] && pass systemd "PID 1 is systemd" || fail systemd "PID 1 is $(ps -o comm= -p 1); set [boot] systemd=true"

conf() { awk -F= -v s="$1" -v k="$2" 'BEGIN{IGNORECASE=1} /^\[/{sec=tolower($0)} sec=="["tolower(s)"]" && tolower($1)~"^ *"tolower(k)" *$" {gsub(/ /,"",$2); print tolower($2)}' /etc/wsl.conf 2>/dev/null | tail -1; }
[ "$(conf automount enabled)" = false ] && pass wsl.conf/automount "Windows drives not mounted" || fail wsl.conf/automount "[automount] enabled=false missing"
[ "$(conf interop enabled)" = false ] && pass wsl.conf/interop "cannot start Windows programs" || fail wsl.conf/interop "[interop] enabled=false missing"
[ "$(conf interop appendWindowsPath)" = false ] && pass wsl.conf/path "Windows PATH not appended" || fail wsl.conf/path "[interop] appendWindowsPath=false missing"
if mount | grep -qE ' type (9p|drvfs) '; then fail mounts "a Windows drive is mounted: $(mount | grep -E ' type (9p|drvfs) ' | head -1)"; else pass mounts "no drvfs/9p mounts"; fi

for u in sgperf sgperf-app sgperf-signer; do
  id "$u" >/dev/null 2>&1 && pass "user/$u" "$(id "$u")" || fail "user/$u" "missing (run setup-distro.sh)"
done
if id -nG sgperf 2>/dev/null | tr ' ' '\n' | grep -qxE 'sudo|admin|root'; then fail user/sgperf-groups "sgperf is in an admin group"; else pass user/sgperf-groups "no admin group"; fi
if [ -f /etc/sudoers.d/scangrade-perf ] && visudo -cf /etc/sudoers.d/scangrade-perf >/dev/null 2>&1; then
  n="$(grep -cE '^sgperf ' /etc/sudoers.d/scangrade-perf)"
  [ "$n" = 2 ] && pass sudoers "2 narrow rules" || fail sudoers "expected 2 rules for sgperf, found $n"
else fail sudoers "/etc/sudoers.d/scangrade-perf missing or invalid"; fi

if nft list table inet scangrade_perf >/dev/null 2>&1; then pass egress/rule "nft table scangrade_perf loaded"; else fail egress/rule "nft table missing (systemctl start scangrade-perf-egress)"; fi
if runuser -u sgperf-app -- /usr/bin/python3 -I -c "import socket,sys
for h,p in (('1.1.1.1',443),('8.8.8.8',53)):
    try: socket.create_connection((h,p),4).close(); sys.exit(1)
    except OSError: pass" 2>/dev/null; then pass egress/test "sgperf-app cannot leave loopback"
else fail egress/test "sgperf-app reached the internet"; fi

v="$(/usr/lib/postgresql/16/bin/postgres --version 2>/dev/null)"; [[ "$v" == *") 16."* ]] && pass postgresql "$v" || fail postgresql "PostgreSQL 16 missing"
if ss -ltn 2>/dev/null | grep -q ':5432 '; then fail postgresql/shared "something listens on 5432 (a shared cluster)"; else pass postgresql/shared "no shared cluster on 5432"; fi
v="$(/opt/scangrade-perf/redis/bin/redis-server --version 2>/dev/null)"; [[ "$v" == *"v=7.4."* ]] && pass redis "${v%% sha=*}" || fail redis "Redis 7.4 missing"
if ss -ltn 2>/dev/null | grep -q ':6379 '; then fail redis/shared "something listens on 6379 (a shared Redis)"; else pass redis/shared "no shared Redis on 6379"; fi
v="$(/opt/scangrade-perf/bin/postgrest --version 2>/dev/null | head -1)"; [[ "$v" == *"12.2.3"* ]] && pass postgrest "$v" || fail postgrest "PostgREST 12.2.3 missing"
[ -x /usr/bin/openssl ] && pass openssl "$(/usr/bin/openssl version)" || fail openssl "/usr/bin/openssl missing"
/usr/bin/python3 -I -c "import cryptography" 2>/dev/null && pass python "$(/usr/bin/python3 --version) + cryptography" || fail python "python3-cryptography missing"

S=/usr/local/lib/scangrade-perf/sign-report
if [ -x "$S" ] && [ "$(stat -c '%U %a' "$S")" = "root 755" ]; then pass signer/helper "$S (root, 755)"; else fail signer/helper "$S missing or not root-owned 755"; fi
H=/usr/local/lib/scangrade-perf/job-started-hook.sh
if [ -x "$H" ] && [ "$(stat -c '%U %a' "$H")" = "root 755" ]; then pass runner/job-hook "$H (root, 755)"; else fail runner/job-hook "$H missing or not root-owned 755"; fi
K=/etc/scangrade-perf-signer/runner.key
if [ -f "$K" ]; then
  [ "$(stat -c '%U %a' "$K")" = "sgperf-signer 400" ] && pass signer/key "owner sgperf-signer, mode 400" || fail signer/key "expected sgperf-signer 400, got $(stat -c '%U %a' "$K")"
  if runuser -u sgperf -- test -r "$K"; then fail signer/key-isolation "sgperf can read the key"; else pass signer/key-isolation "sgperf cannot read the key"; fi
  if runuser -u sgperf-app -- test -r "$K"; then fail signer/key-isolation2 "sgperf-app can read the key"; else pass signer/key-isolation2 "sgperf-app cannot read the key"; fi
  pub="$(/usr/bin/openssl pkey -in "$K" -pubout 2>/dev/null)"
  if [ -f /etc/scangrade-perf-runner/runner.pub ] && [ "$pub" = "$(cat /etc/scangrade-perf-runner/runner.pub)" ]; then pass signer/pub "runner.pub matches the key"; else fail signer/pub "runner.pub missing or does not match the key"; fi
else fail signer/key "no key yet (keygen.sh)"; fi

if [ -f "$CFG" ] && jq -e . "$CFG" >/dev/null 2>&1; then
  pass config "$CFG"
  rev="$(jq -r '.policy.workflow_revision // ""' "$CFG")"
  [[ "$rev" =~ ^[0-9a-f]{40}$ ]] && pass config/revision "$rev" || warn config/revision "policy.workflow_revision not set yet (after the merge, see README)"
  [ "$(jq -r '.port' "$CFG")" = "$(jq -r '.policy.port' "$CFG")" ] && pass config/port "$(jq -r '.port' "$CFG")" || fail config/port "port differs from policy.port"
  [ "$(jq -r '.app_user' "$CFG")" = sgperf-app ] && pass config/app_user "sgperf-app" || fail config/app_user "app_user must be sgperf-app"
  [ "$(jq -r '.require_egress_block' "$CFG")" = true ] && pass config/egress "required" || fail config/egress "require_egress_block must be true"
  [ "$(jq -r '.test_oidc_token_file // ""' "$CFG")" = "" ] && pass config/no-test-token "none" || fail config/no-test-token "test_oidc_token_file must not be set on the real runner"
  port="$(jq -r '.port' "$CFG")"
  if ss -ltn 2>/dev/null | grep -q ":$port "; then fail port "127.0.0.1:$port is busy"; else pass port "$port free"; fi
else fail config "$CFG missing or not JSON"; fi

R=/home/sgperf/actions-runner
if [ -f "$R/.runner" ]; then
  pass runner/registered "$(jq -r '.agentName + " -> " + .gitHubUrl' "$R/.runner" 2>/dev/null)"
  unit="$(cat "$R/.service" 2>/dev/null)"
  if [ -n "$unit" ] && systemctl is-active --quiet "$unit"; then pass runner/service "$unit active"; else warn runner/service "${unit:-service} not active (Start-IsolatedRunner.ps1)"; fi
  if grep -qx "ACTIONS_RUNNER_HOOK_JOB_STARTED=$H" "$R/.env" 2>/dev/null; then pass runner/job-hook-wired "only the reviewed workflow can run"; else fail runner/job-hook-wired "$R/.env lacks ACTIONS_RUNNER_HOOK_JOB_STARTED=$H (rerun register-runner.sh)"; fi
  [ "$(stat -c %U "$R")" = sgperf ] && pass runner/owner "runs as sgperf" || fail runner/owner "$R not owned by sgperf"
else warn runner/registered "not registered yet"; fi

mem=$(awk '/MemTotal/{print int($2/1024/1024)}' /proc/meminfo); cpu=$(nproc)
[ "$mem" -ge 7 ] && pass resources/memory "${mem} GiB" || warn resources/memory "${mem} GiB (8 GiB recommended in .wslconfig)"
[ "$cpu" -ge 4 ] && pass resources/cpu "$cpu" || warn resources/cpu "$cpu (4 recommended in .wslconfig)"
free_gb=$(df -BG --output=avail /var/lib | tail -1 | tr -dc 0-9)
[ "$free_gb" -ge 15 ] && pass resources/disk "${free_gb} GiB free" || warn resources/disk "${free_gb} GiB free (15 GiB recommended)"
others="$(ss -ltnH 2>/dev/null | awk '{print $4}' | grep -vE '^(127\.[0-9.]+(%lo)?|\[::1\](%lo)?):' | tr '\n' ' ')"
[ -z "$others" ] && pass listeners "nothing listens off loopback" || warn listeners "listening off loopback: $others"

echo
if [ "$FAILS" -gt 0 ]; then echo "preflight: $FAILS check(s) FAILED"; exit 1; fi
echo "preflight: all required checks passed"
