"""Hub test server of the web Playwright suite (WEB-01): the real `python -m agent_hub` on its own database.

Creates a throwaway database with fresh owner and writer roles on the superuser connection of
`AGENT_HUB_TEST_POSTGRES` (pattern of `tests/platform/hub/conftest.py`), applies the migrations with
`python -m agent_hub.db migrate`, runs `python -m agent_hub serve` on `--port` with the compiled test platform root key,
and drops database and roles again when it is stopped (SIGTERM/SIGINT) or the hub exits. The hub serves the web build
from its static directory under the production CSP. With `--director-port`, the device double of the suite
(`scripts/hub_test_director.py`, decision WEB-04) runs next to it on the same database.

Every Playwright test reaches the hub from the same loopback address, so the anonymous rate limit of 03-api.md
section 1 (30 per minute per source address, `agent_hub.http.limits`) would refuse the suite's sign-in ceremonies
after a few tests. The test hub therefore runs with the anonymous limit raised to `ANONYMOUS_PER_MINUTE` (only in
this process; the limit itself is tested by the hub's own suite). Decision WEB-03. For the same reason the limit of
`POST /v1/recovery/begin` per source address (5 per hour) is raised to `RECOVERY_PER_SOURCE`; the limit per recovery
ID (20 per day, counted in the database) stays, so the suite still sees a real `429` (decision WEB-14). The limit per
browser session (600 per minute) is raised to `SESSION_PER_MINUTE` as well: the volume gate (KOR-35) signs one user in
for many views in a row, and the views it measures read every page of large lists (the limit is tested by the hub's
own suite).

With `--volume-cache DIR` (a lane of the volume gate, decisions/HOT-21.md) the volume data set comes from the cache
of `scripts/hub_test_volume_cache.py`: a usable entry is restored into the migrated database before the hub starts
(with the entry's hub signing key, its state handed to the device double); without one, the lane that takes the
seeding lock lets its device double seed at once and store a new entry, and the other lanes wait for it - with
`--ready-within SECONDS` (the caller's wait for the hub) only while a restore still fits before that deadline; then
such a lane takes the seeding lock if it is free and seeds as the first lane does, else it seeds its own data set
without storing it (`volume_data`).

The lanes of a run start side by side on one PostgreSQL server, and each migration applies every file in one
transaction that holds a lock on each object it creates until it commits. Several such transactions at once overflow
the server's shared lock table (`max_locks_per_transaction` x `max_connections`, 6400 slots with the defaults of the
CI service: seven lanes ended `failed migrate` with `out of shared memory`, run 49758860974). So a lane migrates only
while it holds the advisory lock MIGRATE_LANES_LOCK of the superuser connection (`one_migration_at_a_time`); the other
lanes wait for it, and the hub and its data set still start side by side.

With `--release-trust-fixture-dir DIR` (the browser regression of the release gate, ADR-1821) the test hub reads the
release gate's trusted configuration from DIR, an existing absolute directory the caller made for this run alone, as
a fixture owned by the hub's own user: only then does the hub get `AGENT_HUB_RELEASE_TRUST_DIR=DIR` and
`AGENT_HUB_RELEASE_TRUST_FIXTURE=1` (`release_fixture`). The hub never takes an `AGENT_HUB_*` variable of the caller's
environment (`child_base`), so an inherited one never reaches it; the production hub refuses the fixture at its start.

The test hub has no GitHub App, so the pull reader's job `pulls.read` could read nothing and would only write every
listed repository back to `not_configured`, once a second, over the state a test seeded
(`web/e2e/helpers/release-gate.ts`, `scripts/hub_test_glance.py`, `scripts/hub_test_volume.py`): since the release page
locks an approval while the reader does not read (`checks_unread`), a release could never be approved. The test hub
therefore runs without that job; the hub's own suite tests it (`tests/platform/hub/pulls/test_pull_reader.py`).
Without the App it has no merge executor either, so the job `evaluation.hold` would hold every pull request a test
seeded as ready to merge with `executor_unavailable`: it runs without that job as well
(`tests/platform/hub/evaluation/test_hold.py` tests it).

    python scripts/hub_test_server.py --port 20262 --root-key <b64u> [--director-port 20264] [--volume-cache DIR]
        [--ready-within SECONDS] [--release-trust-fixture-dir DIR]
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from agent_hub.db.migrate import OWNER_VARIABLE, WRITER_VARIABLE

TEST_POSTGRES = "AGENT_HUB_TEST_POSTGRES"
ROLE_ATTRIBUTES = sql.SQL("LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
MODEL_CATALOG = Path(__file__).resolve().parents[1] / "contracts" / "model-catalog.example.json"
DIRECTOR = Path(__file__).resolve().parent / "hub_test_director.py"
VOLUME_CACHE = Path(__file__).resolve().parent / "hub_test_volume_cache.py"
ANONYMOUS_PER_MINUTE = 100_000
RECOVERY_PER_SOURCE = 100_000
SESSION_PER_MINUTE = 100_000
MIGRATE_LANES_LOCK = 742180190
"""The advisory lock of the superuser connection that one lane holds while it migrates (module docstring); a key the
hub itself does not use (its locks 742180100 and up are taken in the lane's own database)."""
# `python -m agent_hub serve` with the anonymous limit of the test hub (see the module docstring) and every feature on:
# the test hub never reads the shipped switches of `src/agent_hub/features.json`, so switching a feature on or off is a
# change of that file's line only (CONTRIBUTING.md, "Switching a feature on or off is a one-line change"), and without
# the pull reader's job and the job of the merge holds (module docstring). Its device pool keeps 10 connections, because
# several test hubs share one server of 100 connections (HOT-21)
LAUNCH = (
    "import runpy, sys\n"
    "import agent_hub.features as features\n"
    "features.switches = lambda hub_url, path=features.PATH: features.Switches(\n"
    "    features.environment_of(hub_url), frozenset(features.FEATURES))\n"
    "import agent_hub.http.limits as limits\n"
    "limits.PER_MINUTE['anonymous'] = int(sys.argv[1])\n"
    "limits.PER_MINUTE['session'] = int(sys.argv[3])\n"
    "import functools\n"
    "import agent_hub.auth.recovery as recovery\n"
    "recovery.SourceLimit = functools.partial(recovery.SourceLimit, limit=int(sys.argv[2]))\n"
    "import agent_hub.pulls.jobs as pull_jobs\n"
    "pull_jobs.JOBS = tuple(job for job in pull_jobs.JOBS if job.name != 'pulls.read')\n"
    "import agent_hub.evaluation.jobs as evaluation_jobs\n"
    "evaluation_jobs.JOBS = tuple(job for job in evaluation_jobs.JOBS if job.name != 'evaluation.hold')\n"
    "import agent_hub.db.pool as pool\n"
    "pool.DEVICE_POOL_MAX = 10\n"
    "sys.argv = ['agent_hub', 'serve']\n"
    "runpy.run_module('agent_hub', run_name='__main__', alter_sys=True)\n"
)


def admin_params(environ: dict[str, str]) -> dict[str, Any]:
    value = environ.get(TEST_POSTGRES)
    if not value:
        raise SystemExit(f"{TEST_POSTGRES} is not set (docs/platform/runbooks/local-development-and-tests.md)")
    params = conninfo_to_dict(value)
    if not params.get("host") or str(params["host"]).startswith("/"):
        raise SystemExit(f"{TEST_POSTGRES} must name a TCP host")
    return params


def url(params: dict[str, Any], role: str, password: str, database: str) -> str:
    host = str(params["host"])
    sslmode = "disable" if host in {"localhost", "::1"} or host.startswith("127.") else "require"
    return f"postgresql://{role}:{password}@{host}:{params.get('port') or 5432}/{database}?sslmode={sslmode}"


@contextmanager
def one_migration_at_a_time(params: dict[str, Any]) -> Iterator[None]:
    """Hold MIGRATE_LANES_LOCK on the superuser connection of `params` for the block; a lane that holds it is waited
    for. The lock ends with the connection, also when the lane is stopped while it waits or migrates."""
    with psycopg.connect(**params, autocommit=True) as admin:
        admin.execute("SELECT pg_catalog.pg_advisory_lock(%s)", (MIGRATE_LANES_LOCK,))
        yield


def volume_cache() -> Any:
    """`scripts/hub_test_volume_cache.py` (scripts/ is no package)."""
    spec = importlib.util.spec_from_file_location("hub_test_volume_cache", VOLUME_CACHE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WAIT_SECONDS = 2.0
"""How often a lane waiting for another lane's seed looks for the entry."""
STARTED = time.monotonic()
"""When this module was loaded, a few seconds after the caller spawned the process and started its wait for the hub
(`--ready-within`); `RESTORE_RESERVE` covers that difference."""
RESTORE_RESERVE = 240.0
"""Seconds of a lane's start deadline (`--ready-within`) kept for noticing the entry, restoring it and starting the hub:
a lane waits for another lane's entry only until `deadline - RESTORE_RESERVE`, then seeds its own data set. Measured
with the two volume lanes alone on four cores (#1641): the entry seen 2 s after the lock went, its restore 11 s, the
hub spawned at once; the full suite's load (15 to 20 on four cores) slows that about fivefold, so 240 s keeps more
than three times that."""


def deadline_of(ready_within: float | None) -> float | None:
    """The moment (on `time.monotonic`) the hub must answer: `ready_within` seconds after this process started."""
    return None if ready_within is None else STARTED + ready_within


def volume_data(
    cache: Path,
    admin_url: str,
    signing_key: str,
    renew: Callable[[], None],
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[str, dict[str, str]]:
    """The cached volume data set restored into the database at `admin_url`, or how the device double seeds and stores
    a new one: the hub's signing key and the device double's environment. Without a usable entry one lane takes the
    seeding lock and seeds; the others wait for its entry (or take the lock over when its holder ended without one).
    An entry that cannot be restored is removed, the database made anew (`renew`) and the data set seeded instead.

    `deadline` (on `clock`) is the moment the lane's hub must answer: once a restore no longer fits before it
    (`RESTORE_RESERVE`), the lane stops waiting and takes no entry any more, also one stored a moment ago: its restore
    would no longer fit. A free seeding lock (its holder ended, with or without an entry) it still takes and seeds as
    the first lane does; while another lane holds it, it returns no environment, so its
    device double seeds when the lane's first volume worker asks for the data set (`POST /volume/seed`), and that seed
    is not stored. Waiting longer could only make the lane miss its start; the other lane's seed runs on untouched
    until then."""
    module = volume_cache()
    name = module.key(server_major=module.server_major(admin_url))
    waiting = False
    while True:
        late = deadline is not None and clock() + RESTORE_RESERVE >= deadline
        entry = None if late else module.usable(cache, name)
        if entry is not None:
            try:
                module.restore(admin_url, entry)
            except Exception as error:  # a damaged entry costs one seed, never a red run
                print(f"volume data set {name}: the cached entry failed ({error}), seeded instead", flush=True)
                shutil.rmtree(entry, ignore_errors=True)
                renew()
            else:
                print(f"volume data set {name}: restored from the cache", flush=True)
                state = (entry / "state.json").read_text()
                return (entry / "signing.key").read_text().strip(), {"WEB_E2E_VOLUME_STATE": state}
        lock = module.claim(cache, name)
        if lock is not None:
            break
        if late:
            print(f"volume data set {name}: the other lane's entry would come too late, seeding its own", flush=True)
            return signing_key, {}
        if not waiting:
            print(f"volume data set {name}: another lane seeds it, waiting for its entry", flush=True)
            waiting = True
        time.sleep(WAIT_SECONDS)
    print(f"volume data set {name}: not cached, seeding now", flush=True)
    seeding = {"WEB_E2E_VOLUME_SNAPSHOT": str(cache / name), "WEB_E2E_VOLUME_LOCK": str(lock)}
    return signing_key, {**seeding, "WEB_E2E_VOLUME_ADMIN_URL": admin_url, "WEB_E2E_HUB_SIGNING_KEY": signing_key}


def create_database(params: dict[str, Any], name: str, roles: Sequence[tuple[str, str]]) -> None:
    """The throwaway database, owned by the first of the fresh `roles` (name, password)."""
    with psycopg.connect(**params, autocommit=True) as admin:
        for role, password in roles:
            admin.execute(
                sql.SQL("CREATE ROLE {} {} PASSWORD {}").format(
                    sql.Identifier(role), ROLE_ATTRIBUTES, sql.Literal(password)
                )
            )
        admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(roles[0][0])))


RELEASE_TRUST_DIR = "AGENT_HUB_RELEASE_TRUST_DIR"
RELEASE_TRUST_FIXTURE = "AGENT_HUB_RELEASE_TRUST_FIXTURE"
"""The two settings of the release gate's fixture (`agent_hub.config`); set only by `--release-trust-fixture-dir`."""


def child_base(environ: Mapping[str, str]) -> dict[str, str]:
    """The caller's environment without any `AGENT_HUB_*` variable: what the hub and its helpers inherit."""
    return {key: value for key, value in environ.items() if not key.startswith("AGENT_HUB_")}


def fixture_dir(value: str) -> Path:
    """The argument of `--release-trust-fixture-dir`: an existing absolute directory, else a usage error."""
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError(f"{value} is not an absolute path")
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"{value} is no existing directory")
    return path


