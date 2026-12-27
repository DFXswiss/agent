"""The hard lifetime of a test or CI VM (ADR-1849, `agent_runner.workvm.lifetime`): the bound and its phases on a fake
host clock, and test runs and CI checks against a migrated store, a fake Lima, a fake job helper and a fake guest - from
the allocation (never the queue), through a stuck transfer, a silent guest, an oversized, missing or shorter time limit,
a cancellation, a log that cannot be delivered and a deletion that fails, to the confirmed teardown."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_runner.ci.area import Area
from agent_runner.ci.build import command as build_command
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.subagents import guest_features
from agent_runner.subagents.guest_features import RUN_LIFETIME
from agent_runner.workvm import jobmemory, lifetime, work_cap
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.lifetime import Lifetime, Policy, PolicyMissing, bounded, lifetime_for
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import Store
from agent_runner.workvm.testrun import TestRuns as Runs

from ..ci.kit import ORG as CI_ORG
from ..ci.kit import PR_SESSION, PR_TASK, REPO, SHA
from ..ci.kit import WG as CI_WG
from .kit import START, VM_ID, World, session

OP = "0193000a-0000-7000-8000-0000000000e1"
ACTOR = "0193000a-0000-7000-8000-0000000000e3"


TIMELINE = {
    "interval_ms": 5000,
    "step_ms": 5000,
    "started_at": 1,
    "ended_at": 2,
    "peak_bytes": 1,
    "oom_kills": 0,
    "samples": [[0, 1, 1, 0, 0, 0]],
}
"""The answer `workvm-job memory` gives for a short job."""


class Host:
    """The host's monotonic clock: it moves only when someone sleeps (`sleep`), and the runner's wall clock with it."""

    def __init__(self, world: World) -> None:
        self.now = 0.0
        self.world = world

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.world.now += timedelta(seconds=seconds)
        await asyncio.sleep(0)


# -- the policy --------------------------------------------------------------------------------------------------------

HUB = Policy(limit=5400, finalize=60, teardown=60)
"""The hub's policy of ADR-1849 (`agent_hub.sessions.run_lifetime.policy`)."""
SHORT = Policy(limit=180, finalize=60, teardown=60)
"""A short cap of a disposable fixture: one minute for setup and job."""


def named(policy: Policy) -> dict[str, int]:
    return {"limit_seconds": policy.limit, "finalize_seconds": policy.finalize, "teardown_seconds": policy.teardown}


@pytest.mark.parametrize("desired", [None, {}, {lifetime.FIELD: None}])
def test_no_policy_while_the_hub_names_none(desired: dict[str, Any] | None) -> None:
    assert lifetime.of(desired) is None


@pytest.mark.parametrize("policy", [HUB, SHORT, Policy(3600, 1, 1)])
def test_the_policy_the_hub_names(policy: Policy) -> None:
    assert lifetime.of({lifetime.FIELD: named(policy)}) == policy


@pytest.mark.parametrize(
    "value",
    [
        5400,
        "5400",
        [5400],
        {"limit_seconds": 5400},
        {**named(HUB), "more": 1},
        {**named(HUB), "limit_seconds": 0},
        {**named(HUB), "finalize_seconds": -1},
        {**named(HUB), "teardown_seconds": True},
        {**named(HUB), "limit_seconds": 5400.0},
        {"limit_seconds": 120, "finalize_seconds": 60, "teardown_seconds": 60},  # no time left for the job
    ],
)
def test_a_malformed_policy_is_refused(value: Any) -> None:
    """The runner has no value of its own (rule E-76): it neither clamps nor replaces a malformed policy."""
    with pytest.raises(PolicyMissing):
        lifetime.of({lifetime.FIELD: value})


def life(allocated: float = 1000.0, policy: Policy = HUB) -> Lifetime:
    return Lifetime(policy=policy, allocated=allocated, allocated_at=START)


def test_the_deadline_is_5400_seconds_after_the_allocation() -> None:
    found = life()
    assert found.deadline == 1000.0 + 5400
    assert found.deadline > 1000.0 + 5399  # at 5399 s the VM still lives
    assert found.work_until == 1000.0 + 5400 - 60 - 60
    assert found.body(reached=False, cleanup="deleted") == {
        "limit_seconds": 5400,
        "deadline_at": "2026-11-23T11:30:00.000Z",
        "reached": False,
        "cleanup": "deleted",
    }


def test_the_job_limit_is_the_shorter_of_the_requested_one_and_what_is_left() -> None:
    found = life()
    assert found.job_seconds(86400, 1000.0) == 5280  # an oversized limit is cut to the life
    assert found.job_seconds(3600, 1000.0) == 3600  # the default of test.run stays
    assert found.job_seconds(120, 1000.0) == 120  # a shorter limit stays
    assert found.job_seconds(3600, 1000.0 + 4000) == 1280  # setup used part of the life
    assert found.job_seconds(3600, found.work_until - 1) == 1
    assert found.job_seconds(3600, found.work_until - 0.5) == 0  # no whole second: the job does not start
    assert found.job_seconds(3600, found.work_until + 10) == 0


def test_finalization_never_reaches_into_the_teardown() -> None:
    found = life()
    assert found.finalize_until(2000.0) == 2000.0 + 60
    assert found.finalize_until(found.work_until) == found.deadline - 60
    assert found.finalize_until(found.deadline) == found.deadline - 60


