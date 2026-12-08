#!/usr/bin/env bash
# Install the isolated-performance trust root on the RELEASE HOST, as root:
#   /etc/scangrade/isolated-perf/verifier.py   (deploy/isolated_perf_verifier.py from reviewed main)
#   /etc/scangrade/isolated-perf/policy.json   (pinned workflow revision + limits)
#   /etc/scangrade/isolated-perf/runner.pub    (the WSL runner's Ed25519 PUBLIC key)
# These are exactly the paths deploy/scangrade-deploy.sh and deploy/check_essay_release.py
# read; neither changes. Without --apply it only validates and prints the plan.
#
#   sudo bash install-trust.sh --verifier deploy/isolated_perf_verifier.py \
#        --policy policy.json --pub runner.pub [--apply]
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
DEST=/etc/scangrade/isolated-perf
VERIFIER="" POLICY="" PUB="" APPLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --verifier) VERIFIER="$2"; shift 2 ;;
    --policy) POLICY="$2"; shift 2 ;;
    --pub) PUB="$2"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if ! { [ -f "$VERIFIER" ] && [ -f "$POLICY" ] && [ -f "$PUB" ]; }; then
  echo "need --verifier, --policy and --pub files" >&2; exit 2
fi

grep -q 'Verify a detached Ed25519 signature issued by the isolated performance runner' "$VERIFIER" \
  || { echo "refused: $VERIFIER is not deploy/isolated_perf_verifier.py" >&2; exit 3; }
/usr/bin/python3 -I - "$POLICY" <<'PY' || { echo "refused: policy.json is not valid (see above)" >&2; exit 3; }
import json, math, re, sys
p = json.load(open(sys.argv[1], encoding="utf-8"))
need = {"workflow_revision", "port", "max_age_seconds", "min_sessions", "max_p95_ms"}
missing = need - set(p)
if missing:
    sys.exit(f"missing keys: {sorted(missing)}")
if not re.fullmatch(r"[0-9a-f]{40}", str(p["workflow_revision"])):
    sys.exit("workflow_revision must be the 40-character tooling revision (fill it after the merge)")
if type(p["port"]) is not int or not 1024 <= p["port"] <= 65535:
    sys.exit("port must be an integer 1024-65535")
for k in ("max_age_seconds", "min_sessions", "max_p95_ms"):
    if type(p[k]) not in (int, float) or not math.isfinite(p[k]) or p[k] <= 0:
        sys.exit(f"{k} must be a positive number")
print("policy ok:", json.dumps(p, sort_keys=True))
PY
/usr/bin/openssl pkey -pubin -in "$PUB" -noout -text 2>/dev/null | grep -q 'ED25519' \
  || { echo "refused: $PUB is not an Ed25519 public key" >&2; exit 3; }
if grep -q 'PRIVATE KEY' "$PUB"; then echo "refused: that is a PRIVATE key; only the public key belongs here" >&2; exit 3; fi

echo "plan:"
for f in "$VERIFIER:verifier.py" "$POLICY:policy.json" "$PUB:runner.pub"; do
  src="${f%%:*}"; name="${f##*:}"
  echo "  $DEST/$name  <- $src  sha256=$(sha256sum "$src" | cut -d' ' -f1)"
done
if [ "$APPLY" != 1 ]; then echo "(dry run; add --apply to install)"; exit 0; fi
[ "$(id -u)" = 0 ] || { echo "--apply needs root" >&2; exit 1; }
install -d -m 0755 -o root -g root /etc/scangrade "$DEST"
install -m 0644 -o root -g root "$VERIFIER" "$DEST/verifier.py"
install -m 0644 -o root -g root "$POLICY" "$DEST/policy.json"
install -m 0644 -o root -g root "$PUB" "$DEST/runner.pub"
ls -l "$DEST"
echo "installed. Check with: sudo /usr/bin/python3 /opt/scangrade/deploy/check_essay_release.py --candidate <SHA>"
