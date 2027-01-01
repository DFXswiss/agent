#!/bin/bash
# agent-resources: cpus=1
# Prepares a fresh test VM for scripts/coordinator_trial.py, as root in the root of the checkout: a Python environment
# with the hub's packages and its native module, and a throwaway PostgreSQL on 127.0.0.1:55432. What the trial needs of
# the environment goes to /opt/trial/env. The steps are those of scripts/measuring_setup.sh without its web parts.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
env=/opt/trial/env
python3 -m venv /opt/trial
echo 'export PATH=/opt/trial/bin:$PATH' > "$env"
. "$env"
apt-get update -qq
apt-get install -y -qq --no-install-recommends postgresql git curl build-essential > /dev/null
bin=$(find /usr/lib/postgresql -mindepth 2 -maxdepth 2 -name bin | sort -V | tail -1)
{
  echo "export CARGO_HOME=/opt/cargo RUSTUP_HOME=/opt/rustup"
  echo "export PATH=$bin:/opt/cargo/bin:\$PATH"
} >> "$env"
. "$env"
curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal --no-modify-path
pip install -q -e '.[test,platform,platform-test,login]'
pip wheel -q --no-deps --wheel-dir /opt/opaque ./native/opaque
pip install -q --no-index --no-deps /opt/opaque/agent_opaque-*.whl

install -d -o postgres -g postgres /srv/trial
echo postgres > /tmp/trial-pw && chmod 644 /tmp/trial-pw
runuser -u postgres -- "$bin/initdb" -D /srv/trial/data -U postgres -A scram-sha-256 --pwfile=/tmp/trial-pw -E UTF8 \
  > /dev/null
# 400 connections for hubs side by side. Each line of the log begins with the time and the connection, by which
# tests/platform/trial/where.py finds the server's own time of a slow statement
runuser -u postgres -- "$bin/pg_ctl" -w -D /srv/trial/data -l /srv/trial/log \
  -o "-p 55432 -k /tmp -c listen_addresses=127.0.0.1 -c max_connections=400 -c log_line_prefix='%n %p '" start > /dev/null
echo "export AGENT_HUB_TEST_POSTGRES=postgresql://postgres:postgres@127.0.0.1:55432/postgres" >> "$env"
