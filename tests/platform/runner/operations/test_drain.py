"""U-RUN-operations: the drain around a planned restart (`operations/drain.py`, `agent-runner operations drain|resume`,
runbooks/platform-release.md, ADR-618).

While the marker holds, the pipeline starts no executor but that of a new test run: every other accepted operation stays
`accepted` until the release ends the drain; a marker older than `MAX_DRAIN_S` or without a time holds nothing. The
check and the step to `executing` share one transaction and an advisory lock with the drain, so a drain that counts no
executing operation has seen every executor that started before it. The command sets the marker and waits until no
operation is `executing`, or says which still are. The store is a real PostgreSQL database; the pipeline runs over the
RUN-07 kit, the command end to end through `run_cli`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.cli import run_cli
from agent_runner.operations import cli as operations_cli
from agent_runner.operations import drain, records
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.store.cluster import ClusterTools

from ..reconcile.rig import Rig
from .kit import run, setup

MARKER = "SELECT value FROM runner.sync_state WHERE key = 'operations_drain'"
SET_MARKER = "INSERT INTO runner.sync_state (key, value) VALUES ('operations_drain', %s)"


def drained(lines: list[str]) -> list[str]:
    return [line for line in lines if "drain_held" in line]


def test_a_drain_holds_an_accepted_operation_until_it_ends(rig: Rig) -> None:
    async def body(env: Any) -> None:
        calls: list[OperationContext] = []

        async def title(ctx: OperationContext) -> dict[str, Any]:
            calls.append(ctx)
            return {}

        kit_ = await setup(env, executors={"task.set_title": title})
        sid = await kit_.session()
        now = kit_.pipeline.now()  # the daemon's wall clock (the rig's)
        async with env.pool.connection() as conn:
            await conn.execute(SET_MARKER, ((now - timedelta(seconds=60)).strftime(drain.TIME_FORMAT),))
        op_id = await kit_.request(sid, "task.set_title", {"title": "Fix the login"})
        await kit_.pipeline.process(op_id)
        await kit_.pipeline.process(op_id)  # the next scan: still held, logged once
        op = await kit_.op(op_id)
        assert (op.state, op.answer, calls) == ("accepted", None, [])
        [line] = drained(kit_.lines)
        assert line.endswith(f"drain_held operation_id={op_id} type=task.set_title")
        assert [kind for kind, _ in await kit_.outbox()] == []  # no `executing` transition went out
        # the release ends the drain once the new daemon is healthy: the operation is executed once
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.sync_state WHERE key = 'operations_drain'")
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, len(calls)) == ("succeeded", 1)

    run(rig, body)


def test_a_drain_holds_no_new_test_run(rig: Rig) -> None:
    """Red before: a `test.run` ordered during a release stayed `accepted` until the drain ended (up to 20 minutes),
    although a test run survives the restart (ADR-3021)."""

    async def body(env: Any) -> None:
        calls: list[OperationContext] = []

        async def test_run(ctx: OperationContext) -> dict[str, Any]:
            calls.append(ctx)
            raise OperationFailed("workvm_unavailable")

        kit_ = await setup(env, executors={"test.run": test_run})
        sid = await kit_.session()
        async with env.pool.connection() as conn:
            await conn.execute(SET_MARKER, (kit_.pipeline.now().strftime(drain.TIME_FORMAT),))
        op_id = await kit_.request(sid, "test.run", {"kind": "unit", "command": "true"})
        await kit_.pipeline.process(op_id)
        assert len(calls) == 1  # its executor ran while the marker holds
        assert (await kit_.op(op_id)).state == "failed"
        assert drained(kit_.lines) == []

    run(rig, body)


def test_every_type_a_drain_does_not_hold_outlives_the_restart() -> None:
    assert drain.UNHELD <= drain.RESUMABLE


def test_a_drain_still_holds_a_start_and_an_instruction_of_a_subagent() -> None:
    assert drain.RESUMABLE - drain.UNHELD == {"subagent.request", "subagent.instruct"}


@pytest.mark.parametrize("value", ["expired", "not a time"])
def test_an_expired_or_unreadable_marker_holds_nothing(rig: Rig, value: str) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors={"task.set_title": lambda _ctx: asyncio.sleep(0, {})})
        sid = await kit_.session()
        if value == "expired":
            old = kit_.pipeline.now() - timedelta(seconds=drain.MAX_DRAIN_S)
            text = old.strftime(drain.TIME_FORMAT)
        else:
            text = value
        async with env.pool.connection() as conn:
            await conn.execute(SET_MARKER, (text,))
        op = await kit_.run(sid, "task.set_title", {"title": "Fix the login"})
        assert op.state == "succeeded"
        assert drained(kit_.lines) == []

    run(rig, body)


def test_the_step_to_executing_waits_for_a_drain_that_is_setting_its_marker(rig: Rig, store_dsn: str) -> None:
    """The race of review 1 (#618): the drain takes the exclusive lock and sets the marker while the pipeline is about
    to start an executor. The pipeline waits for the lock, then sees the marker and holds the operation."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors={"task.set_title": lambda _ctx: asyncio.sleep(0, {})})
        sid = await kit_.session()
        op_id = await kit_.request(sid, "task.set_title", {"title": "Fix the login"})
        await kit_.pipeline.process(op_id)  # registered, no drain yet: executed
        assert (await kit_.op(op_id)).state == "succeeded"
        second = await kit_.request(sid, "task.set_title", {"title": "Fix the logout"})
        with psycopg.connect(store_dsn) as conn:
            conn.execute(drain.LOCK)
            conn.execute(SET_MARKER, (kit_.pipeline.now().strftime(drain.TIME_FORMAT),))
            task = asyncio.ensure_future(kit_.pipeline.process(second))
            await asyncio.sleep(0.5)
            assert not task.done()  # blocked on the drain's lock
            conn.commit()
        await task
        assert (await kit_.op(second)).state == "accepted"

    run(rig, body)


# -- the command ------------------------------------------------------------------------------------------------


class FakeTime:
    """`time` of the command: `sleep` advances the clock and runs the hook (an operation that ends meanwhile)."""

    def __init__(self, hook: Callable[[], None] = lambda: None) -> None:
        self.now = 100.0
        self.slept: list[float] = []
        self.hook = hook

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        self.hook()


@pytest.fixture
def command(
    make_host: Callable[..., Any], runner_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[int, str, str]]:
    def call(*argv: str, dsn: str, exists: bool = True, clock: FakeTime | None = None) -> tuple[int, str, str]:
        monkeypatch.setattr(operations_cli, "time", clock or FakeTime())
        tools = ClusterTools(
            ensure=lambda path: "postgresql://unused",
            stop=lambda path: None,
            create_database=lambda admin, name: dsn,
            exists=lambda path: exists,
        )
        captured = make_host({"AGENT_RUNNER_HOME": str(runner_home), "PATH": "/usr/bin:/bin"}, cluster=tools)
        code = run_cli(["operations", *argv], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    return call


def sql(dsn: str, query: str, *params: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cursor = conn.execute(query, params)
        return cursor.fetchall() if cursor.description else []


def executing_operation(rig: Rig, op_type: str = "github.commit") -> str:
    """One operation of a working session, put into `executing` as the daemon does before its executor."""
    found: list[str] = []

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors={})
        sid = await kit_.session()
        op_id = await kit_.request(sid, op_type, {"kind": "unit", "command": "true"})
        async with env.pool.connection() as conn:
            await records.update(conn, op_id, state="executing")
        found.append(op_id)

    run(rig, body)
    return found[0]


def test_drain_with_nothing_executing_is_drained_at_once_and_resume_ends_it(command: Any, store_dsn: str) -> None:
    sql(store_dsn, SET_MARKER, "2026-01-01T00:00:00Z")  # an old marker: a new drain starts its time again
    code, out, err = command("drain", dsn=store_dsn)
    assert (code, err) == (0, "")
    assert out == "runner.operations.drain state=drained executing=0 waited_s=0\n"
    [(began,)] = sql(store_dsn, MARKER)
    assert drain.holding(began, datetime.now(UTC))
    assert command("resume", dsn=store_dsn) == (0, "runner.operations.resume removed=yes\n", "")
    assert sql(store_dsn, MARKER) == []
    assert command("resume", dsn=store_dsn) == (0, "runner.operations.resume removed=no\n", "")


def test_drain_waits_until_the_executing_operation_ended(command: Any, store_dsn: str, rig: Rig) -> None:
    op_id = executing_operation(rig)

    def ended() -> None:
        sql(store_dsn, "UPDATE runner.operation SET state = 'succeeded' WHERE id = %s", op_id)

    clock = FakeTime(ended)
    code, out, _ = command("drain", "--wait", "60", dsn=store_dsn, clock=clock)
    assert code == 0
    assert out == "runner.operations.drain state=drained executing=0 waited_s=2\n"
    assert clock.slept == [operations_cli.POLL_S]


def test_drain_that_runs_out_of_time_names_what_still_executes(command: Any, store_dsn: str, rig: Rig) -> None:
    executing_operation(rig)
    sql(store_dsn, "UPDATE runner.operation SET updated_at = now() - interval '90 seconds'")
    clock = FakeTime()
    code, out, _ = command("drain", "--wait", "5", dsn=store_dsn, clock=clock)
    assert code == 1
    assert out.startswith("runner.operations.drain state=busy executing=1 waited_s=6 types=github.commit oldest_s=")
    assert int(out.split("oldest_s=")[1]) >= 90
    assert clock.slept == [2.0, 2.0, 2.0]
    assert len(sql(store_dsn, MARKER)) == 1  # the marker stays: the release ends it with `resume`
    # no wait at all: the state as it is now
    assert command("drain", "--wait", "0", dsn=store_dsn)[0] == 1


@pytest.mark.parametrize("op_type", sorted(drain.RESUMABLE))
def test_drain_does_not_wait_for_an_operation_the_next_daemon_takes_up(
    command: Any, store_dsn: str, rig: Rig, op_type: str
) -> None:
    """A test run may take longer than any drain: it goes on after the restart, so the switch comes at once."""
    executing_operation(rig, op_type)
    clock = FakeTime()
    code, out, _ = command("drain", "--wait", "300", dsn=store_dsn, clock=clock)
    assert (code, out) == (0, "runner.operations.drain state=drained executing=0 waited_s=0\n")
    assert clock.slept == []


def test_without_a_usable_store_both_commands_are_refused(command: Any, runner_dsn: str) -> None:
    error = "runner.error code=store_unavailable\n"
    for action in ("drain", "resume"):
        assert command(action, dsn=runner_dsn, exists=False) == (1, "", error)  # no store on this device
        assert command(action, dsn="postgresql://127.0.0.1:1/none?connect_timeout=1") == (1, "", error)


@pytest.mark.parametrize("wait", ["-1", "abc", "901"])
def test_drain_refuses_a_wait_outside_its_bounds(command: Any, store_dsn: str, wait: str) -> None:
    code, out, err = command("drain", "--wait", wait, dsn=store_dsn)
    assert (code, out) == (2, "")
    assert "a whole number of seconds from 0 to 900" in err
