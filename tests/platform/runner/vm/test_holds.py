"""The holds of build VMs (`agent_runner.vm.holds`, ADR-364 addendum 1): a build the daemon does not start itself
reserves its vCPUs and memory through the device's one admission - granted by the daemon, or by the build itself when
no daemon runs and its vCPUs fit - and every granted hold counts like a running VM. Real PostgreSQL."""

from __future__ import annotations

import asyncio
import os
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.errors import RunnerError
from agent_runner.store.pool import open_pool
from agent_runner.vm import capacity, holds
from agent_runner.vm.capacity import Usage

AT = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
HOST_CORES = holds.host_cores
"""The real reading, taken before the runner's `conftest` replaces it for every test."""


def add(dsn: str, holder: str, *, pid: int, cpus: int = 4, memory_mib: int = 8192, state: str = "waiting") -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.vcpu_hold (holder, pid, cpus, memory_mib, state, since)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (holder, pid, cpus, memory_mib, state, AT),
        )


def rows(dsn: str) -> list[tuple[str, str]]:
    with psycopg.connect(dsn) as conn:
        return [(str(a), str(b)) for a, b in conn.execute("SELECT holder, state FROM runner.vcpu_hold ORDER BY holder")]


def ended_pid() -> int:
    """The ID of a process that has ended."""
    done = subprocess.run(["/bin/sh", "-c", "echo $$"], capture_output=True, text=True, check=True)
    return int(done.stdout)


def test_the_daemon_side_counts_grants_and_drops_holds(store_dsn: str) -> None:
    add(store_dsn, "golden-build", pid=os.getpid(), cpus=4, memory_mib=8192)
    add(store_dsn, "workvm-image-build", pid=os.getpid(), cpus=4, memory_mib=8192, state="granted")
    add(store_dsn, "crashed-build", pid=ended_pid(), cpus=8, memory_mib=16384, state="granted")

    async def body() -> list[Any]:
        db = await open_pool(store_dsn)
        try:
            before = await holds.granted_usage(db)
            waiting = [hold.holder for hold in await holds.waiting(db)]
            dropped = await holds.drop_dead(db)
            first, again = await holds.grant(db, "golden-build"), await holds.grant(db, "golden-build")
            after = await holds.granted_usage(db)
            area = await capacity.USAGE(SimpleNamespace(pool=db))  # the VM area's own `USAGE`
            return [before, waiting, dropped, first, again, after, area]
        finally:
            await db.close()

    before, waiting, dropped, first, again, after, area = asyncio.run(body())
    assert before == Usage(vms=2, memory_mib=8192 + 16384, cpus=4 + 8)
    assert waiting == ["golden-build"]
    assert dropped == ["crashed-build"]  # its process ended: its vCPUs are free again
    assert (first, again) == (True, False)  # granted once; a hold that no longer waits is not granted again
    assert after == area == Usage(vms=2, memory_mib=2 * 8192, cpus=8)
    assert rows(store_dsn) == [("golden-build", "granted"), ("workvm-image-build", "granted")]


def test_a_process_is_alive_while_a_signal_reaches_it(monkeypatch: pytest.MonkeyPatch) -> None:
    assert holds.process_alive(os.getpid()) is True
    assert holds.process_alive(ended_pid()) is False

    def denied(pid: int, signal: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("os.kill", denied)
    assert holds.process_alive(1) is True  # another user's process runs


def test_a_build_alone_fits_beside_every_vm_that_is_not_stopped(store_dsn: str) -> None:
    """Without a daemon: 34 vCPUs of 36 cores; a running and a pool workgroup VM of 4 (a stopped and a deleted one
    reserve nothing), a work VM of 4, a work VM pool entry of 4 and a granted hold of 4 reserve 20 (a waiting hold
    nothing) - a build of 14 fits, one of 15 does not; unknown cores are not judged."""
    with psycopg.connect(store_dsn, autocommit=True) as conn:
        for number, state in enumerate(("running", "pool", "stopped", "deleted")):
            conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib,"
                " created_at) VALUES (%s, %s, 'g1', %s, %s, 4, 8192, %s)",
                (f"vm-0000000{number}", f"wp-arp-0000000{number}", state, "0" * 64, AT),
            )
        conn.execute(
            "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, requested_by, org_id, wg_id, size, cpus,"
            " memory_mib, disk_gib, image, state, created_at, last_used_at) VALUES ('wvm-0000000a', 'wp-wvm-a', 0,"
            " 'task', %s, %s, %s, %s, 'standard', 4, 8192, 50, 'img', 'running', %s, %s)",
            (*["01930000-0000-7000-8000-000000000001"] * 4, AT, AT),
        )
        conn.execute(
            "INSERT INTO runner.workvm_pool (lima_name, slot, image, memory_mib, state, created_at)"
            " VALUES ('wp-wvm-pool', 1, 'img', 8192, 'ready', %s)",
            (AT,),
        )
        add(store_dsn, "workvm-image-build", pid=os.getpid(), state="granted")
        add(store_dsn, "golden-build", pid=os.getpid(), cpus=50, state="waiting")  # a waiting hold reserves nothing
        assert [holds.fits_alone(conn, 36, cpus, 4) for cpus in (14, 15)] == [True, False]
        assert holds.fits_alone(conn, None, 1000, 4) is True
        assert holds.daemon_running(conn) is False
    assert HOST_CORES() == os.cpu_count()  # the real reading (the runner's tests see 36 cores, `conftest`)
    assert holds.host_cores() == 36