def release_fixture(directory: Path | None) -> dict[str, str]:
    """The fixture settings of the release gate for the hub: both with `--release-trust-fixture-dir`, else none."""
    if directory is None:
        return {}
    return {RELEASE_TRUST_DIR: str(directory), RELEASE_TRUST_FIXTURE: "1"}


def hub_environment(
    environ: Mapping[str, str],
    args: argparse.Namespace,
    writer_url: str,
    signing_key: str,
    blob_store: str | None = None,
) -> dict[str, str]:
    """The environment of the test hub: the caller's without its `AGENT_HUB_*` variables (`child_base`), the hub's
    own settings and, only with `--release-trust-fixture-dir`, the release gate's fixture (`release_fixture`).
    `blob_store` is the directory for the bytes of context objects (ADR-5846), which `main` creates for the hub it
    starts; the hub refuses to start without one."""
    store = {} if blob_store is None else {"AGENT_HUB_BLOB_STORE_DIR": blob_store}
    return {
        **store,
        **child_base(environ),
        "AGENT_HUB_PUBLIC_URL": f"http://localhost:{args.port}",
        "AGENT_HUB_DATABASE": writer_url,
        "AGENT_HUB_SIGNING_KEY": signing_key,
        "AGENT_HUB_HUB_KEY_ID": "hub-web-test",
        "AGENT_HUB_PLATFORM_ROOT_KEY": args.root_key,
        "AGENT_HUB_HOST": "127.0.0.1",
        # the suite's own loopback as the reverse proxy: a test agent names the computer it pairs from in
        # `X-Forwarded-For` (`web/e2e/helpers/agent.ts`), so the hub's limits of open pairings per source count
        # each agent apart; every request without the header keeps the loopback as its source
        "AGENT_HUB_TRUSTED_PROXIES": "127.0.0.1",
        "AGENT_HUB_PORT": str(args.port),
        "AGENT_HUB_MODEL_CATALOG": str(MODEL_CATALOG),
        **release_fixture(args.release_trust_fixture_dir),
    }


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--root-key", required=True)
    parser.add_argument("--director-port", type=int, default=None)
    parser.add_argument("--volume-cache", type=Path, default=None)
    # seconds from the start until the hub must answer (the caller's wait); bounds the wait for another lane's entry
    parser.add_argument("--ready-within", type=float, default=None)
    # the release gate's trusted configuration as a test fixture (module docstring); absent: the hub has none
    parser.add_argument("--release-trust-fixture-dir", type=fixture_dir, default=None)
    return parser.parse_args(argv)


