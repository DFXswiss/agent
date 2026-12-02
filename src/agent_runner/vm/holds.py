"""Holds of the vCPUs and memory of a VM the daemon does not start itself (ADR-364 addendum 1: no CPU overcommit).

The golden build (`agent-runner image build`) and the work image build (`agent-runner workvm image build`) run in their
own process - an operator's command or the scheduled maintenance run - and start a real VM with its own vCPUs. They
pass the device's one admission all the same (`runner.vcpu_hold`, migration `0057_vcpu_hold`):

1. the build inserts a `waiting` hold of its own - named by its kind and its process ID (`<kind>-<pid>`), so two builds
   never share one - with its vCPUs and its memory (`held`);
2. the daemon's hold pass (`VmManager.hold_pass`, task `vm-idle`, every 5 s) grants the waiting holds under the
   admission's lock, oldest first, once their vCPUs and memory fit now; until then each waits with a ticket of kind
   `BUILD`, so freed room goes to it before newer requests (fewest active first) and a busy device cannot starve it;
3. a granted hold counts like a running VM in every capacity of the device (`granted_usage`: the VM area's `USAGE`, the
   work VMs' `free_cpus`/`free_memory_mib`, `agent-runner status`) until the build deletes it when it ends; the daemon
   removes a hold whose process has ended (`drop_dead`: a build that crashed).

Without a running daemon (its store connections carry `application_name` `agent-runner`, `store.pool`) the build grants
its own hold when its vCPUs fit beside every VM that is not stopped and every granted hold (`fits_alone`): the look and
the grant are one transaction under the advisory lock `SELF_GRANT_LOCK`, so two builds never both take the last vCPUs,
and a daemon that starts passes that lock once before its first admission decision (`Admission.after_builds`), so it
sees every hold a build granted itself. A hold that is not granted within `TIMEOUT_S` ends the build with
`capacity_exhausted` `cpu`.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg

from agent_runner.errors import RunnerError
from agent_runner.vm.capacity import Usage, cpu_book

BUILD = "build"
"""The admission kind of a waiting hold (`Admission` ticket; not one of the kinds with active counters)."""
DAEMON = "agent-runner"
"""The `application_name` of the daemon's store connections (`store.pool.open_store`)."""
POLL_S = 2.0
TIMEOUT_S = 3600.0
"""How long a build waits for its hold before it gives up (the daemon's hold pass runs every 5 s)."""
GOLDEN_HOLDER = "golden-build"
WORKVM_IMAGE_HOLDER = "workvm-image-build"
"""The kinds of build; a hold is named `<kind>-<pid>` (`holder_of`)."""
SELF_GRANT_LOCK = 0x76637075686F6C64
"""The advisory lock under which a build without a daemon looks and grants itself (`held`), and which a starting
daemon passes once before its first admission decision (`barrier`)."""


def holder_of(kind: str, pid: int) -> str:
    """The name of the hold of the build `kind` in process `pid`: one per build, never shared."""
    return f"{kind}-{pid}"


async def barrier(db: Any) -> None:
    """Wait until no build is granting its own hold now (`SELF_GRANT_LOCK`): a build that looks after this sees the
    daemon's connections and waits for its grant instead."""
    async with db.connection() as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (SELF_GRANT_LOCK,))
        await conn.execute("SELECT pg_advisory_unlock(%s)", (SELF_GRANT_LOCK,))


@dataclass(frozen=True)
class Hold:
    holder: str
    pid: int
    cpus: int
    memory_mib: int
    state: str
    since: datetime


