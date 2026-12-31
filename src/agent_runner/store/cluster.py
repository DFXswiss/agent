"""The runner's own PostgreSQL cluster under `$AGENT_RUNNER_HOME/pg` (05-runner.md section 1.4, ADR-022).

Cluster lifecycle reuses the legacy `agent_cli.pg` imported read-only (00-overview.md section 5): listening on
127.0.0.1 only, own port file, `LC_ALL=C`, start, stop and status through `pg_ctl`. Importing it has no side effects.
The runner keeps its data in the database `agent_runner` of that cluster.

Authentication (`ensure_device_cluster`, the `ensure` of `device_tools()`): the store accepts exactly one login, the
role `agent` with the cluster's own password over 127.0.0.1 (`scram-sha-256`; `pg_hba.conf` is `HBA` and nothing
else). The password is random per cluster and kept in `pg/pgpass` (libpq's password file, 0600, in the 0700 `pg/`);
the DSN names that file (`passfile`), never the password (`password=''`, so a `PGPASSWORD` of the environment is
never used instead of the file). The file and its directory entry are on the drive
(`_write_through`, as the durability below requires) before the cluster depends on the password. A new cluster is
created that way (`initdb --auth=scram-sha-256` with the password, then `HBA`), so it never runs without the password.
A cluster of an older runner (created by `agent_cli.pg` with `--auth=trust`) is changed at its next start: the role
gets the password (a SCRAM verifier computed by the client, so the password itself never reaches the server), then
`HBA` replaces `pg_hba.conf` (a new file renamed over the old one) and the server reloads it (no restart). Whether
there is work is decided by the running server once it answers logins (`agent_cli.pg.wait_ready`), not only by the
file: a start does nothing only when `pg_hba.conf` is `HBA` and the server refuses a login without the password
(`admits_without_password`), and a change holds once it does. Every step
can run again: a start that stopped half way (also after writing the rule but before the reload) finishes at the next
start with the same password file. A new password is made only for a new cluster or one whose running server still
admits the role without a password; a cluster that needs its password and has lost its password file is
`store_unavailable` (it is never given a password its role does not know). The legacy clusters of `agent_cli` keep
their own lifecycle (`agent_cli.pg.ensure_cluster`, unchanged).

Durability (HOT-25): a commit the runner made may already be on its way to the hub (outbox), so the store must not lose
it in a power cut. On macOS `fsync()` hands the data to the drive but does not empty the drive's write cache; only
`fcntl(F_FULLFSYNC)` does (fsync(2) of macOS: "For applications that require tighter guarantees about the integrity
of their data, Mac OS X provides the F_FULLFSYNC fcntl"). PostgreSQL's default `wal_sync_method` there is
`open_datasync`, which therefore loses the last commits when the power fails (PostgreSQL documentation, "WAL
Reliability": "On macOS, write caching can be prevented by setting wal_sync_method to fsync_writethrough"; the value
calls `F_FULLFSYNC` and, as `pg_fsync` follows it, flushes data files at checkpoints the same way). `start_store`
therefore checks the setting at **every** start: a cluster whose value differs from `durable_wal_sync_method()` gets
it through `ALTER SYSTEM` (kept in `postgresql.auto.conf`) and `pg_reload_conf()` (the setting takes a reload, no
restart: a command that opens the store while the daemon runs never stops the daemon's cluster), so new installations
and existing ones (after an update, which restarts the daemon) both run with it; a value that does not hold within
`DURABLE_WAIT_S` is `store_not_durable`. Other systems keep PostgreSQL's default (`fdatasync` on Linux reaches the
medium).

Users of the cluster: the daemon and the commands that open the store beside it (`status`, `doctor`, `image ...`)
each hold a shared lock on `<home>/store.lock` (`store_user`) for as long as they use it. A command that started the
cluster itself stops it afterwards only when it then gets the lock alone (`stop_if_unused`): a daemon that started in
the meantime and uses the cluster keeps it. Before, a `status` that ran while the daemon was starting (the maintenance
run right after an installation asks for it) stopped the daemon's cluster (`pg_ctl -m fast stop`, PostgreSQL logs a
"fast shutdown request") and the daemon ran without its store. The daemon itself holds the lock alone while it
restarts and starts its cluster (`store_owner`: `restart_inherited` and the restarts of `ensure_files` and
`ensure_connections`), so it never stops a cluster a command beside it uses; it waits for such a command to end and then
holds the shared lock for the rest of its life.

`running` of the tools is the probe of `restart_inherited` and of the daemon's watch (`store.tasks`, task
`store-watch`): the device's own cluster (`own_server`) that is gone while the daemon runs is started again; tools of a
test that hand out a shared server watch nothing.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import pq, sql
from psycopg.conninfo import make_conninfo

from agent_cli import pg
from agent_runner import spawner
from agent_runner.errors import RunnerError
from agent_runner.identity import write_new_file

DATABASE = "agent_runner"
ROLE = "agent"
AUTH_METHOD = "scram-sha-256"
PASSFILE = "pgpass"
HBA_FILE = "pg_hba.conf"
HBA = (
    "# The runner store (agent_runner.store.cluster): only the role agent, with its password, over 127.0.0.1.\n"
    f"host all {ROLE} 127.0.0.1/32 {AUTH_METHOD}\n"
)
_PASSWORD_LINE = re.compile(rf"\*:\*:\*:{ROLE}:([0-9a-f]{{64}})\n?".encode())
WAL_SYNC_METHOD = "wal_sync_method"
CONNECTIONS_SETTING = "max_connections"
DURABLE_WAIT_S = 5.0
DURABLE_POLL_S = 0.05
DARWIN_WAL_SYNC_METHOD = "fsync_writethrough"


def durable_wal_sync_method(platform: str = sys.platform) -> str | None:
    """The `wal_sync_method` the store needs on `platform`; None where PostgreSQL's default is durable."""
    return DARWIN_WAL_SYNC_METHOD if platform == "darwin" else None