def test_the_life_starts_at_the_allocation_never_later() -> None:
    """The queue before the allocation is not counted; an allocation the runner does not know counts from now; a
    stale allocation time from the future (another clock) never lengthens the life."""
    queued = lifetime_for(HUB, 4000.0, now=4100.0, wall=START)
    assert queued is not None
    assert (queued.allocated, queued.allocated_at) == (4000.0, START - timedelta(seconds=100))
    assert lifetime_for(HUB, None, now=4100.0, wall=START) == Lifetime(HUB, 4100.0, START)
    assert lifetime_for(HUB, 9000.0, now=4100.0, wall=START) == Lifetime(HUB, 4100.0, START)
    assert lifetime_for(None, 4000.0, now=4100.0, wall=START) is None


def run_bounded(work: Any, until: float, host_start: float = 0.0) -> tuple[tuple[bool, Any], float]:
    clock = SimpleNamespace(now=host_start)

    async def sleep(seconds: float) -> None:
        clock.now += seconds
        await asyncio.sleep(0)

    async def main() -> tuple[bool, Any]:
        return await bounded(work(clock), until, lambda: clock.now, sleep)

    return asyncio.run(main()), clock.now


def test_bounded_work_that_ends_at_5399_seconds_keeps_its_result() -> None:
    async def work(clock: Any) -> str:
        while clock.now < 5399:
            await asyncio.sleep(0)
        return "done"

    (done, result), at = run_bounded(work, 5400.0)
    assert (done, result) == (True, "done")
    assert 5399 <= at <= 5400


def test_bounded_work_of_a_silent_guest_is_cancelled_at_5400_seconds() -> None:
    """The host clock alone decides: a work that waits for a guest that never answers ends exactly at the bound."""
    cancelled = asyncio.Event()

    async def work(_clock: Any) -> str:
        try:
            await asyncio.Event().wait()  # the guest never answers
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "never"

    (done, result), at = run_bounded(work, 5400.0)
    assert (done, result, at) == (False, None, 5400.0)
    assert cancelled.is_set()


def test_bounded_work_whose_bound_passed_before_it_began_is_cancelled_at_once() -> None:
    async def work(_clock: Any) -> str:
        await asyncio.Event().wait()
        return "never"

    (done, _result), at = run_bounded(work, 5400.0, host_start=6000.0)
    assert (done, at) == (False, 6000.0)


def test_bounded_work_that_fails_passes_its_failure_on() -> None:
    async def work(_clock: Any) -> str:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        run_bounded(work, 5400.0)


def test_a_cancelled_caller_cancels_the_bounded_work() -> None:
    cancelled = asyncio.Event()

    async def main() -> None:
        async def work() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.ensure_future(bounded(work(), 5400.0, lambda: 0.0, asyncio.sleep, tick=0.01))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    asyncio.run(main())
    assert cancelled.is_set()


@pytest.mark.parametrize("answer", ["raise", "return"])
def test_bounded_work_that_answers_its_cut_otherwise_is_still_cut(answer: str) -> None:
    """A cut work that ends with another exception or a value after its cancellation: the bound still answers
    `(False, None)`, and the failure is retrieved (no warning of an exception nobody read)."""
    cut = asyncio.Event()

    async def work(_clock: Any) -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cut.set()
            if answer == "raise":
                raise RuntimeError("cleanup failed") from None
            return "late"
        return "never"

    (done, result), at = run_bounded(work, 5400.0)
    assert (done, result, at) == (False, None, 5400.0)
    assert cut.is_set()


