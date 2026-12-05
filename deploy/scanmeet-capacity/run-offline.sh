#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
python_bin="${PYTHON_BIN:-python3}"
"$python_bin" - <<'PY'
import sys
from importlib.metadata import version
if sys.version_info < (3, 12):
    raise SystemExit("Python 3.12 or later is required")
for distro in ("pytest", "livekit-api", "openpyxl", "reportlab", "PyMuPDF"):
    print(f"{distro}=={version(distro)}")
if version("livekit-api") != "1.2.1":
    raise SystemExit("Install the ScanMeet requirements-live.txt pin into the test environment")
PY
# Fixtures never require network or credentials. Clearing proxy variables avoids
# test-only placeholder clients needing the optional SOCKS transport package.
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u http_proxy -u https_proxy -u all_proxy \
  "$python_bin" -m pytest -q --tb=short \
  tests/unit/test_scanmeet_capacity.py tests/unit/test_scanmeet_class_media.py \
  tests/unit/test_scanmeet_class_worker.py tests/unit/test_scanmeet_room_routes.py \
  tests/unit/test_scanmeet_attendance.py tests/unit/test_tailwind_class_names.py
npm --prefix deploy/scanmeet-capacity test
