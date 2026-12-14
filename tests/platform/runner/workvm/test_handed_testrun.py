"""A `test.run` handed to this device (ADR-631 section 8): it runs on the copy of the workspace the session's device
exported, with the same files, contents and execute bits as a local run of that workspace. The hub's download of the
copy stands in for `handover.runs.fetch_export` (its sealing, upload and verified download are tested in
`tests/platform/runner/contexts/test_handover.py`)."""

from __future__ import annotations

import asyncio
import io
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import sealfile
from agent_runner.contexts import env as contexts_env
from agent_runner.handover import runs as handed_runs
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.workvm import testrun
from agent_runner.workvm.manager import CallFailed, WorkVms

from .kit import World, session
from .test_testrun import ACTOR, OP, OP_B, ctx, events, runs_for, vm_rows, world

__all__ = ["world"]
PARAMS = {"cpus": 4, "kind": "unit", "command": "pytest -q", "cwd": "/workspace/repos/o/r"}
PASSED = b"collected 1 item\n.\n==== 1 passed in 0.10s ====\n"


def members(data: bytes) -> list[tuple[str, int, bytes]]:
    """`(name, mode, content)` of every file of an archive applied in the VM."""
    found = []
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            reader = archive.extractfile(member)
            found.append((member.name, member.mode, b"" if reader is None else reader.read()))
    return sorted(found)


def handed_ctx(object_id: str = "01930050-0000-7000-8000-000000000050", operation: str = OP_B) -> OperationContext:
    op: Any = SimpleNamespace(id=operation, actor_id=ACTOR, checked={"handed_in": {"object_id": object_id}})
    return OperationContext(
        context=SimpleNamespace(), operation=op, session=session(), params={}, data={}, attempt=1, env="env"
    )


def test_a_handed_run_runs_on_the_same_files_and_modes_as_a_local_run(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.scripts["pytest -q"] = (PASSED, "exited", 0)
    world.workspace["repos/o/r/run.sh"] = b"#!/bin/sh\necho run\n"
    world.executable = {"repos/o/r/run.sh"}
    copy = tmp_path / "copy.tar"
    fetched: list[str] = []

    async def fetch_export(_contexts: Any, owner: Any, object_id: str, exported: Path) -> dict[str, Any]:
        fetched.append(f"{owner.session_id}/{object_id}")
        sealfile.write_bytes(exported, copy.read_bytes())  # sealed in the task's scratch, as the real download
        return dict(PARAMS)

    monkeypatch.setattr(handed_runs, "fetch_export", fetch_export)
    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: object())

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        runs = runs_for(vms)
        local = await runs.execute(ctx(dict(PARAMS)))
        await runs.export("env", session(), copy)  # what the session's device packs (`handover.runs.copy_for`)
        handed = await runs.execute(handed_ctx())
        return local, handed

    local, handed = world.run(body)
    assert (local["state"], handed["state"]) == ("passed", "passed")
    [(local_root, local_tar), (handed_root, handed_tar)] = world.helper.applied
    assert local_root == handed_root
    assert members(local_tar) == members(handed_tar)  # the same files, contents and modes
    modes = {name: mode for name, mode, _data in members(handed_tar)}
    assert modes["repos/o/r/run.sh"] & 0o111
    assert not modes["repos/o/r/test_calc.py"] & 0o111
    assert fetched == [f"{session().id}/01930050-0000-7000-8000-000000000050"]