def test_bounded_work_that_ignores_its_cut_is_left_after_the_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A work that goes on after its cancellation holds the bound only `CANCEL_GRACE_SECONDS`, then the bound answers
    `(False, None)` without it."""
    monkeypatch.setattr(lifetime, "CANCEL_GRACE_SECONDS", 0.01)
    still_running = asyncio.Event()

    async def work(_clock: Any) -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            still_running.set()
            await asyncio.sleep(0.2)  # ignores the cut, longer than the grace
        return "late"

    (done, result), at = run_bounded(work, 5400.0)
    assert (done, result, at) == (False, None, 5400.0)
    assert still_running.is_set()


# -- test runs -------------------------------------------------------------------------------------------------------


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.workspace = {"repos/o/r/test_calc.py": b"assert 1 + 1 == 2\n"}

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def ctx(params: dict[str, Any], vm_id: str | None = None) -> OperationContext:
    """The operation of `session()`; by default without a workgroup VM, so its guest counts as the current one
    (`guest_features.current_guest`); `vm_id` names a VM whose golden says which guest it is (`guest`)."""
    op: Any = SimpleNamespace(id=OP, actor_id=ACTOR)
    local = replace(session(), vm_id=vm_id)
    return OperationContext(context=None, operation=op, session=local, params=params, data={}, attempt=1, env="env")


async def guest(vms: WorkVms, changes: list[str]) -> None:
    """The workgroup VM `VM_ID` of `session()` on a golden whose guest has the contract changes `changes`."""
    async with vms.deps.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state,"
            " guest_changes) VALUES ('g-test', 'golden-test', '2.1.330', '0.100.0', 'sha256:x', 'ready', %s)",
            (changes,),
        )
        await conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, 'wp-t-vm', 'g-test', 'running', 'x', 2, 4096)",
            (VM_ID,),
        )


@pytest.mark.parametrize(
    ("changes", "kept"),
    [
        ([], False),  # an older guest: its contracts know neither `lifetime` nor the reason
        ([RUN_LIFETIME.name], True),  # a guest with the change gets the whole result
    ],
)
def test_a_guest_without_the_contract_change_gets_the_result_it_knows(
    world: World, changes: list[str], kept: bool
) -> None:
    world.scripts["forever"] = (b"x", "running", None)
    host = Host(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms, changes)
        return await bound(vms, host, SHORT).execute(ctx({"kind": "unit", "command": "forever"}, VM_ID))

    result = world.run(body)
    assert result["state"] == "timed_out"
    if kept:
        assert result["reason"] == "lifetime"
        assert result["lifetime"]["reached"] is True
    else:
        assert result["reason"] is None
        assert "lifetime" not in result
    final = [body for _i, kind, body in world.events if kind == "test.run"][-1]
    assert final["reason"] == "lifetime"  # the event of the hub keeps it either way


@pytest.mark.parametrize(
    ("changes", "kept"),
    [
        ([], False),  # an older guest reads the stored result of a run a newer guest of its task requested
        ([RUN_LIFETIME.name], True),
    ],
)
def test_every_reader_of_a_stored_result_gives_an_older_guest_the_form_it_knows(
    world: World, changes: list[str], kept: bool
) -> None:
    """`guest_features.answer_for`, the path of `get_operation` and of a duplicate's answer
    (`operations.pipeline`): the stored result of a bounded `test.run` reaches a guest before `RUN_LIFETIME` without
    `lifetime` and with the reason null, a guest with the change unchanged; an answer of another operation, or a run
    the bound did not end, stays as it is for both."""
    life = {"limit_seconds": 5400, "deadline_at": "2026-12-22T13:30:00.000Z", "reached": True, "cleanup": "deleted"}
    bounded_run = {"run_id": "tr-0123456789ab", "state": "timed_out", "exit_code": None, "reason": "lifetime"}
    stored = {"operation_id": OP, "status": "succeeded", "result": {**bounded_run, "lifetime": life}}
    plain = {"operation_id": OP, "status": "succeeded", "result": {**bounded_run, "reason": None}}
    other = {"operation_id": OP, "status": "succeeded", "result": {"reason": "lifetime", "lifetime": life}}
    assert guest_features.LIFETIME_REASON == lifetime.REASON
    assert (RUN_LIFETIME, guest_features.without_lifetime) in guest_features.older_forms("test.run")

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await guest(vms, changes)
        return [
            await guest_features.answer_for(vms.deps.db, VM_ID, answer, op_type)
            for answer, op_type in ((stored, "test.run"), (plain, "test.run"), (other, "github.comment"))
        ]

    seen, unbounded, unrelated = world.run(body)
    if kept:
        assert seen == stored
    else:
        assert seen == {**stored, "result": {**bounded_run, "reason": None}}
    assert unbounded == plain
    assert unrelated == other


async def quick(_seconds: float) -> None:
    """The bound's wait between two looks at the host clock: one turn of the event loop that moves no fake time, so
    only the work (its polls, a stuck step) moves the clock and the bound looks after every step of it."""
    await asyncio.sleep(0)


def bound(vms: WorkVms, host: Host, limit: Policy | None) -> Runs:
    """The runs of `vms` on the host clock `host`, with the bound `limit` the hub names, and the hub's default size of
    1 core (`default_cpus` of the device state, KONZEPT E-84 point 2) for a run that names no size, as the service's
    `vm_size.default_cpus` gives it."""
    vms.deps.monotonic = host
    vms.deps.sleep = host.sleep
    vms.deps.run_lifetime = lambda: limit
    vms.deps.default_cpus = lambda: 1
    return Runs(
        workvms=vms,
        store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
        poll_seconds=5.0,
        clock=host,
        tick=quick,
    )


def vm_rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT id, scope, state, delete_reason FROM runner.workvm ORDER BY created_at"))


def deletions(world: World, host: Host) -> list[float]:
    """The host times of the Lima deletions (filled as they happen)."""
    found: list[float] = []
    world.on_delete = lambda _world, _name: found.append(host.now)
    return found


def test_an_oversized_time_limit_ends_with_the_life_and_the_vm_goes_before_5400_seconds(world: World) -> None:
    world.scripts["forever"] = (b"still running\n", "running", None)
    host = Host(world)
    deleted = deletions(world, host)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, float]]:
        result = await bound(vms, host, HUB).execute(
            ctx({"kind": "unit", "command": "forever", "timeout_seconds": 86400})
        )
        return result, dict(vms.allocated)

    result, allocated = world.run(body)
    assert (result["state"], result["reason"]) == ("timed_out", "lifetime")
    assert result["lifetime"] == {
        "limit_seconds": 5400,
        "deadline_at": "2026-11-23T11:30:00.000Z",  # START + 5400 s: the VM was allocated at host time 0
        "reached": True,
        "cleanup": "deleted",
    }
    assert world.started[0]["timeout"] == "5280"  # the guest's helper gets the shorter limit too
    assert result["tail"].endswith("still running\n")  # from the host's mirror, without holding the VM
    assert result["log"] == {"bytes": len(b"still running\n"), "kept": "nowhere"}
    (vm,) = vm_rows(world)
    assert (vm["scope"], vm["state"], vm["delete_reason"]) == ("run", "deleted", "run_ended")
    assert len(deleted) == 1
    assert deleted[0] < HUB.limit
    assert allocated == {}  # nothing of the VM stays in memory
    assert world.instances == {}
    final = [body for _i, kind, body in world.events if kind == "test.run"][-1]
    assert (final["state"], final["reason"]) == ("timed_out", "lifetime")
    assert "still running" not in json.dumps(final)  # the stored event carries no output


@pytest.mark.parametrize(
    ("params", "started", "state", "reason"),
    [
        ({"timeout_seconds": 120}, "120", "timed_out", None),  # a shorter limit stays the job's own
        ({}, "3600", "timed_out", None),  # the default of test.run stays
    ],
)
def test_a_shorter_or_missing_time_limit_stays_within_the_life(
    world: World, params: dict[str, Any], started: str, state: str, reason: str | None
) -> None:
    world.scripts["forever"] = (b"x", "running", None)
    host = Host(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await bound(vms, host, HUB).execute(ctx({"kind": "unit", "command": "forever", **params}))

    result = world.run(body)
    assert world.started[0]["timeout"] == started
    assert (result["state"], result["reason"]) == (state, reason)
    assert result["lifetime"]["reached"] is False
    assert result["lifetime"]["cleanup"] == "deleted"
    assert host.now < HUB.limit


@pytest.mark.parametrize(
    ("command", "state", "reason", "reached"),
    [("pytest -q", "passed", None, False), ("forever", "timed_out", "lifetime", True)],
)
def test_a_run_of_several_cores_lives_within_the_same_bound(
    world: World, command: str, state: str, reason: str | None, reached: bool
) -> None:
    """#2481: a test VM of 8 cores, while the hub caps the work VMs at 1 core and names the lifetime: it gets its cores,
    and the 90 minutes bound it like a VM of 1 core."""
    world.scripts["pytest -q"] = (b"1 passed\n", "exited", 0)
    world.scripts["forever"] = (b"still running\n", "running", None)
    host = Host(world)
    deleted = deletions(world, host)

    async def body(vms: WorkVms) -> dict[str, Any]:
        vms.deps.work_max_cpus = lambda: work_cap.Cap(1, frozenset({"task", "session", "browser"}))
        params = {"kind": "unit", "command": command, "cpus": 8, "timeout_seconds": 86400}
        return await bound(vms, host, HUB).execute(ctx(params))

    result = world.run(body)
    assert (result["state"], result.get("reason")) == (state, reason)
    assert result["resources"]["cpus"] == 8
    assert (result["lifetime"]["reached"], result["lifetime"]["cleanup"]) == (reached, "deleted")
    assert len(deleted) == 1
    assert deleted[0] < HUB.limit
    assert world.instances == {}


def test_a_run_without_a_bound_works_as_before(world: World) -> None:
    world.scripts["pytest -q"] = (b"1 passed\n", "exited", 0)
    host = Host(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await bound(vms, host, None).execute(
            ctx({"kind": "unit", "command": "pytest -q", "timeout_seconds": 86400})
        )

    result = world.run(body)
    assert result["state"] == "passed"
    assert "lifetime" not in result
    assert world.started[0]["timeout"] == "86400"


def test_the_life_starts_after_the_queue_and_a_later_switch_never_moves_it(world: World) -> None:
    """The VM waits 4000 s before it is allocated (the queue), then its transfer hangs; the host cuts setup at 5280 s
    after the allocation, not after the request, and the switch going off meanwhile changes nothing for this run."""
    host = Host(world)
    deleted = deletions(world, host)
    hung = asyncio.Event()

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = bound(vms, host, HUB)
        check_new, calls = vms.check_new, {"n": 0}

        async def queued(*args: Any, **kwargs: Any) -> Any:
            calls["n"] += 1
            if calls["n"] == 2:  # inside `obtain`, before the queue: the wait does not count
                host.now += 4000
                vms.deps.run_lifetime = lambda: None  # the switch went off after the run read it
            return await check_new(*args, **kwargs)

        async def stuck(*_args: Any, **_kwargs: Any) -> None:
            hung.set()
            while True:  # the transfer never ends while the host's time goes on
                await host.sleep(5)

        vms.check_new = queued  # type: ignore[method-assign]
        vms.push_export = stuck  # type: ignore[method-assign,assignment]
        return await runs.execute(ctx({"kind": "unit", "command": "x"}))

    result = world.run(body)
    assert hung.is_set()
    assert (result["state"], result["reason"], result["exit_code"]) == ("timed_out", "lifetime", None)
    assert result["lifetime"]["reached"] is True
    assert world.started == []  # no job started
    (at,) = deleted
    assert 4000 + 5280 <= at < 4000 + HUB.limit
    assert any(line.startswith("runner.testrun lifetime_reached") for line in world.logs)


def test_a_run_timed_out_by_its_own_helper_under_the_life_names_the_lifetime(world: World) -> None:
    """The guest's helper ends the job at the shorter limit the life gave it (`timed_out` in the VM, 5280 s instead of
    the requested 86400 s): the run names the reason `lifetime` (`TestRuns._execute_job`), though the host never had to
    cut it."""
    world.scripts["slow"] = (b"x", "timed_out", None)
    host = Host(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await bound(vms, host, HUB).execute(ctx({"kind": "unit", "command": "slow", "timeout_seconds": 86400}))

    result = world.run(body)
    assert (result["state"], result["reason"], result["exit_code"]) == ("timed_out", "lifetime", None)
    assert result["lifetime"]["reached"] is True
    assert world.started[0]["timeout"] == str(HUB.limit - HUB.finalize - HUB.teardown)
    assert not any(line.startswith("runner.testrun lifetime_reached") for line in world.logs)  # not the host cut
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def test_a_transfer_that_uses_up_the_life_starts_no_job(world: World) -> None:
    """The transfer of the workspace returns with less than one second left before `work_until`: the job is never
    started (`TestRuns._execute_job`, 13-work-vm.md section 12.2b), the run ends `timed_out` with the reason `lifetime`
    and its VM goes - before the bound cuts the work."""
    host = Host(world)
    deleted = deletions(world, host)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = bound(vms, host, HUB)

        async def slow(*_args: Any, **_kwargs: Any) -> dict[str, int]:
            host.now = HUB.limit - HUB.finalize - HUB.teardown - 0.5  # half a second before `work_until`
            return {"files": 1, "bytes": 1}

        vms.push_export = slow  # type: ignore[method-assign]
        return await runs.execute(ctx({"kind": "unit", "command": "pytest -q"}))

    result = world.run(body)
    assert (result["state"], result["reason"], result["exit_code"]) == ("timed_out", "lifetime", None)
    assert result["lifetime"]["reached"] is True
    assert result["lifetime"]["cleanup"] == "deleted"
    assert world.started == []  # no job started
    assert not any(line.startswith("runner.testrun lifetime_reached") for line in world.logs)  # not the host cut
    (at,) = deleted
    assert at < HUB.limit
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def test_a_short_cap_ends_a_silent_guest_on_the_host_clock(world: World) -> None:
    """The short-cap experiment of ADR-1849 in a disposable fixture (the deployed bound stays as it is): a bound of
    180 s, a guest that answers no poll and claims 7 ms of runtime in every answer it gave before; the run ends by the
    host's clock and its VM goes before the 180 s."""
    world.scripts["forever"] = (b"x", "running", None)
    host = Host(world)
    deleted = deletions(world, host)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = bound(vms, host, SHORT)
        original = vms.deps.shell_for

        def shell_for(vm: Any) -> Any:
            call = original(vm)

            async def silent(argv: Any, **kwargs: Any) -> ShellResult:
                if argv[3] == "wait":
                    return ShellResult(255, b"", False)  # the guest does not answer
                return await call(argv, **kwargs)

            return silent

        vms.deps.shell_for = shell_for
        return await runs.execute(ctx({"kind": "unit", "command": "forever"}))

    result = world.run(body)
    assert (result["state"], result["reason"]) == ("timed_out", "lifetime")
    assert world.started[0]["timeout"] == str(SHORT.limit - SHORT.finalize - SHORT.teardown)
    (at,) = deleted
    assert at < SHORT.limit
    assert result["lifetime"]["limit_seconds"] == SHORT.limit