def reload_config(admin: str) -> None:
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute("SELECT pg_reload_conf()")


def _staged(beside: Path, text: str) -> Path:
    """A new complete file (0600, `identity.write_new_file`) with a random name beside `beside`."""
    path = beside.with_name(f".{beside.name}.{secrets.token_hex(8)}")
    write_new_file(path, text.encode())
    return path


def _private(path: Path) -> int:
    """A read descriptor of the file `path` (never through a symbolic link), which is 0600 from now on: libpq ignores a
    password file others may read."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    os.fchmod(descriptor, 0o600)
    return descriptor


def _read_password(path: Path) -> str:
    """The password of the password file; `PgError` when it is not the file `store_password` writes."""
    with os.fdopen(_private(path), "rb") as handle:  # bytes: any other content, also one that is not text, is malformed
        found = _PASSWORD_LINE.fullmatch(handle.read())
    if found is None:
        raise pg.PgError("the store's password file is malformed")
    return found.group(1).decode()


def store_password(pg_dir: Path, *, create: bool = True) -> str:
    """The cluster's password (module docstring): read from `pg/pgpass`, or - before the first one, and only when
    `create` - a new random one written there completely first (`identity.write_new_file`: a concurrent start that
    wrote it first wins, both read the same one). Without `create` a missing file is `PgError`: the role of a cluster
    whose server already asks for the password holds that password's verifier, which a new one would not match."""
    path = pg_dir / PASSFILE
    try:
        password = _read_password(path)
    except FileNotFoundError:
        if not create:
            raise pg.PgError("the store's password file is missing") from None
        with contextlib.suppress(RunnerError):  # `identity_exists`: written by a concurrent start
            write_new_file(path, f"*:*:*:{ROLE}:{secrets.token_hex(32)}\n".encode())
        password = _read_password(path)
    _write_through(path)
    return password


