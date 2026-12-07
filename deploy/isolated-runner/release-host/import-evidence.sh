#!/usr/bin/env bash
# Import a downloaded isolated-perf artifact on the RELEASE HOST, as root, then run the
# release check. The evidence is verified with the INSTALLED verifier before it is placed,
# so a bad download never lands in /var/lib/scangrade/isolated-perf/.
#
#   sudo bash import-evidence.sh <artifact.zip | unzipped dir> <full candidate SHA>
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
SRC="${1:-}" SHA="${2:-}"
ROOT=/var/lib/scangrade/isolated-perf
TRUST=/etc/scangrade/isolated-perf
CHECK="${CHECK_ESSAY_RELEASE:-/opt/scangrade/deploy/check_essay_release.py}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "usage: import-evidence.sh <artifact.zip|dir> <40-char SHA>" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
if ! { [ -f "$TRUST/verifier.py" ] && [ -f "$TRUST/policy.json" ] && [ -f "$TRUST/runner.pub" ]; }; then
  echo "trust root missing: run install-trust.sh first" >&2; exit 3
fi

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
if [ -d "$SRC" ]; then cp -r "$SRC"/. "$stage"/
elif [ -f "$SRC" ]; then /usr/bin/python3 -I -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$SRC" "$stage"
else echo "no such file or directory: $SRC" >&2; exit 2; fi
if ! { [ -f "$stage/report.json" ] && [ -f "$stage/report.sig" ]; }; then
  echo "refused: the artifact has no report.json + report.sig (an unsigned run did not pass)" >&2; exit 3
fi
if [ -f "$stage/SHA256SUMS" ]; then (cd "$stage" && sha256sum --quiet -c SHA256SUMS) || { echo "refused: SHA256SUMS mismatch" >&2; exit 3; }; fi

# The same invocation deploy/scangrade-deploy.sh uses, on the staged copy.
/usr/bin/python3 -I "$TRUST/verifier.py" "$SHA" "$stage/report.json" "$stage/report.sig"
echo "verified with $TRUST/verifier.py"

install -d -m 0755 -o root -g root /var/lib/scangrade "$ROOT" "$ROOT/$SHA"
install -m 0644 -o root -g root "$stage/report.json" "$ROOT/$SHA/report.json"
install -m 0644 -o root -g root "$stage/report.sig" "$ROOT/$SHA/report.sig"
echo "imported to $ROOT/$SHA/"
if [ -f "$CHECK" ]; then
  /usr/bin/python3 "$CHECK" --candidate "$SHA" || { echo "check_essay_release.py did not pass (see JSON above; OCR models are checked too)" >&2; exit 1; }
else
  echo "note: $CHECK not found; run deploy/check_essay_release.py --candidate $SHA from the release checkout"
fi