def test_a_log_that_cannot_be_delivered_never_holds_the_vm(world: World) -> None:
    """The memory timeline's report hangs: finalization ends after the hub's `finalize_seconds`, the tail comes from
    the host's mirror, and the VM goes."""
    world.scripts["pytest -q"] = (b"collected 1 item\n1 passed\n", "exited", 0)
    world.timelines["*"] = TIMELINE
    host = Host(world)
    deleted = deletions(world, host)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = bound(vms, host, HUB)

        async def hanging(_item: dict[str, Any]) -> None:
            while True:  # the report never ends while the host's time goes on
                await host.sleep(5)

        vms.deps.report_memory = hanging
        return await runs.execute(ctx({"kind": "unit", "command": "pytest -q"}))

    result = world.run(body)
    assert (result["state"], result["exit_code"]) == ("passed", 0)
    assert result["tail"].endswith("1 passed\n")
    assert result["lifetime"]["cleanup"] == "deleted"
    (at,) = deleted
    assert at <= HUB.finalize + 10
    assert any(line.startswith("runner.testrun finalize_cut") for line in world.logs)


def test_a_failed_deletion_is_reported_pending_and_the_sweep_repeats_it(world: World) -> None:
    world.scripts["pytest -q"] = (b"1 passed\n", "exited", 0)
    world.fail.add("delete")
    host = Host(world)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        result = await bound(vms, host, HUB).execute(ctx({"kind": "unit", "command": "pytest -q"}))
        before = vm_rows(world)
        world.fail.discard("delete")
        await vms.sweep()
        return result, before, vm_rows(world)

    result, before, after = world.run(body)
    assert result["state"] == "passed"
    assert result["lifetime"]["cleanup"] == "pending"  # never reported as done before it is
    assert [row["state"] for row in before] == ["deleting"]
    assert [row["state"] for row in after] == ["deleted"]
    assert any(line.startswith("runner.alert run_vm_cleanup_pending") for line in world.logs)
    assert world.instances == {}


