#!/bin/bash
# agent-resources: cpus=1
# Prepares a fresh VM of a measuring run (ADR-2852, `.agent/measuring.json`), as root in the root of the checkout.
# `KIND` is `test`, `time` or `enter`, `HEAD` the measured commit. What the later commands need of the environment goes to
# /opt/measuring/env. The test runs start as the account `measuring`: their tests are written for no root, as in CI.
# It prepares what every heavy run needs (`needs` of tests/platform/heavy-suites.json), one run per VM.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
env=/opt/measuring/env
python3 -m venv /opt/measuring
echo 'export PATH=/opt/measuring/bin:$PATH' > "$env"
. "$env"
if [ "$KIND" = enter ]; then # the scripts that enter need no package
  # the hub takes over the lines of the files, so a row only an entry has needs one (ADR-3245)
  python3 scripts/last_test_results.py --new
  python3 scripts/response_times.py --new
  exit 0
fi

apt-get update -qq
apt-get install -y -qq --no-install-recommends postgresql git curl build-essential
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
if [ "$KIND" = time ]; then exit 0; fi # each measurement starts a server of its own

# some runs compare the files with the history, which GitHub's archive has none of; old contents come when asked for
git init -q
git remote add origin https://github.com/DFXswiss/agent.git
git fetch -q --filter=blob:none origin "$HEAD"
git update-ref refs/remotes/origin/develop "$HEAD"
git reset -q --mixed "$HEAD"
major=$(tr -dc '0-9.' < web/.nvmrc | cut -d. -f1)
curl -fsSL "https://deb.nodesource.com/setup_$major.x" | bash - > /dev/null
apt-get install -y -qq nodejs opus-tools openssh-server socat sudo tmux x11vnc
ln -sf /usr/bin/node /usr/bin/npm /usr/bin/npx /usr/local/bin/ # the VM may bring another version there, first on PATH
hash -r
node --version | grep "^v$major\."
npm ci --silent --prefix contracts
npm ci --silent --prefix web
export PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
python -m playwright install --with-deps chromium > /dev/null
(cd web && npx playwright install --with-deps chromium > /dev/null)

install -d -o postgres -g postgres /srv/measuring
echo postgres > /tmp/pw && chmod 644 /tmp/pw
runuser -u postgres -- "$bin/initdb" -D /srv/measuring/data -U postgres -A scram-sha-256 --pwfile=/tmp/pw -E UTF8 > /dev/null
runuser -u postgres -- "$bin/pg_ctl" -w -D /srv/measuring/data -l /srv/measuring/log \
  -o '-p 55432 -k /tmp -c listen_addresses=127.0.0.1' start > /dev/null
# the two servers of the legacy runs, without a password as there
for port in 55433 55434; do
  runuser -u postgres -- "$bin/initdb" -D "/srv/measuring/legacy-$port" -U agent -A trust -E UTF8 > /dev/null
  runuser -u postgres -- "$bin/pg_ctl" -w -D "/srv/measuring/legacy-$port" -l "/srv/measuring/legacy-$port.log" \
    -o "-p $port -k /tmp -c listen_addresses=127.0.0.1" start > /dev/null
done
if ! command -v docker > /dev/null; then apt-get install -y -qq docker.io docker-compose-v2 > /dev/null; fi
server=postgresql://postgres:postgres@127.0.0.1:55432/postgres
{
  echo "export AGENT_HUB_TEST_POSTGRES=$server"
  echo "export AGENT_TEST_PG='host=127.0.0.1 port=55433 user=agent dbname=postgres'"
  echo "export AGENT_CORE_TEST_POSTGRES='host=127.0.0.1 port=55434 user=agent dbname=postgres'"
  echo "export A38_TEST_DOCKER=1"
  echo "export WEB_E2E_PYTHON=python"
  echo "export PYTHONPATH=deploy/monitoring"
  echo "export PLAYWRIGHT_BROWSERS_PATH=$PLAYWRIGHT_BROWSERS_PATH"
  echo "export HOME=/home/measuring"
} >> "$env"
# it waits for the disk as in production (no scripts/ci_postgres_throwaway.sql): some of the runs report times
psql "$server" -q -v ON_ERROR_STOP=1 -f scripts/ci_postgres_observe.sql > /dev/null

useradd --create-home --shell /bin/bash --groups docker measuring
echo 'measuring ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/measuring
chown -R measuring: . /opt/measuring /opt/cargo /opt/rustup /opt/browsers /home/measuring
