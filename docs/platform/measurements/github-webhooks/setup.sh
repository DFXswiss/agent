#!/usr/bin/env bash
# agent-resources: cpus=2 memory=4GiB
# Prepares a work VM for the ADR-1191 measurement of POST /v1/github/webhooks (measure.py): PostgreSQL 16 and the
# hub's Python in /root/venv, the repository copied to /root/agent. Usage: setup.sh <repository root>
set -euo pipefail
SRC=${1:-/workspace/repos/dfxswiss/agent}
export DEBIAN_FRONTEND=noninteractive
if ! ls /usr/lib/postgresql/16/bin/postgres >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y -qq postgresql-common >/dev/null
  /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y >/dev/null
  apt-get install -y -qq postgresql-16 >/dev/null
fi
pg_ctlcluster 16 main start || true
su postgres -c "psql -qc \"ALTER USER postgres PASSWORD 'bench'\""
rm -rf /root/agent && cp -a "$SRC" /root/agent
cd /root/agent
python3 -m venv /root/venv
/root/venv/bin/pip install -q --upgrade pip
/root/venv/bin/pip install -q -e ".[platform,hub,platform-test]"
/root/venv/bin/python -c "import agent_hub, uvicorn; print('ok', uvicorn.__version__)"
nproc; free -g; /root/venv/bin/python --version; psql --version