def test_a_cancelled_run_ends_at_once_and_its_vm_goes(world: World) -> None:
    world.scripts["forever"] = (b"x", "running", None)
    host = Host(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        runs = bound(vms, host, HUB)
        task = asyncio.ensure_future(runs.execute(ctx({"kind": "unit", "command": "forever"})))
        while not world.started:
            await asyncio.sleep(0)
        runs.cancel(reason="session_ended", session_id=session().id)
        return await task

    result = world.run(body)
    assert (result["state"], result["reason"]) == ("cancelled", "cancelled")
    assert result["lifetime"]["reached"] is False
    assert vm_rows(world)[0]["delete_reason"] == "session_ended"
    assert host.now < 60


def test_a_malformed_policy_refuses_the_run_before_any_vm(world: World) -> None:
    """Rule E-76: a policy the runner cannot read refuses the run visibly (`workvm_unavailable`, `decision_missing`)
    before any VM is used - never a bound of the device's own and never a run without one."""
    host = Host(world)

    async def body(vms: WorkVms) -> OperationFailed:
        runs = bound(vms, host, None)

        def malformed() -> Policy | None:
            raise PolicyMissing("a value is no positive integer")

        vms.deps.run_lifetime = malformed
        with pytest.raises(OperationFailed) as failed:
            await runs.execute(ctx({"kind": "unit", "command": "pytest -q", "timeout_seconds": 86400}))
        return failed.value

    failed = world.run(body)
    assert (failed.code, failed.cause, failed.retryable) == ("workvm_unavailable", "decision_missing", False)
    assert failed.message == lifetime.MISSING
    assert vm_rows(world) == []
    assert world.started == []
    assert any("decision_missing field=run_vm_lifetime" in line for line in world.logs)


# -- CI checks -------------------------------------------------------------------------------------------------------

CI_ARCHIVE = "0123456789abcdef01234567.tar.gz"


def head_archive() -> bytes:
    """A GitHub tarball: one top directory with one file."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("example-repo-aaaaaaa/README.md")
        info.size = 5
        archive.addfile(info, io.BytesIO(b"hello"))
    return buffer.getvalue()


def request() -> dict[str, Any]:
    return {
        "owner": {"org_id": CI_ORG, "wg_id": CI_WG, "task_id": PR_TASK, "session_id": PR_SESSION},
        "key": f"{REPO}#7@{SHA}/unit",
        "archive": CI_ARCHIVE,
        "check": {"name": "unit", "command": "pytest -q", "cwd": ".", "cpus": 4, "timeout_seconds": 600},
    }


def test_a_ci_check_ends_with_its_vm_s_life(world: World, tmp_path: Path) -> None:
    """A CI check of 600 s under a bound of 180 s: its command gets 60 s, ends `timed_out` with the reason `lifetime`,
    and its VM goes before the bound - one command, one VM."""
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / CI_ARCHIVE).write_bytes(head_archive())
    world.scripts["pytest -q"] = (b"x", "running", None)
    host = Host(world)
    deleted = deletions(world, host)

    async def main(vms: WorkVms) -> dict[str, Any]:
        vms.deps.monotonic = host
        vms.deps.sleep = host.sleep
        vms.deps.run_lifetime = lambda: SHORT

        def waited(found: World) -> None:  # every poll of the job takes one second of the host's time
            if found.shell_calls and found.shell_calls[-1][1] == "wait":
                host.now += 1

        world.on_shell = waited

        async def enqueue(_item: Any) -> None:
            return None

        area = Area(vms, enqueue, world.logs.append, spool=spool, clock=host, tick=quick, poll_s=0.0)
        try:
            check_id = (await area.handle("check", request()))["check_id"]
            found = area.checks[check_id]
            assert found.task is not None
            await asyncio.gather(found.task, return_exceptions=True)
            return dict(await area.handle("result", {"check_id": check_id}))
        finally:
            await area.close()

    answer = world.run(main)
    assert (answer["state"], answer["reason"]) == ("timed_out", "lifetime")
    assert [job["timeout"] for job in world.started] == [str(SHORT.limit - SHORT.finalize - SHORT.teardown)]
    (at,) = deleted
    assert at < SHORT.limit
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def test_a_malformed_policy_ends_a_ci_check_error_before_any_vm(world: World, tmp_path: Path) -> None:
    """Rule E-76: a CI check under a policy the runner cannot read ends `error` (`decision_missing`) before any VM is
    used, never with a bound of the device's own."""
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / CI_ARCHIVE).write_bytes(head_archive())
    host = Host(world)

    async def main(vms: WorkVms) -> dict[str, Any]:
        vms.deps.monotonic = host

        def malformed() -> Policy | None:
            raise PolicyMissing("no object of limit_seconds, finalize_seconds and teardown_seconds")

        vms.deps.run_lifetime = malformed

        async def enqueue(_item: Any) -> None:
            return None

        area = Area(vms, enqueue, world.logs.append, spool=spool, clock=host, tick=quick, poll_s=0.0)
        try:
            check_id = (await area.handle("check", request()))["check_id"]
            found = area.checks[check_id]
            assert found.task is not None
            await asyncio.gather(found.task, return_exceptions=True)
            return dict(await area.handle("result", {"check_id": check_id}))
        finally:
            await area.close()

    answer = world.run(main)
    assert (answer["state"], answer["reason"], answer["workvm_id"]) == ("error", "decision_missing", None)
    assert vm_rows(world) == []
    assert world.started == []