async def _rows(db: Any, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    async with db.connection() as conn:
        cursor = await conn.execute(query, params)
        names = [column.name for column in cursor.description or ()]
        return [dict(zip(names, row, strict=True)) for row in await cursor.fetchall()]


async def granted_usage(db: Any) -> Usage:
    """The VMs, memory and vCPUs of the granted holds, as another area's `Usage` (each a running VM)."""
    rows = await _rows(
        db,
        "SELECT count(*) AS vms, coalesce(sum(memory_mib), 0) AS mib, coalesce(sum(cpus), 0) AS cpus"
        " FROM runner.vcpu_hold WHERE state = 'granted'",
    )
    row = rows[0]
    return Usage(vms=int(row["vms"]), memory_mib=int(row["mib"]), cpus=int(row["cpus"]))


async def waiting(db: Any) -> list[Hold]:
    """The holds that wait for their grant, oldest first."""
    rows = await _rows(
        db,
        "SELECT holder, pid, cpus, memory_mib, state, since FROM runner.vcpu_hold WHERE state = 'waiting'"
        " ORDER BY since, holder",
    )
    return [Hold(**row) for row in rows]


async def grant(db: Any, holder: str) -> bool:
    """Grant a waiting hold; False when it is no longer waiting (the build ended meanwhile)."""
    rows = await _rows(
        db,
        "UPDATE runner.vcpu_hold SET state = 'granted' WHERE holder = %s AND state = 'waiting' RETURNING holder",
        (holder,),
    )
    return bool(rows)


def process_alive(pid: int) -> bool:
    """Whether the process `pid` still runs (a signal 0 reaches it; another user's process counts as running)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def drop_dead(db: Any, alive: Callable[[int], bool] = process_alive) -> list[str]:
    """Remove the holds whose build process has ended (it crashed before it deleted its hold); returns their holders."""
    rows = await _rows(db, "SELECT holder, pid FROM runner.vcpu_hold ORDER BY holder")
    dead = [str(row["holder"]) for row in rows if not alive(int(row["pid"]))]
    for holder in dead:
        await _rows(db, "DELETE FROM runner.vcpu_hold WHERE holder = %s RETURNING holder", (holder,))
    return dead


# -- the build's side (synchronous: the commands run outside the daemon's event loop) ---------------------------------


def host_cores() -> int | None:
    """The cores of this machine (the vCPU budget of `fits_alone`)."""
    return os.cpu_count()


def daemon_running(conn: psycopg.Connection[Any]) -> bool:
    """Whether the daemon holds connections to this store now (its pools carry `application_name` `agent-runner`)."""
    row = conn.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s AND datname = current_database()",
        (DAEMON,),
    ).fetchone()
    return row is not None and int(row[0]) > 0


def fits_alone(conn: psycopg.Connection[Any], cores: int | None, cpus: int, pool_cpus: int) -> bool:
    """Whether `cpus` fit beside every workgroup and pool VM, work VM, work VM pool entry (of `pool_cpus` each) and
    granted hold that is not stopped (no daemon runs, so nothing is in flight); always when the cores are unknown."""
    vms = conn.execute("SELECT state, cpus FROM runner.vm WHERE state <> 'deleted'").fetchall()
    row = conn.execute(
        "SELECT (SELECT coalesce(sum(cpus), 0) FROM runner.workvm WHERE state IN ('starting', 'running', 'stopping',"
        " 'deleting')) + (SELECT count(*) FROM runner.workvm_pool) * %s"
        " + (SELECT coalesce(sum(cpus), 0) FROM runner.vcpu_hold WHERE state = 'granted')",
        (pool_cpus,),
    ).fetchone()
    others = 0 if row is None else int(row[0])
    book = cpu_book(cores, [(str(state), int(count)) for state, count in vms], other=Usage(cpus=others))
    return book is None or book.free >= cpus


def _granted_alone(
    conn: psycopg.Connection[Any], holder: str, alone: Callable[[psycopg.Connection[Any]], bool]
) -> bool:
    """Grant the hold itself when no daemon runs and `alone` says it fits - the look and the grant in one transaction
    under `SELF_GRANT_LOCK` (module docstring)."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (SELF_GRANT_LOCK,))
        if daemon_running(conn) or not alone(conn):
            return False
        conn.execute("UPDATE runner.vcpu_hold SET state = 'granted' WHERE holder = %s", (holder,))
    return True


@contextlib.contextmanager
def held(
    dsn: str,
    kind: str,
    *,
    cpus: int,
    memory_mib: int,
    alone: Callable[[psycopg.Connection[Any]], bool],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    pid: int | None = None,
    timeout: float = TIMEOUT_S,
) -> Iterator[None]:
    """Hold `cpus` and `memory_mib` for the build VM of `kind` in this process while inside (module docstring): wait
    for the daemon's grant, or grant it when no daemon runs and `alone` says it fits; `capacity_exhausted` `cpu` after
    `timeout` seconds. The hold is deleted on every way out. A hold of the same name left by an ended process of the
    same ID (it crashed) is taken over."""
    holder = holder_of(kind, os.getpid() if pid is None else pid)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.vcpu_hold (holder, pid, cpus, memory_mib, state, since)"
            " VALUES (%s, %s, %s, %s, 'waiting', %s) ON CONFLICT (holder) DO UPDATE SET pid = EXCLUDED.pid,"
            " cpus = EXCLUDED.cpus, memory_mib = EXCLUDED.memory_mib, state = 'waiting', since = EXCLUDED.since",
            (holder, os.getpid() if pid is None else pid, cpus, memory_mib, datetime.now(UTC)),
        )
        try:
            deadline = clock() + timeout
            while True:
                row = conn.execute("SELECT state FROM runner.vcpu_hold WHERE holder = %s", (holder,)).fetchone()
                if row is not None and row[0] == "granted":
                    break
                if _granted_alone(conn, holder, alone):
                    break
                if clock() >= deadline:
                    raise RunnerError("capacity_exhausted", "cpu")
                sleep(POLL_S)
            yield
        finally:
            conn.execute("DELETE FROM runner.vcpu_hold WHERE holder = %s", (holder,))