def test_a_build_waits_for_the_daemons_grant_and_deletes_its_hold(store_dsn: str) -> None:
    """With a daemon (a connection of `application_name` `agent-runner` to this store) the build never grants itself:
    it polls until the daemon granted its hold, builds, and deletes the hold on every way out. Two builds of one kind
    hold one each (`<kind>-<pid>`): neither takes over nor deletes the other's."""
    mine = holds.holder_of(holds.GOLDEN_HOLDER, os.getpid())
    other_pid = 4243 if os.getpid() == 4242 else 4242  # never this process's own ID
    add(store_dsn, holds.holder_of(holds.GOLDEN_HOLDER, other_pid), pid=other_pid, state="granted")  # a build that runs
    other = (holds.holder_of(holds.GOLDEN_HOLDER, other_pid), "granted")
    states: list[list[tuple[str, str]]] = []
    with psycopg.connect(store_dsn, autocommit=True, application_name=holds.DAEMON) as daemon:

        def sleep(seconds: float) -> None:
            assert seconds == holds.POLL_S
            states.append(rows(store_dsn))
            daemon.execute("UPDATE runner.vcpu_hold SET state = 'granted' WHERE holder = %s", (mine,))

        with holds.held(store_dsn, holds.GOLDEN_HOLDER, cpus=4, memory_mib=8192, alone=lambda conn: True, sleep=sleep):
            states.append(rows(store_dsn))
    # the rows in holder order: the order of the two process IDs as text, whichever this process has
    assert states == [sorted([(mine, "waiting"), other]), sorted([(mine, "granted"), other])]
    assert rows(store_dsn) == [other]


def test_without_a_daemon_the_build_grants_its_own_hold_once_it_fits(store_dsn: str) -> None:
    looks: list[bool] = [False, True]
    slept: list[float] = []
    mine = holds.holder_of(holds.WORKVM_IMAGE_HOLDER, os.getpid())

    def alone(conn: Any) -> bool:
        return looks.pop(0)

    with holds.held(store_dsn, holds.WORKVM_IMAGE_HOLDER, cpus=4, memory_mib=8192, alone=alone, sleep=slept.append):
        assert rows(store_dsn) == [(mine, "granted")]
    assert (slept, rows(store_dsn)) == ([holds.POLL_S], [])


def test_a_build_grants_itself_only_under_the_lock_a_starting_daemon_passes(store_dsn: str) -> None:
    """Two builds without a daemon never both take the last vCPUs: the look and the grant are one transaction under
    `SELF_GRANT_LOCK`. A daemon that starts passes that lock before its first decision (`barrier`), so it waits for a
    build that is granting itself and then counts that grant."""
    order: list[str] = []
    with psycopg.connect(store_dsn) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (holds.SELF_GRANT_LOCK,))  # another build is granting itself

        async def daemon() -> None:
            db = await open_pool(store_dsn)
            try:
                await holds.barrier(db)
                order.append("daemon passed")
            finally:
                await db.close()

        async def both() -> None:
            waiting = asyncio.ensure_future(daemon())
            await asyncio.sleep(0.5)
            order.append("build granted")
            other.execute("SELECT pg_advisory_unlock(%s)", (holds.SELF_GRANT_LOCK,))
            other.commit()
            await waiting

        asyncio.run(both())
    assert order == ["build granted", "daemon passed"]


def test_a_hold_that_is_not_granted_in_time_ends_the_build_and_goes(store_dsn: str) -> None:
    """The device stays full: after `timeout` the build ends with `capacity_exhausted` `cpu`; a stale hold of an ended
    process with the same ID (a crash) is taken over, never doubled."""
    add(store_dsn, holds.holder_of(holds.GOLDEN_HOLDER, 4242), pid=4242, cpus=2, state="granted")
    ticks = iter([0.0, 0.0, 30.0, 61.0])
    with (
        pytest.raises(RunnerError) as caught,
        holds.held(
            store_dsn,
            holds.GOLDEN_HOLDER,
            cpus=4,
            memory_mib=8192,
            alone=lambda conn: False,
            sleep=lambda seconds: None,
            clock=lambda: next(ticks),
            pid=4242,
            timeout=60.0,
        ),
    ):
        pytest.fail("the build must not start")  # the hold is never granted
    assert (caught.value.code, caught.value.name) == ("capacity_exhausted", "cpu")
    assert rows(store_dsn) == []
