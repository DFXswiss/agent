"""HOT-42: work VM starts on a busy device - a stopped VM whose start failed for a transient reason keeps its disk, a
failed start names its reason, and every failed start is counted for the alert."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.vm.lima import START_ATTEMPTS, LimaError
from agent_runner.workvm import records
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import NOT_STARTED, RESUME_KEEPS, START_KEPT, WorkVms, not_started

from .kit import World, session

SLOW = 'level=fatal msg="hostagent (\\"/var/lima/wvm/ha.pid\\") did not start up in 5s"'


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def states(world: World) -> list[str]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        return [str(row[0]) for row in conn.execute("SELECT state FROM runner.workvm ORDER BY created_at, id")]


def test_a_stopped_vm_whose_start_failed_under_load_keeps_its_disk(world: World) -> None:
    async def body(vms: WorkVms) -> list[Any]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="session_paused")
        world.fail |= {"start", "stop"}  # the stop of the failed start fails as well: it is kept all the same
        world.lima_stderr = SLOW
        messages = []
        for _ in range(RESUME_KEEPS):
            with pytest.raises(OperationFailed) as kept:
                await vms._resume(vm)
            messages.append((kept.value.code, kept.value.retryable, kept.value.message))
            assert states(world) == ["stopped"]
        world.fail.discard("stop")
        with pytest.raises(OperationFailed) as held:  # one failure too many: it may hold unsaved work, so it stays
            await vms._resume(vm)
        assert (held.value.code, held.value.message, states(world)) == ("workvm_unavailable", START_KEPT, ["stopped"])
        vms.nothing_unsaved.add(vm.id)
        gone = await vms._resume(vm)  # with nothing unsaved it is deleted like any failed start
        return [messages, gone, vms.start_times.failures]

    messages, gone, failures = world.run(body)
    code, retryable, message = messages[0]
    assert (code, retryable) == ("upstream_error", True)
    assert "did not come up in time" in message
    assert "(1 attempt)" in message  # the kit's Lima fails at once; the real `Lima.start` tries 3 times first
    assert "/var/lima" not in message  # Lima's own text (paths of the device) never reaches the session
    assert gone is None
    assert states(world) == ["deleted"]
    assert failures == RESUME_KEEPS + 2
    kept = [line for line in world.logs if "resume_kept" in line and "reason=" in line]
    assert len(kept) == RESUME_KEEPS
    assert "reason=hostagent_slow failures=1" in kept[0]
    assert any("resume_failed" in line and "reason=hostagent_slow attempts=1" in line for line in world.logs)


def test_a_kept_vm_starts_again_once_the_device_is_calm(world: World) -> None:
    async def body(vms: WorkVms) -> Any:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="session_paused")
        world.fail.add("start")
        world.lima_stderr = SLOW
        with pytest.raises(OperationFailed):
            await vms._resume(vm)
        world.fail.discard("start")
        running = await vms._resume(vm)
        return running, dict(vms.resume_failures)

    running, failures = world.run(body)
    assert running.state == "running"
    assert failures == {}


def test_a_new_vm_that_did_not_start_names_the_reason(world: World) -> None:
    world.fail.add("start")
    world.lima_stderr = SLOW

    async def body(vms: WorkVms) -> Any:
        with pytest.raises(OperationFailed) as failed:
            await vms.request(session(), {"cpus": 4})
        return failed.value.message, vms.start_times.failures

    message, failures = world.run(body)
    assert message.startswith("The work VM did not start: the host process of the VM did not come up in time")
    assert failures == 1


def test_a_failure_without_a_known_reason_keeps_the_plain_sentence() -> None:
    assert not_started(WorkVmError("ready_timeout")) == NOT_STARTED


def test_the_sentence_names_the_attempts_of_lima() -> None:
    """The real `Lima.start` tries a host agent failure `START_ATTEMPTS` times before it gives up."""
    error = LimaError("lima_failed", "start", detail=SLOW)
    error.attempts = START_ATTEMPTS
    assert f"({START_ATTEMPTS} attempts)" in not_started(error)