def run_check(
    world: World,
    tmp_path: Path,
    policy: Policy,
    *,
    prepare: Any = None,
    build: bool = False,
    after: Any = None,
) -> tuple[dict[str, Any], list[float]]:
    """One CI check (or, with `build`, one image build) of `request()` under `policy` on the host clock of `world`
    (`Host`); `prepare(vms, host)` changes the deps before the area starts, `after(vms)` runs once the check ended.
    Answers the check's result and the host times of the Lima deletions."""
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / CI_ARCHIVE).write_bytes(head_archive())
    images = tmp_path / "images"
    images.mkdir()
    host = Host(world)

    async def main(vms: WorkVms) -> dict[str, Any]:
        vms.deps.monotonic = host
        vms.deps.sleep = host.sleep
        vms.deps.run_lifetime = lambda: policy
        if prepare is not None:
            prepare(vms, host)

        async def enqueue(_item: Any) -> None:
            return None

        area = Area(vms, enqueue, world.logs.append, spool=spool, images=images, clock=host, tick=quick, poll_s=0.0)
        try:
            if build:
                body = {**request(), "key": f"{REPO}/build/develop@{SHA}", "build": BUILD}
                del body["check"]
                check_id = (await area.handle("build", body))["check_id"]
            else:
                check_id = (await area.handle("check", request()))["check_id"]
            found = area.checks[check_id]
            assert found.task is not None
            await asyncio.gather(found.task, return_exceptions=True)
            answer = dict(await area.handle("result", {"check_id": check_id}))
            if after is not None:
                await after(vms)
            return answer
        finally:
            await area.close()

    deleted = deletions(world, host)
    return world.run(main), deleted


