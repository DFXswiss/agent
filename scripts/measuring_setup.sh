#!/bin/bash
# agent-resources: cpus=1
# Prepares a fresh VM of a measuring run (ADR-2852, `.agent/measuring.json`), as root in the root of the checkout.
# `KIND` is `test`, `time` or `enter`. What the later commands need of the environment goes to /root/measuring.env.
# The suites' own preparation stands in .github/workflows/due-tests.yml; this one serves every run, one per VM.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
env=/root/measuring.env
echo 'export PATH=/root/measuring/bin:$PATH' > "$env"
python3 -m venv /root/measuring
. /root/measuring/bin/activate
if [ "$KIND" = enter ]; then exit 0; fi # the scripts that enter need no package

apt-get update -qq
apt-get install -y -qq --no-install-recommends postgresql git curl build-essential
bin=$(find /usr/lib/postgresql -mindepth 2 -maxdepth 2 -name bin | sort -V | tail -1)
curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal
echo "export PATH=$bin:/root/.cargo/bin:\$PATH" >> "$env"
. "$env"
pip install -q -e '.[test,platform,platform-test,login]'
pip wheel -q --no-deps --wheel-dir /root/opaque ./native/opaque
pip install -q --no-index --no-deps /root/opaque/agent_opaque-*.whl
if [ "$KIND" = time ]; then exit 0; fi # each measurement starts a server of its own

# some runs ask git for the files of the checkout, which GitHub's archive has none of
git init -q
git add -A
git -c user.name=measuring -c user.email=measuring@example.invalid commit -q -m measured
major=$(tr -dc '0-9.' < web/.nvmrc | cut -d. -f1)
curl -fsSL "https://deb.nodesource.com/setup_$major.x" | bash - > /dev/null
apt-get install -y -qq nodejs opus-tools openssh-server tmux
npm ci --silent --prefix contracts
npm ci --silent --prefix web
python -m playwright install --with-deps chromium > /dev/null
(cd web && npx playwright install --with-deps chromium > /dev/null)

install -d -o postgres -g postgres /srv/measuring
echo postgres > /tmp/pw && chmod 644 /tmp/pw
runuser -u postgres -- "$bin/initdb" -D /srv/measuring/data -U postgres -A scram-sha-256 --pwfile=/tmp/pw -E UTF8 > /dev/null
runuser -u postgres -- "$bin/pg_ctl" -w -D /srv/measuring/data -l /srv/measuring/log \
  -o '-p 55432 -k /tmp -c listen_addresses=127.0.0.1' start > /dev/null
server=postgresql://postgres:postgres@127.0.0.1:55432/postgres
{
  echo "export AGENT_HUB_TEST_POSTGRES=$server"
  echo "export AGENT_CORE_TEST_POSTGRES=$server"
} >> "$env"
psql "$server" -q -v ON_ERROR_STOP=1 -f scripts/ci_postgres_observe.sql > /dev/null