def _write_through(path: Path) -> None:
    """Put the file `path` and its directory entry on the drive before the cluster depends on it (module docstring):
    `fsync` of its directory, then of the file - through the drive's write cache (`F_FULLFSYNC`) where the system has
    it (macOS)."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        full = getattr(fcntl, "F_FULLFSYNC", None)
        if full is None:
            os.fsync(descriptor)
        else:
            fcntl.fcntl(descriptor, full)
    finally:
        os.close(descriptor)


def _create_cluster(pg_dir: Path, password: str) -> None:
    """A new cluster that needs the password from its first start: `initdb --auth=scram-sha-256` with the password,
    the settings of `agent_cli.pg.start_cluster` (127.0.0.1, own port file, no Unix socket) and `HBA`."""
    pgdata = pg_dir / "data"
    secret = _staged(pg_dir / "initdb-password", password + "\n")
    try:
        completed = subprocess.run(
            [
                pg._bin("initdb"),
                "-D",
                str(pgdata),
                f"--auth={AUTH_METHOD}",
                f"--pwfile={secret}",
                "-U",
                ROLE,
                "--encoding=UTF8",
                "--no-instructions",
            ],
            check=False,
            capture_output=True,
            text=True,
            env=pg._pg_process_env(),
        )
    finally:
        secret.unlink()
    if completed.returncode != 0:
        raise pg.PgError((completed.stderr or completed.stdout or "initdb failed").strip())
    port = pg._free_port()
    conf = pgdata / "postgresql.conf"
    extra = f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\nlogging_collector = off\n"
    conf.write_text(conf.read_text(encoding="utf-8") + extra, encoding="utf-8")
    os.replace(_staged(pgdata / HBA_FILE, HBA), pgdata / HBA_FILE)
    (pg_dir / "port").write_text(str(port), encoding="utf-8")


def admits_without_password(pg_dir: Path, dsn: str) -> bool:
    """Whether the running server lets the role in without any password (the rules it has loaded, not the file): a
    login over `dsn` with no password (`password=''`, so libpq also leaves out `PGPASSWORD`) and a password file that
    does not exist. True when it succeeds, False only when the server asks for a password (libpq's
    `PQconnectionNeedsPassword`, independent of the server's language); `PgError` for every other failure (not
    reachable, starting up, no free connection), so nothing is decided from it."""
    conninfo = make_conninfo(dsn, password="", passfile=str(pg_dir / f"{PASSFILE}.none"), connect_timeout=5)
    conn = pq.PGconn.connect(conninfo.encode())
    try:
        if conn.status == pq.ConnStatus.OK:
            return True
        if conn.needs_password:
            return False
        raise pg.PgError(conn.error_message.decode("utf-8", "replace").strip())
    finally:
        conn.finish()


def require_password(
    pg_dir: Path,
    dsn: str,
    password: str,
    reload: Callable[[str], None] = reload_config,
    wait_s: float = DURABLE_WAIT_S,
) -> bool:
    """Make the running cluster accept only the role with its password (module docstring); whether it changed. Nothing
    to do only when `pg_hba.conf` is `HBA` and the server already refuses a login without the password - a rule
    written but not loaded (a start that ended before the reload) is loaded now. The change holds once the server
    refuses such a login; `PgError` when it still admits one after `wait_s`."""
    hba = pg_dir / "data" / HBA_FILE
    # bytes: a file that is not text is not `HBA` either
    if hba.read_bytes() == HBA.encode() and not admits_without_password(pg_dir, dsn):
        return False
    with psycopg.connect(dsn, autocommit=True) as conn:
        verifier = conn.pgconn.encrypt_password(password.encode(), ROLE.encode(), AUTH_METHOD.encode())
        conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(verifier.decode())))
    os.replace(_staged(hba, HBA), hba)
    reload(dsn)
    deadline = time.monotonic() + wait_s
    while admits_without_password(pg_dir, dsn):
        if time.monotonic() >= deadline:
            raise pg.PgError("the store did not load its authentication rule")
        time.sleep(DURABLE_POLL_S)
    return True


def ensure_device_cluster(pg_dir: Path) -> str:
    """Start (and on first use create) the device's own cluster with its password (module docstring); return the DSN
    of its database `postgres`, which names the password file (and `password=''`: libpq then reads the file and
    leaves out a `PGPASSWORD` of the environment)."""
    pg_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(pg_dir, 0o700)
    if not pg.cluster_exists(pg_dir):
        _create_cluster(pg_dir, store_password(pg_dir))
    # the first login below already reads the password file: one others may read is 0600 again before it
    with contextlib.suppress(FileNotFoundError):
        os.close(_private(pg_dir / PASSFILE))
    dsn = make_conninfo(pg.start_cluster(pg_dir), password="", passfile=str(pg_dir / PASSFILE))
    # a server that another process is still starting answers no login yet: wait for it before asking it anything
    pg.wait_ready(dsn)
    # a new password only for a cluster whose server still admits the role without one (`store_password`)
    password = store_password(pg_dir, create=admits_without_password(pg_dir, dsn))
    require_password(pg_dir, dsn, password)
    return dsn


def store_auth(pg_dir: Path, dsn: str) -> str:
    """What the running server answers a login of the role over `dsn` without the password (`admits_without_password`):
    `AUTH_METHOD` when it asks for the password, `none` when it lets the role in, `unknown` when it gives neither
    answer. `doctor` (check `postgresql`) asks it over the DSN of the store it opened."""
    try:
        return "none" if admits_without_password(pg_dir, dsn) else AUTH_METHOD
    except pg.PgError:
        return "unknown"


@dataclass(frozen=True)
class ClusterTools:
    """The cluster operations, injectable for tests (defaults: `agent_cli.pg`; the device's own cluster:
    `device_tools()`)."""

    ensure: Callable[[Path], str] = pg.ensure_cluster
    stop: Callable[[Path], None] = pg.stop_cluster
    create_database: Callable[[str, str], str] = pg.create_database
    exists: Callable[[Path], bool] = pg.cluster_exists
    wal_sync_method: str | None = None
    """The required `wal_sync_method` (module docstring); None leaves the server's value (tools of a test that hand
    out a shared server). The daemon's tools are `device_tools()`."""
    reload: Callable[[str], None] = reload_config
    durable_wait_s: float = DURABLE_WAIT_S
    own_server: bool = False
    """True: the cluster is the device's own and may be restarted for its `max_connections` (`ensure_connections`);
    tools of a test that hand out a shared server leave it alone."""
    running: Callable[[Path], bool] = pg.cluster_running
    """Whether the cluster runs (`restart_inherited` and, for the device's own cluster, the daemon's watch; module
    docstring)."""