BUILD = {"repo": REPO, "branch": "develop", "sha": SHA, "cpus": 4, "timeout_seconds": 1800, "max_bytes": 1024**2}
"""The spec of an image build (`Area.build`)."""


def unpack_takes(seconds: float) -> Any:
    """A `prepare` whose unpacking of the head archive takes `seconds` of the host's time."""

    def prepare(vms: WorkVms, host: Host) -> None:
        original = vms.deps.shell_for

        def shell_for(vm: Any) -> Any:
            call = original(vm)

            async def timed(argv: Any, **kwargs: Any) -> ShellResult:
                answer = await call(argv, **kwargs)
                if list(argv[:4]) == ["sudo", "-n", "/bin/sh", "-c"] and "tar" in str(argv[4]):
                    host.now += seconds
                return answer

            return timed

        vms.deps.shell_for = shell_for

    return prepare


def test_a_ci_check_whose_unpacking_uses_up_the_life_starts_no_command(world: World, tmp_path: Path) -> None:
    """Unpacking the head leaves less than one second before `work_until`: the command never starts (`Area._execute`),
    the check ends `timed_out` with the reason `lifetime`, and its VM goes - the host never had to cut it."""
    work = SHORT.limit - SHORT.finalize - SHORT.teardown
    answer, _ = run_check(world, tmp_path, SHORT, prepare=unpack_takes(work - 0.5))
    assert (answer["state"], answer["reason"], answer["job_id"]) == ("timed_out", "lifetime", None)
    assert world.started == []
    assert not any(line.startswith("runner.ci lifetime_reached") for line in world.logs)
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def test_a_ci_check_timed_out_by_its_own_helper_under_the_life_names_the_lifetime(world: World, tmp_path: Path) -> None:
    """The guest's helper ends the job at the shorter limit the life gave it (`timed_out` in the VM): the check names
    the reason `lifetime`, though the host never had to cut it (`by_life`)."""
    world.scripts["pytest -q"] = (b"x", "timed_out", None)
    answer, _ = run_check(world, tmp_path, SHORT)
    assert (answer["state"], answer["reason"]) == ("timed_out", "lifetime")
    assert [job["timeout"] for job in world.started] == [str(SHORT.limit - SHORT.finalize - SHORT.teardown)]
    assert not any(line.startswith("runner.ci lifetime_reached") for line in world.logs)
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def silent_polls(vms: WorkVms, host: Host) -> None:
    """A `prepare` whose guest answers no poll of the job (`wait` never returns) while the host's time goes on."""
    original = vms.deps.shell_for

    def shell_for(vm: Any) -> Any:
        call = original(vm)

        async def silent(argv: Any, **kwargs: Any) -> ShellResult:
            if len(argv) > 3 and argv[3] == "wait":
                while True:
                    await host.sleep(5)
            return await call(argv, **kwargs)

        return silent

    vms.deps.shell_for = shell_for


def test_a_ci_check_whose_guest_goes_silent_is_cut_by_the_host(world: World, tmp_path: Path) -> None:
    """The guest answers no poll: the host cuts the check at `work_until` (`runner.ci lifetime_reached`), the
    collection of its output ends after the finalization window, and its VM goes before the bound."""
    world.scripts["pytest -q"] = (b"x", "running", None)
    answer, deleted = run_check(world, tmp_path, SHORT, prepare=silent_polls)
    assert (answer["state"], answer["reason"]) == ("timed_out", "lifetime")
    assert any(line.startswith("runner.ci lifetime_reached") for line in world.logs)
    assert any(line.startswith("runner.ci finalize_cut") for line in world.logs)
    (at,) = deleted
    assert at < SHORT.limit
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def test_a_ci_check_whose_timeline_never_arrives_keeps_only_the_size_of_its_output(
    world: World, tmp_path: Path
) -> None:
    """The memory timeline's report hangs: finalization ends after `finalize_seconds`, the check keeps the size of its
    output kept nowhere, and its VM goes."""
    world.scripts["pytest -q"] = (b"1 passed\n", "exited", 0)
    world.timelines["*"] = TIMELINE

    def hanging_report(vms: WorkVms, host: Host) -> None:
        async def report(_item: dict[str, Any]) -> None:
            while True:
                await host.sleep(5)

        vms.deps.report_memory = report

    answer, deleted = run_check(world, tmp_path, HUB, prepare=hanging_report)
    assert (answer["state"], answer["exit_code"]) == ("passed", 0)
    assert answer["log"] == {"bytes": len(b"1 passed\n"), "kept": "nowhere"}
    assert any(line.startswith("runner.ci finalize_cut") for line in world.logs)
    (at,) = deleted
    assert at <= HUB.finalize + 10
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def slow_disk(vms: WorkVms, host: Host, waits: list[float], *, ends: bool) -> None:
    """A guest that never answers for its disk record: with `ends` the call ends after the time it was given (`waits`),
    else it hangs on while the host's time goes on in small steps, so the bound's look at the clock comes on time."""
    vms.deps.reports_job_disk = lambda: True
    original = vms.deps.shell_for

    def shell_for(vm: Any) -> Any:
        call = original(vm)

        async def slow(argv: Any, **kwargs: Any) -> ShellResult:
            if len(argv) > 3 and argv[3] == "disk":
                waits.append(kwargs["timeout"])
                while not ends:
                    await host.sleep(0.1)
                await host.sleep(kwargs["timeout"])
                raise TimeoutError
            return await call(argv, **kwargs)

        return slow

    vms.deps.shell_for = shell_for


