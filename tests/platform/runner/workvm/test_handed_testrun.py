"""A `test.run` handed to this device (ADR-631 section 8): it runs on the copy of the workspace the session's device
exported, with the same files, contents and execute bits as a local run of that workspace. The hub's download of the
copy stands in for `handover.runs.fetch_export` (its sealing, upload and verified download are tested in
`tests/platform/runner/contexts/test_handover.py`)."""

from __future__ import annotations

import io
import shutil
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.contexts import env as contexts_env
from agent_runner.handover import runs as handed_runs
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.workvm import testrun
from agent_runner.workvm.manager import CallFailed, WorkVms

from .kit import World, session
from .test_testrun import ACTOR, OP_B, ctx, runs_for, world

__all__ = ["world"]
PARAMS = {"kind": "unit", "command": "pytest -q", "cwd": "/workspace/repos/o/r"}
PASSED = b"collected 1 item\n.\n==== 1 passed in 0.10s ====\n"


def members(data: bytes) -> list[tuple[str, int, bytes]]:
    """`(name, mode, content)` of every file of an archive applied in the VM."""
    found = []
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            reader = archive.extractfile(member)
            found.append((member.name, member.mode, b"" if reader is None else reader.read()))
    return sorted(found)


def handed_ctx(object_id: str = "01930050-0000-7000-8000-000000000050") -> OperationContext:
    op: Any = SimpleNamespace(id=OP_B, actor_id=ACTOR, checked={"handed_in": {"object_id": object_id}})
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
        shutil.copyfile(copy, exported)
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


def test_a_handed_run_without_context_objects_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: None)

    async def body(vms: WorkVms) -> str:
        with pytest.raises(OperationFailed) as refused:
            await runs_for(vms).execute(handed_ctx())
        return refused.value.code

    assert world.run(body) == "workvm_unavailable"


def test_the_size_and_memory_a_handover_books(world: World) -> None:
    async def body(vms: WorkVms) -> int:
        return runs_for(vms).memory_mib("standard")

    assert world.run(body) > 0


def test_a_handover_chooses_the_size_a_local_run_chooses(world: World, tmp_path: Path) -> None:
    """`choose` (what `handover.runs` books a target with) is the run's own size choice (ADR-390) on the same copy."""
    world.workspace["repos/o/r/run.sh"] = b"#!/bin/sh\n# agent-resources: cpus=8 memory=16GiB\npytest -q\n"
    copy = tmp_path / "copy.tar"

    async def body(vms: WorkVms) -> list[tuple[Any, Any]]:
        runs = runs_for(vms)
        await runs.export("env", session(), copy)
        found = []
        for params, size in (
            (dict(PARAMS), "standard"),
            ({**PARAMS, "command": "bash run.sh"}, "standard"),
            ({**PARAMS, "command": "bash run.sh", "size": "standard"}, "standard"),
        ):
            found.append((await runs.choose(copy, params, size), await runs._choice(copy, params, size)))
        return found

    found = world.run(body)
    assert all(chosen == expected for chosen, expected in found)
    assert found[0][0].size == "standard"
    assert found[1][0].size != "standard"  # the declaration enlarged it


def test_an_export_that_fails_fails_the_copy(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(*_args: Any) -> None:
        raise CallFailed("workvm_unavailable", "The guest did not answer.")

    monkeypatch.setattr(testrun, "export_workspace", refused)

    async def body(vms: WorkVms) -> str:
        with pytest.raises(OperationFailed) as failed:
            await runs_for(vms).export("env", session(), Path("/nonexistent/export.tar"))
        return failed.value.code

    assert world.run(body) == "upstream_error"