PG_CTL_STOPPED = 3
"""The exit code of `pg_ctl status` for a cluster without a running server."""
STATUS_TIMEOUT = 10.0
"""The longest `pg_ctl status` may take (`cluster_running`); it answers within milliseconds."""


class StatusTimeout(pg.PgError):
    """`pg_ctl status` did not answer within `STATUS_TIMEOUT` (it was killed): no answer whether the cluster runs."""


def cluster_running(data_dir: Path) -> bool:
    """`pg.cluster_running` with its `pg_ctl status` started through `agent_runner.spawner` (`posix_spawn`, never a
    `fork` of the daemon): the daemon's watch asks every few seconds (`store.tasks`). Same answers: False without a
    cluster, True for a running server, False for a stopped one, `pg.PgError` otherwise. The legacy module itself stays
    unchanged (00-overview.md section 5).

    The call ends after `STATUS_TIMEOUT` with `StatusTimeout`, a `pg.PgError` that says nothing about the cluster: on
    2026-12-22 `pg_ctl` of a production runner device hung for minutes in a user lookup of a stalled directory service,
    and without a time limit the watch hung with it. The watch reads it as no answer and restarts nothing
    (`store.tasks`); at the daemon's start it is `store_unavailable` like every other failure of the probe."""
    if not pg.cluster_exists(data_dir):
        return False
    try:
        status = spawner.run(
            [pg._bin("pg_ctl"), "-D", str(data_dir / "data"), "status"],
            check=False,
            capture_output=True,
            text=True,
            env=pg._pg_process_env(),
            timeout=STATUS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise StatusTimeout("pg_ctl status timed out") from None
    if status.returncode == 0:
        return True
    if status.returncode == PG_CTL_STOPPED:
        return False
    raise pg.PgError(
        (status.stderr or status.stdout or f"pg_ctl status failed with exit code {status.returncode}").strip()
    )


def device_tools() -> ClusterTools:
    """The tools of the device's own cluster: started with its password (`ensure_device_cluster`), the legacy helpers
    for the rest, the durable `wal_sync_method`, watched through `cluster_running`."""
    return ClusterTools(
        ensure=ensure_device_cluster,
        wal_sync_method=durable_wal_sync_method(),
        own_server=True,
        running=cluster_running,
    )


LOCK_NAME = "store.lock"


def lock_path(pg_dir: Path) -> Path:
    """The lock file of the cluster's users, beside the cluster's directory."""
    return pg_dir.parent / LOCK_NAME


def _open_lock(pg_dir: Path) -> int:
    path = lock_path(pg_dir)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        raise RunnerError("store_unavailable") from None


@contextlib.contextmanager
def store_user(pg_dir: Path) -> Iterator[None]:
    """Hold the shared lock of the cluster's users while the block runs (module docstring). Waits while a command
    stops the cluster (it holds the lock alone), so the cluster is started again afterwards and not stopped under the
    block."""
    descriptor = _open_lock(pg_dir)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH)
        yield
    finally:
        os.close(descriptor)