@pytest.mark.parametrize("ends", [True, False], ids=["times-out", "hangs"])
@pytest.mark.parametrize("ci", [False, True], ids=["test-run", "ci-check"])
def test_a_disk_record_that_never_arrives_costs_neither_the_result_nor_the_vm_its_end(
    world: World, tmp_path: Path, ci: bool, ends: bool
) -> None:
    """The disk record is waited for only within the finalization of the lifetime (JOB-DISK): when its call ends the
    timeline arrives without it, and a call that hangs is cut there; the VM goes on time and the result stays."""
    policy = Policy(limit=180, finalize=8, teardown=60)
    world.scripts["pytest -q"] = (b"1 passed\n", "exited", 0)
    world.timelines["*"] = TIMELINE
    world.reported = []
    waits: list[float] = []
    if ci:
        result, deleted = run_check(
            world, tmp_path, policy, prepare=lambda vms, host: slow_disk(vms, host, waits, ends=ends)
        )
    else:
        host = Host(world)
        deleted = deletions(world, host)

        async def body(vms: WorkVms) -> dict[str, Any]:
            slow_disk(vms, host, waits, ends=ends)
            return await bound(vms, host, policy).execute(ctx({"kind": "unit", "command": "pytest -q"}))

        result = world.run(body)
    assert (result["state"], result["exit_code"]) == ("passed", 0)
    (wait,) = waits
    assert 0 < wait <= policy.finalize - jobmemory.DISK_MARGIN
    assert ["disk" in item for item in world.reported] == ([False] if ends else [])
    assert any("finalize_cut" in line for line in world.logs) is not ends
    (at,) = deleted
    assert at <= policy.finalize + 10
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def test_a_timeline_handed_over_beside_the_result_files_is_not_logged_as_cut(world: World) -> None:
    """The result files used up the finalization, but the timeline ended before: nothing of it was cut."""
    host = Host(world)
    host.now = 100.0

    async def body(vms: WorkVms) -> None:
        async def handed_over() -> bool:
            return True

        step = asyncio.create_task(handed_over())
        await step
        run: Any = SimpleNamespace(run_id="tr-0123456789ab")
        await bound(vms, host, SHORT)._handed_over(run, [step], 100.0)

    world.run(body)
    assert [line for line in world.logs if "finalize_cut" in line] == []


def test_a_ci_check_whose_deletion_fails_is_reported_and_swept(world: World, tmp_path: Path) -> None:
    """Lima refuses the deletion: the check logs `runner.alert run_vm_cleanup_pending` with its check ID, the row stays
    `deleting`, and the sweep deletes it once Lima answers."""
    world.scripts["pytest -q"] = (b"1 passed\n", "exited", 0)
    world.fail.add("delete")
    rows: list[list[dict[str, Any]]] = []

    async def sweep(vms: WorkVms) -> None:
        rows.append(vm_rows(world))
        world.fail.discard("delete")
        await vms.sweep()
        rows.append(vm_rows(world))

    answer, _ = run_check(world, tmp_path, HUB, after=sweep)
    assert answer["state"] == "passed"
    assert any(line.startswith("runner.alert run_vm_cleanup_pending check_id=") for line in world.logs)
    assert [[row["state"] for row in found] for found in rows] == [["deleting"], ["deleted"]]


def test_a_build_cut_while_its_image_is_copied_ends_without_an_archive(world: World, tmp_path: Path) -> None:
    """The build passed, but the copy of its image out of the VM hangs: the host cuts it at `work_until`, the build
    ends `timed_out` with the reason `lifetime`, leaves no archive and its VM goes."""
    world.scripts[build_command(SHA)] = (b"built\n", "exited", 0)
    world.built = b"image"

    def hanging_copy(_vms: WorkVms, host: Host) -> None:
        async def copy() -> None:
            while True:
                await host.sleep(5)

        world.on_copy = copy

    answer, _ = run_check(world, tmp_path, SHORT, prepare=hanging_copy, build=True)
    assert (answer["state"], answer["reason"], answer["image"]) == ("timed_out", "lifetime", None)
    assert any(line.startswith("runner.ci lifetime_reached") for line in world.logs)
    assert list((tmp_path / "images").iterdir()) == []
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]