def drop_database(params: dict[str, Any], name: str, roles: Sequence[str]) -> None:
    """Remove the database of a run and its roles."""
    with psycopg.connect(**params, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        for role in roles:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def main(argv: Sequence[str] | None = None) -> int:
    args = arguments(argv)
    environ = dict(os.environ)
    params = admin_params(environ)
    suffix = secrets.token_hex(6)
    name, owner, writer = f"t_web_{suffix}", f"t_web_owner_{suffix}", f"t_web_writer_{suffix}"
    owner_password, writer_password = secrets.token_hex(32), secrets.token_hex(32)
    create_database(params, name, ((owner, owner_password), (writer, writer_password)))
    hub: subprocess.Popen[bytes] | None = None
    director: subprocess.Popen[bytes] | None = None
    blob_store = tempfile.mkdtemp(prefix="agent-hub-blob-store-")
    volume_env: dict[str, str] = {}

    def stop(signum: int, _frame: FrameType | None) -> None:
        if hub is not None:
            hub.terminate()
            return
        # still preparing (migration, restore): end now; the cleanup below runs without further interruption
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        base = child_base(environ)
        writer_url = url(params, writer, writer_password, name)
        migrate_env = {**base, OWNER_VARIABLE: url(params, owner, owner_password, name), WRITER_VARIABLE: writer_url}

        def migrate() -> None:
            with one_migration_at_a_time(params):
                subprocess.run([sys.executable, "-m", "agent_hub.db", "migrate"], env=migrate_env, check=True)

        def renew() -> None:
            with psycopg.connect(**params, autocommit=True) as admin:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
                admin.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(owner))
                )
            migrate()

        migrate()
        signing_key = secrets.token_hex(32)
        if args.volume_cache is not None:
            admin_url = make_conninfo(**{**params, "dbname": name})
            signing_key, volume_env = volume_data(
                args.volume_cache, admin_url, signing_key, renew, deadline=deadline_of(args.ready_within)
            )
        hub_env = hub_environment(environ, args, writer_url, signing_key, blob_store)
        hub = subprocess.Popen(
            [
                sys.executable,
                "-c",
                LAUNCH,
                str(ANONYMOUS_PER_MINUTE),
                str(RECOVERY_PER_SOURCE),
                str(SESSION_PER_MINUTE),
            ],
            env=hub_env,
        )
        if args.director_port is not None:
            command = [
                sys.executable,
                str(DIRECTOR),
                "--port",
                str(args.director_port),
                "--hub",
                hub_env["AGENT_HUB_PUBLIC_URL"],
            ]
            director = subprocess.Popen(command, env={**base, **volume_env, "AGENT_HUB_DATABASE": writer_url})
        return hub.wait()
    finally:
        if director is not None:
            director.terminate()
            director.wait()
        shutil.rmtree(blob_store, ignore_errors=True)
        if "WEB_E2E_VOLUME_LOCK" in volume_env:
            volume_cache().release(Path(volume_env["WEB_E2E_VOLUME_LOCK"]))
        drop_database(params, name, (writer, owner))


if __name__ == "__main__":
    sys.exit(main())