def store_used(pg_dir: Path) -> bool:
    """Whether another process uses the cluster now or a daemon starts it (the lock alone, tried without waiting)."""
    descriptor = _open_lock(pg_dir)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


@contextlib.contextmanager
def store_owner(pg_dir: Path, waiting: Callable[[], object] | None = None) -> Iterator[Callable[[], None]]:
    """The daemon's hold (module docstring): the lock alone while the block restarts and starts the cluster - after the
    commands that use it ended (`waiting` is called once when one does) -, then, through the yielded `share`, the shared
    lock of a user until the block ends. flock converts by releasing first; a command stops a cluster only right after
    its own use, which the daemon waited for, so that instant meets none."""
    descriptor = _open_lock(pg_dir)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if waiting is not None:
                waiting()
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield lambda: fcntl.flock(descriptor, fcntl.LOCK_SH)
    finally:
        os.close(descriptor)


def stop_if_unused(pg_dir: Path, tools: ClusterTools | None = None) -> bool:
    """Stop the cluster when nobody else uses it (the lock alone, without waiting); False when another user holds it
    (the daemon), then it keeps running."""
    descriptor = _open_lock(pg_dir)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        stop_store(pg_dir, tools)
        return True
    finally:
        os.close(descriptor)


def _setting(admin: str, name: str) -> str:
    """The value a new backend sees (each call connects anew: a reloaded file reaches new backends first)."""
    with psycopg.connect(admin, autocommit=True) as conn:
        row = conn.execute("SELECT current_setting(%s)", (name,)).fetchone()
    assert row is not None
    return str(row[0])


def ensure_durable(admin: str, tools: ClusterTools) -> str:
    """Make the running cluster use `tools.wal_sync_method`; `ok` (nothing to do), `set` (changed and reloaded) or
    `default` (no requirement on this system). `store_not_durable` when the value does not hold in time."""
    wanted = tools.wal_sync_method
    if wanted is None:
        return "default"
    if _setting(admin, WAL_SYNC_METHOD) == wanted:
        return "ok"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("ALTER SYSTEM SET wal_sync_method = {}").format(sql.Literal(wanted)))
    tools.reload(admin)
    deadline = time.monotonic() + tools.durable_wait_s
    while _setting(admin, WAL_SYNC_METHOD) != wanted:
        if time.monotonic() >= deadline:
            raise RunnerError("store_not_durable")
        time.sleep(DURABLE_POLL_S)
    return "set"


