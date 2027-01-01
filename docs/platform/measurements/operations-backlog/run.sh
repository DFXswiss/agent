#!/usr/bin/env bash
# Runs measure.py of this directory in a fresh Ubuntu VM: installs PostgreSQL and the packages, starts a database of its
# own and passes every argument on. Run it as root in the root of the checkout to measure.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export DEBIAN_FRONTEND=noninteractive
{
  apt-get update -q
  apt-get install -y -q postgresql python3-venv
  python3 -m venv /tmp/venv
  /tmp/venv/bin/pip install -q -e '.[platform,platform-test]' py-spy
} > /tmp/install.log 2>&1 || { tail -40 /tmp/install.log; exit 1; }
export PATH="/tmp/venv/bin:$PATH" PYTHONPATH="$PWD/src:$PWD:$PWD/scripts"
exec python - "$here/measure.py" "$@" <<'PYTHON'
import os
import subprocess
import sys

import measure_response_time

with measure_response_time.server() as url:
    done = subprocess.run([sys.executable, *sys.argv[1:]], env={**os.environ, "AGENT_HUB_TEST_POSTGRES": url})
raise SystemExit(done.returncode)
PYTHON