def test_the_end_of_one_handed_operation_ends_only_its_run(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two handed runs of one session run on this device (both under the source session's ID). The hub or the
    session's device ends the operation of one - this device then finds `cancel: operation_ended` for that operation
    (`handover.runs.cancel`): only that run ends `cancelled`, the other keeps running. The session's end then ends
    the other one (`session_ended`)."""
    commands = {f"0193005{n}-0000-7000-8000-000000000050": f"forever {n}" for n in range(2)}
    for command in commands.values():
        world.scripts[command] = (b"still running\n", "running", None)
    copy = tmp_path / "copy.tar"

    async def fetch_export(_contexts: Any, _owner: Any, object_id: str, exported: Path) -> dict[str, Any]:
        sealfile.write_bytes(exported, copy.read_bytes())  # sealed in the task's scratch, as the real download
        return {**PARAMS, "command": commands[object_id]}

    monkeypatch.setattr(handed_runs, "fetch_export", fetch_export)
    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: object())
    operations = [f"0193000a-0000-7000-8000-00000000006{n}" for n in range(2)]

    async def body(vms: WorkVms) -> list[tuple[dict[str, Any], list[bool]]]:
        runs = runs_for(vms)
        await runs.export("env", session(), copy)
        started = []
        for object_id, operation in zip(commands, operations, strict=True):
            # one after the other: the fake clock would end the second start's queue wait during the first boot
            started.append(asyncio.ensure_future(runs.execute(handed_ctx(object_id, operation))))
            while sum(body.get("state") == "running" for body in events(world)) < len(started):
                await asyncio.sleep(0)
        assert runs.cancel(reason="operation_ended", operation_id="0193000a-0000-7000-8000-0000000000ff") == []
        found = []
        for index, (operation, by_session) in enumerate(zip(operations, (False, True), strict=True)):
            if by_session:
                assert len(runs.cancel(reason="session_ended", session_id=session().id)) == 1
            else:
                assert len(runs.cancel(reason="operation_ended", operation_id=operation)) == 1
            result = await started[index]
            await asyncio.sleep(0.05)
            found.append((result, [task.done() for task in started]))
        return found

    found = world.run(body)
    assert [(result["state"], result["reason"]) for result, _done in found] == [("cancelled", "cancelled")] * 2
    assert [done for _result, done in found] == [[True, False], [True, True]]  # the other ran on after the first end
    assert sorted(str(row["delete_reason"]) for row in vm_rows(world)) == ["run_ended", "session_ended"]


def test_a_run_two_operations_joined_ends_once_both_are_ended(world: World) -> None:
    """Two identical handed runs of one session join one run: the end of one operation leaves it running for the
    other; it ends once both are ended."""
    world.scripts["forever"] = (b"", "running", None)

    async def body(vms: WorkVms) -> tuple[list[str], bool, list[str], dict[str, Any], dict[str, Any]]:
        runs = runs_for(vms)
        first = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"}, OP)))
        while not runs.active:
            await asyncio.sleep(0)
        second = asyncio.ensure_future(runs.execute(ctx({"cpus": 4, "kind": "unit", "command": "forever"}, OP_B)))
        [active] = runs.active.values()
        while len(active.operations) < 2:
            await asyncio.sleep(0)
        alone = runs.cancel(reason="operation_ended", operation_id=OP)
        await asyncio.sleep(0.05)
        running = not first.done() and not second.done()
        both = runs.cancel(reason="operation_ended", operation_id=OP_B)
        return alone, running, both, await first, await second

    alone, running, both, first, second = world.run(body)
    assert (alone, running) == ([], True)
    assert both == [first["run_id"]]
    assert first == second
    assert (first["state"], first["reason"]) == ("cancelled", "cancelled")


def test_a_handed_run_without_context_objects_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: None)

    async def body(vms: WorkVms) -> str:
        with pytest.raises(OperationFailed) as refused:
            await runs_for(vms).execute(handed_ctx())
        return refused.value.code

    assert world.run(body) == "workvm_unavailable"


def test_the_size_and_memory_a_handover_books(world: World) -> None:
    async def body(vms: WorkVms) -> list[int]:
        return [runs_for(vms).memory_mib(cpus) for cpus in (1, 4, 12)]

    assert world.run(body) == [2048, 8192, 24576]  # twice the cores in GiB


def test_a_handover_chooses_the_size_a_local_run_chooses(world: World, tmp_path: Path) -> None:
    """`choose` (what `handover.runs` books a target with) is the run's own size choice (ADR-390) on the same copy."""
    world.workspace["repos/o/r/run.sh"] = b"#!/bin/sh\n# agent-resources: cpus=8 memory=16GiB\npytest -q\n"
    copy = tmp_path / "copy.tar"

    async def body(vms: WorkVms) -> list[tuple[Any, Any]]:
        runs = runs_for(vms)
        await runs.export("env", session(), copy)
        found = []
        declared = {key: value for key, value in PARAMS.items() if key != "cpus"} | {"command": "bash run.sh"}
        for params, cpus in (
            (dict(PARAMS), 4),
            (declared, None),
            ({**declared, "cpus": 4}, 4),
        ):
            found.append((await runs.choose(copy, params), await runs._choice(copy, params, cpus)))
        return found

    found = world.run(body)
    assert all(chosen == expected for chosen, expected in found)
    assert found[0][0].cpus == 4
    assert (found[1][0].cpus, found[1][0].reason) == (8, "declared")
    assert (found[2][0].cpus, found[2][0].reason) == (8, "declared")  # the larger of both: the declaration's


def test_the_copy_names_the_hubs_rule_and_an_older_guest_fails_it(world: World, tmp_path: Path) -> None:
    """ADR-072 addendum 2026-12-12: the copy goes into the hub's storage, so its export names the hub's rule
    (`exclude`); a guest that does not know it refuses the field, and the export is not repeated without it."""
    from agent_runner.guestlink.errors import GuestRefused  # noqa: PLC0415

    rule = {"download_dir": ".browser/downloads"}

    async def body(vms: WorkVms) -> str:
        runs = runs_for(vms)
        await runs.export("env", session(), tmp_path / "copy.tar", exclude=rule)
        world.old_guest = GuestRefused("files_export", 400, "request_invalid")
        with pytest.raises(OperationFailed) as failed:
            await runs.export("env", session(), tmp_path / "again.tar", exclude=rule)
        return failed.value.code

    assert world.run(body) == "upstream_error"
    assert world.excludes == [rule, rule]  # never asked again without the rule


def test_an_export_that_fails_fails_the_copy(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(*_args: Any, **_rule: Any) -> None:
        raise CallFailed("workvm_unavailable", "The guest did not answer.")

    monkeypatch.setattr(testrun, "export_workspace", refused)

    async def body(vms: WorkVms) -> str:
        with pytest.raises(OperationFailed) as failed:
            await runs_for(vms).export("env", session(), Path("/nonexistent/export.tar"))
        return failed.value.code

    assert world.run(body) == "upstream_error"