def ensure_connections(admin: str, pg_dir: Path, wanted: int, tools: ClusterTools) -> str:
    """Give the device's own cluster at least `wanted` connections (`max_connections`, HOT-42): PostgreSQL's 100 of
    `initdb` capped the daemon's pool below what the host carries. The setting takes a restart of the cluster, done here
    once, before the daemon opens its pools; `ok` (enough), `set` (raised and restarted), `default` (tools of a shared
    server: left alone). The admin DSN of the restarted cluster is the same (its port file stays)."""
    if not tools.own_server:
        return "default"
    if int(_setting(admin, CONNECTIONS_SETTING)) >= wanted:
        return "ok"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("ALTER SYSTEM SET max_connections = {}").format(sql.Literal(str(wanted))))
    tools.stop(pg_dir)
    tools.ensure(pg_dir)
    return "set"


FILES_SETTING = "max_files_per_process"
FILES_PER_BACKEND = 256
"""HOT-61: the files one backend of the device's cluster may keep open. The cluster inherits the daemon's raised limit
(`agent_runner.files`, tens of thousands) where launchd's 256 bounded it before; PostgreSQL's default of 1000 per
backend would let 500+ backends approach the system's file table (`kern.maxfiles`) and take Lima's files with it."""


def restart_inherited(pg_dir: Path, tools: ClusterTools) -> bool:
    """At daemon start (HOT-61): stop the device's own cluster when it already runs, so `start_store` starts it again
    as a child of this daemon - with its launchd limits (`ProcessType`) and its open-file limit. PostgreSQL detaches
    from the process that started it and outlives it: a cluster started by an older daemon (before an update, a
    `service install`, a crash) would keep that one's limits. Whether it restarted; tools of a shared server: never."""
    try:
        if not tools.own_server or not tools.running(pg_dir):
            return False
        tools.stop(pg_dir)
    except (pg.PgError, OSError):
        raise RunnerError("store_unavailable") from None
    return True


def ensure_files(admin: str, pg_dir: Path, tools: ClusterTools) -> str:
    """Give the device's own cluster `max_files_per_process` = `FILES_PER_BACKEND` (a restart, once); `ok`, `set` or
    `default` (tools of a shared server)."""
    if not tools.own_server:
        return "default"
    if _setting(admin, FILES_SETTING) == str(FILES_PER_BACKEND):
        return "ok"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("ALTER SYSTEM SET max_files_per_process = {}").format(sql.Literal(FILES_PER_BACKEND)))
    tools.stop(pg_dir)
    tools.ensure(pg_dir)
    return "set"


def start_store(pg_dir: Path, tools: ClusterTools | None = None, *, connections: int | None = None) -> str:
    """Start (and on first use create) the cluster with a durable `wal_sync_method` (module docstring) and, for the
    daemon, at least `connections` connections (`ensure_connections`); return the DSN of database `agent_runner`.

    Failures of the legacy helpers (`PgError`, whose text may contain server output) become
    `RunnerError("store_unavailable")`, so do database errors (their text may name server details).
    """
    used = tools or device_tools()
    try:
        admin = used.ensure(pg_dir)
        ensure_durable(admin, used)
        if connections is not None:
            ensure_files(admin, pg_dir, used)
            ensure_connections(admin, pg_dir, connections, used)
        return used.create_database(admin, DATABASE)
    except (pg.PgError, OSError, psycopg.Error):
        raise RunnerError("store_unavailable") from None


def store_exists(pg_dir: Path, tools: ClusterTools | None = None) -> bool:
    """True when a cluster exists under `pg_dir`; probe failures are `store_unavailable`."""
    used = tools or device_tools()
    try:
        return used.exists(pg_dir)
    except (pg.PgError, OSError):
        raise RunnerError("store_unavailable") from None


def stop_store(pg_dir: Path, tools: ClusterTools | None = None) -> None:
    """Stop the cluster when it runs; a missing cluster is not an error."""
    used = tools or device_tools()
    try:
        if used.exists(pg_dir):
            used.stop(pg_dir)
    except (pg.PgError, OSError):
        raise RunnerError("store_unavailable") from None
