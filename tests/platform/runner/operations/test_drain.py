"""U-RUN-operations: the drain before a planned restart (`operations/drain.py`, `agent-runner operations drain|resume`,
runbooks/platform-release.md).

While the marker is set the pipeline starts no executor: an accepted operation stays `accepted` for the next daemon,
which runs it (the daemon start removes the marker, `test_cli.py`). The command sets the marker and waits until no
operation is `executing`, or says which still are. The store is a real PostgreSQL database; the pipeline runs over the
RUN-07 kit, the command end to end through `run_cli`.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.cli import run_cli
from agent_runner.operations import cli as operations_cli
from agent_runner.operations import records
from agent_runner.operations.extensions import OperationContext
from agent_runner.store.cluster import ClusterTools

from ..reconcile.rig import Rig
from .kit import run, setup

MARKER = "SELECT value FROM runner.sync_state WHERE key = 'operations_drain'"


def drained(lines: list[str]) -> list[str]:
    return [line for line in lines if "drain_held" in line]


def test_a_drain_keeps_an_accepted_operation_for_the_next_daemon(rig: Rig) -> None:
    async def body(env: Any) -> None:
        calls: list[OperationContext] = []

        async def title(ctx: OperationContext) -> dict[str, Any]:
            calls.append(ctx)
            return {}

        kit_ = await setup(env, executors={"task.set_title": title})
        sid = await kit_.session()
        async with env.pool.connection() as conn:
            await conn.execute("INSERT INTO runner.sync_state (key, value) VALUES ('operations_drain', 'x')")
        op_id = await kit_.request(sid, "task.set_title", {"title": "Fix the login"})
        await kit_.pipeline.process(op_id)
        await kit_.pipeline.process(op_id)  # the next scan: still held, logged once
        op = await kit_.op(op_id)
        assert (op.state, op.answer, calls) == ("accepted", None, [])
        [line] = drained(kit_.lines)
        assert line.endswith(f"drain_held operation_id={op_id} type=task.set_title")
        assert [kind for kind, _ in await kit_.outbox()] == []  # no `executing` transition went out
        # the next daemon (the start removed the marker) executes it once
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.sync_state WHERE key = 'operations_drain'")
        await kit_.pipeline.process(op_id)
        op = await kit_.op(op_id)
        assert (op.state, len(calls)) == ("succeeded", 1)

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


def executing_operation(rig: Rig, op_type: str = "test.run") -> str:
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
    code, out, err = command("drain", dsn=store_dsn)
    assert (code, err) == (0, "")
    assert out == "runner.operations.drain state=drained executing=0 waited_s=0\n"
    [(began,)] = sql(store_dsn, MARKER)
    assert began.endswith("Z")
    # a second drain keeps the time the first began
    assert command("drain", "--wait", "0", dsn=store_dsn)[0] == 0
    assert sql(store_dsn, MARKER) == [(began,)]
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
    assert out.startswith("runner.operations.drain state=busy executing=1 waited_s=6 types=test.run oldest_s=")
    assert int(out.split("oldest_s=")[1]) >= 90
    assert clock.slept == [2.0, 2.0, 2.0]
    assert len(sql(store_dsn, MARKER)) == 1  # the marker stays: the restart or `resume` ends it
    # no wait at all: the state as it is now
    assert command("drain", "--wait", "0", dsn=store_dsn)[0] == 1


def test_without_a_usable_store_both_commands_are_refused(command: Any, runner_dsn: str) -> None:
    error = "runner.error code=store_unavailable\n"
    for action in ("drain", "resume"):
        assert command(action, dsn=runner_dsn, exists=False) == (1, "", error)  # no store on this device
        assert command(action, dsn="postgresql://127.0.0.1:1/none?connect_timeout=1") == (1, "", error)
        assert command(action, dsn=runner_dsn) == (1, "", error)  # a store without the runner's tables


@pytest.mark.parametrize("wait", ["-1", "abc", "3601"])
def test_drain_refuses_a_wait_outside_its_bounds(command: Any, store_dsn: str, wait: str) -> None:
    code, out, err = command("drain", "--wait", wait, dsn=store_dsn)
    assert (code, out) == (2, "")
    assert "a whole number of seconds from 0 to 3600" in err
