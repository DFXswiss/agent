"""The result files of test runs (ADR-2488, `agent_runner.workvm.resultfiles`, `testrun`).

`RealHelper` stands in for the VMs of the fake Lima with the real `workvm-job` of the work image: each VM is a directory
of its own, the workspace is applied and the files are collected by the helper's own code, and a command runs in bash.
So the coverage of two real runs is combined by a third real one. The store is real PostgreSQL; the sealing is real."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, BinaryIO

import psycopg
import pytest

from agent_runner import sealfile
from agent_runner.crypto import ids
from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.subagents import guest_features
from agent_runner.subagents.guest_features import RUN_FILES
from agent_runner.workvm import jobs, resultfiles, runkeep, sync
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.lifetime import Policy as Life
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.resultfiles import Ask, Kept, Policy, PolicyMissing
from agent_runner.workvm.testrun import Run, Store
from agent_runner.workvm.testrun import TestRuns as Runs
from tests.platform.images.test_workvm_job import load_helper

from .kit import VM_ID, FakeHelper, Job, World, pack_tar, session
from .test_lifetime import guest
from .test_testrun_restart import operation

ACTOR = "0193000a-0000-7000-8000-0000000000e3"
OTHER_TASK = "0193000a-0000-7000-8000-0000000000d7"
OTHER_SESSION = "0193000a-0000-7000-8000-0000000000d8"
HUB = Policy(
    max_files=20, max_bytes=1024 * 1024, task_bytes=4 * 1024 * 1024, device_bytes=8 * 1024 * 1024, keep_seconds=3600
)
ASK = Ask(("out", "report.xml"), 20, 1024)
COVERAGE = f"{shlex.quote(sys.executable)} -m coverage"
WORKSPACE = {
    "calc.py": b"def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
    "part_a.py": b"from calc import add\n\nassert add(1, 2) == 3\n",
    "part_b.py": b"from calc import sub\n\nassert sub(3, 2) == 1\n",
    ".coveragerc": b"[run]\nrelative_files = True\ninclude = calc.py\n",
    ".gitignore": b"parts/\n",
}
COMBINE = (
    f"{COVERAGE} combine --keep .test-runs/tr-*/parts/.coverage.*"
    f" && {COVERAGE} report --include=calc.py --fail-under=100"
)


def part(name: str) -> str:
    return f"mkdir -p parts && {COVERAGE} run --data-file=parts/.coverage.{name} part_{name}.py"


class RealHelper(FakeHelper):
    """The job helper of the work image over a directory per VM (module docstring)."""

    def __init__(self, world: World, root: Path) -> None:
        super().__init__(world)
        self.root = root
        self.helper = load_helper()
        self.collected = 0

    async def __call__(
        self,
        vm: WorkVm,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        command = argv[3] if list(argv[:3]) == ["sudo", "-n", jobs.HELPER] else ""
        place = self.root / vm.id
        place.mkdir(parents=True, exist_ok=True)
        self.helper.WORKSPACE = str(place)
        if command == "apply":
            assert isinstance(stdin, Path)
            self.helper.apply(argv[4], io.BytesIO(sealfile.read_bytes(stdin)), io.StringIO())
        if command == "collect" and command not in self.world.helper_fail:
            assert isinstance(stdin, bytes)
            assert isinstance(out, Path)
            self.collected += 1
            packed = io.BytesIO()
            try:
                self.helper.collect(json.loads(stdin), int(argv[4]), int(argv[5]), packed)
            except self.helper.TooLarge:
                return ShellResult(self.helper.TOO_LARGE_EXIT, b"", False)
            assert len(packed.getvalue()) <= limit
            sealfile.write_bytes(out, packed.getvalue())
            return ShellResult(0, b"", False)
        answer = await super().__call__(vm, argv, stdin=stdin, timeout=timeout, limit=limit, out=out)
        if command == "start":
            job: Job = self.jobs[argv[4]]
            if job.command not in self.world.scripts:
                env = {key: value for key, value in os.environ.items() if not key.startswith("COVERAGE")}
                done = subprocess.run(
                    ["/bin/bash", "-c", job.command], cwd=place, env=env, capture_output=True, check=False
                )
                job.output, job.state, job.exit_code = done.stdout + done.stderr, "exited", done.returncode
        return answer


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    home = tmp_path / "home" / "tmp"
    home.mkdir(parents=True)
    created = World(dsn=runner_dsn, tmp=home)
    created.workspace = dict(WORKSPACE)
    created.helper = RealHelper(created, tmp_path / "vms")

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def kept(vms: WorkVms, tmp: Path, policy: Callable[[], Policy | None] = lambda: HUB) -> Kept:
    return Kept(resultfiles.directory(tmp), vms.deps.db, vms.deps.now, vms.deps.log, policy)


def runs_for(world: World, vms: WorkVms, policy: Callable[[], Policy | None] = lambda: HUB) -> Runs:
    return Runs(
        workvms=vms,
        store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
        poll_seconds=0.0,
        files=kept(vms, world.tmp, policy),
    )


def ctx(command: str, local: Any = None, **params: Any) -> OperationContext:
    op: Any = SimpleNamespace(id=ids.uuid7(), actor_id=ACTOR)
    return OperationContext(
        context=None,
        operation=op,
        session=local or session(vm_id=VM_ID),
        params={"cpus": 4, "kind": "unit", "command": command, **params},
        data={},
        attempt=1,
        env="env",
    )


def play(
    world: World,
    body: Callable[[Runs], Any],
    *,
    policy: Callable[[], Policy | None] = lambda: HUB,
    changes: Sequence[str] = (RUN_FILES.name,),
) -> Any:
    async def main(vms: WorkVms) -> Any:
        await guest(vms, list(changes))
        return await body(runs_for(world, vms, policy))

    return world.run(main)


def archives(world: World) -> list[Path]:
    return sorted(resultfiles.directory(world.tmp).glob("*.tar"))


def rows(world: World) -> list[str]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        return [
            str(row[0]) for row in conn.execute("SELECT run_id FROM runner.test_run_files ORDER BY kept_at, run_id")
        ]


# -- the real case: the coverage of two parts, combined by a third run -------------------------------------------------


def test_the_coverage_of_two_runs_is_combined_by_a_third(world: World) -> None:
    async def body(runs: Runs) -> list[dict[str, Any]]:
        first = await runs.execute(ctx(part("a"), files=["parts/"]))
        second = await runs.execute(ctx(part("b"), files=["parts/.coverage.b"]))
        alone = await runs.execute(ctx(COMBINE, files_from=[first["run_id"]]))
        both = await runs.execute(ctx(COMBINE, files_from=[first["run_id"], second["run_id"]], files=["parts"]))
        return [first, second, alone, both]

    first, second, alone, both = play(world, body)
    assert (first["state"], second["state"]) == ("passed", "passed"), first["tail"] + second["tail"]
    for result, name in ((first, "parts/.coverage.a"), (second, "parts/.coverage.b")):  # git-ignored and taken
        (entry,) = result["files"]["entries"]
        assert entry["path"] == name
        assert len(entry["sha256"]) == 64
        assert result["files"] == {
            "count": 1,
            "bytes": entry["bytes"],
            "entries": [entry],
            "missing": [],
            "missing_count": 0,
            "reason": None,
            "kept_until": result["files"]["kept_until"],
        }
        assert result["files"]["kept_until"] is not None
    assert (alone["state"], alone["exit_code"]) == ("failed", 2), alone["tail"]  # half of calc.py is not covered
    assert (both["state"], both["exit_code"]) == ("passed", 0), both["tail"]
    assert "100%" in both["tail"]
    assert "files" not in alone
    assert [item["run_id"] for item in both["files_from"]] == [first["run_id"], second["run_id"]]
    assert all(item["present"] and item["count"] == 1 for item in both["files_from"])
    # the third run named files that it did not write: missing, never passed over
    assert (both["files"]["count"], both["files"]["missing"]) == (0, ["parts"])
    # nothing of a file or its path reaches the hub's event
    events = json.dumps([event for _identity, kind, event in world.events if kind == "test.run"])
    assert ".coverage" not in events
    assert "files" not in events


def test_a_combining_run_sees_every_part_that_is_absent(world: World) -> None:
    show = "cat .test-runs/runs.json"
    unknown = "tr-0123456789ab"

    async def body(runs: Runs) -> tuple[dict[str, Any], ...]:
        red = await runs.execute(ctx("echo red > red.txt; exit 7", files=["red.txt", "gone.txt"]))
        plain = await runs.execute(ctx("true"))  # named no files: nothing is kept of it
        named = [red["run_id"], plain["run_id"], unknown]
        return red, plain, await runs.execute(ctx(show, files_from=named))

    red, plain, last = play(world, body)
    assert (red["state"], red["exit_code"]) == ("failed", 7)  # a red run hands its files over too
    assert ([entry["path"] for entry in red["files"]["entries"]], red["files"]["missing"]) == (
        ["red.txt"],
        ["gone.txt"],
    )
    listed = json.loads(last["tail"])["runs"]
    assert [(run["run_id"], run["present"]) for run in listed] == [
        (red["run_id"], True),
        (plain["run_id"], False),
        (unknown, False),
    ]
    assert (listed[0]["state"], listed[0]["exit_code"], listed[0]["missing"]) == ("failed", 7, ["gone.txt"])
    assert [(item["present"], item["count"], item["missing_count"]) for item in last["files_from"]] == [
        (True, 1, 1),
        (False, 0, 0),
        (False, 0, 0),
    ]


def test_an_old_copy_in_the_workspace_never_passes_for_a_result(world: World) -> None:
    world.workspace[".test-runs/tr-0123456789ab/old.txt"] = b"old"

    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx("find .test-runs -type f", files_from=["tr-0123456789ab"]))

    assert play(world, body)["tail"].split() == [".test-runs/runs.json"]


def test_another_task_gets_nothing(world: World) -> None:
    async def body(runs: Runs) -> Any:
        made = await runs.execute(ctx("echo x > x.txt", files=["x.txt"]))
        stranger = session(OTHER_SESSION, task_id=OTHER_TASK, vm_id=VM_ID)
        return await runs.execute(ctx("ls -A .test-runs", stranger, files_from=[made["run_id"]]))

    result = play(world, body)
    assert result["tail"].split() == ["runs.json"]
    assert result["files_from"][0]["present"] is False


def test_links_leave_nothing_of_the_vm_outside_the_workspace(world: World, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key").write_text("secret")
    command = (
        f"mkdir out && echo ok > out/ok && ln -s {secret}/key out/key && ln -s {secret} out/dir && ln -s {secret} top"
    )

    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx(command, files=["out", "top/key", "top"]))

    files = play(world, body)["files"]
    assert [entry["path"] for entry in files["entries"]] == ["out/ok"]
    assert sorted(files["missing"]) == ["out/dir", "out/key", "top", "top/key"]


def test_a_file_whose_name_cannot_be_taken_is_missing_and_never_dropped(world: World) -> None:
    command = "mkdir out && echo 1 > out/ok && echo 2 > 'out/a\\b' && echo 3 > $'out/new\\nline'"

    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx(command, files=["out"]))

    files = play(world, body)["files"]
    assert [entry["path"] for entry in files["entries"]] == ["out/ok"]
    assert files["missing"] == ["out/a%5Cb", "out/new%0Aline"]


# -- limits, refusals and failures -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "policy",
    [Policy(1, 1024, 4096 * 1024, 4096 * 1024, 60), Policy(20, 3, 4096 * 1024, 4096 * 1024, 60)],
    ids=["files", "bytes"],
)
def test_beyond_a_limit_no_file_is_taken_and_the_run_says_so(world: World, policy: Policy) -> None:
    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx("echo 1 > 1.txt; echo 2 > 2.txt", files=["1.txt", "2.txt"]))

    result = play(world, body, policy=lambda: policy)
    assert result["state"] == "passed"
    files = result["files"]
    assert (files["count"], files["reason"], files["missing"]) == (0, "limit", ["1.txt", "2.txt"])
    assert files["kept_until"] is not None  # the later run reads why


@pytest.mark.parametrize(("task", "device", "reason"), [(60, 600, "task_limit"), (600, 60, "not_kept")])
def test_a_task_or_a_device_beyond_its_bytes_keeps_the_reason_only(
    world: World, task: int, device: int, reason: str
) -> None:
    small = Policy(20, 1024 * 1024, task * 1024, device * 1024, 3600)

    async def body(runs: Runs) -> Any:
        fill = "head -c 40000 /dev/zero > big"
        first = await runs.execute(ctx(fill, files=["big"]))
        second = await runs.execute(ctx(fill + "; true", files=["big"]))
        return first, second, await runs.execute(ctx("true", files_from=[second["run_id"]]))

    first, second, last = play(world, body, policy=lambda: small)
    assert first["files"]["reason"] is None
    assert (second["files"]["count"], second["files"]["reason"]) == (0, reason)
    assert (last["files_from"][0]["present"], last["files_from"][0]["reason"]) == (True, reason)


@pytest.mark.parametrize("result_kept", [False, True])
def test_a_runner_cut_off_after_the_files_were_kept_leaves_them_to_the_next_one(
    world: World, result_kept: bool
) -> None:
    """The next runner answers with the kept archive: a second one of the same run would replace and then lose it."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        await guest(vms, [RUN_FILES.name])
        folder = runkeep.Folder(directory=resultfiles.directory(world.tmp), log=world.logs.append)
        old, new = runs_for(world, vms), runs_for(world, vms)
        old.keep = new.keep = folder
        await old.reconcile()

        async def dies(run: Run, _state: str, **_: Any) -> None:
            if result_kept:
                await folder.put(runkeep.RESULT, run.identity.task_id, run.operation_id, run.result)
            raise RuntimeError("the runner is gone")

        old._end = dies  # type: ignore[method-assign, assignment]
        asked = ctx("echo kept > out", files=["out"])
        operation(world, asked.operation.id)
        with pytest.raises(RuntimeError, match="the runner is gone"):
            await old.execute(asked)
        assert await new.reconcile() == 1
        first = await new.execute(replace(asked, resumed=True))
        return first, await new.execute(ctx("cat .test-runs/tr-*/out", files_from=[first["run_id"]]))

    first, later = world.run(body)
    assert (first["state"], first["files"]["count"], first["files"]["reason"]) == ("passed", 1, None)
    assert rows(world) == [first["run_id"]]
    assert len(archives(world)) == 1
    assert (later["state"], later["tail"], later["files_from"][0]["present"]) == ("passed", "kept\n", True)
    assert len(world.started) == 2


@pytest.mark.parametrize("vm_left", [True, False])
@pytest.mark.parametrize("bound", [True, False])
def test_a_runner_cut_off_before_the_vm_went_leaves_the_files_to_the_next_one(
    world: World, vm_left: bool, bound: bool
) -> None:
    """The scratch directory with the fetched files goes with the restart; the VM still has them while it runs."""
    if bound:
        real = world.deps

        def deps(db: Any) -> Any:
            found = real(db)
            found.run_lifetime = lambda: Life(5400, 60, 60)
            return found

        world.deps = deps  # type: ignore[method-assign]

    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms, [RUN_FILES.name])
        folder = runkeep.Folder(directory=resultfiles.directory(world.tmp), log=world.logs.append)
        old, new = runs_for(world, vms), runs_for(world, vms)
        old.keep = new.keep = folder
        await old.reconcile()
        delete = vms.delete

        async def dies(*_args: Any, **_kwargs: Any) -> bool:
            raise RuntimeError("the runner is gone")

        vms.delete = dies  # type: ignore[method-assign]
        asked = ctx("echo kept > out", files=["out"])
        operation(world, asked.operation.id)
        with pytest.raises(RuntimeError, match="the runner is gone"):
            await old.execute(asked)
        vms.delete = delete  # type: ignore[method-assign]
        if not vm_left:
            world.instances.clear()
        assert await new.reconcile() == 1
        return await new.execute(replace(asked, resumed=True))

    result = world.run(body)
    assert (result["state"], len(world.started)) == ("passed", 1)
    assert (result["files"]["count"], result["files"]["reason"]) == ((1, None) if vm_left else (0, "not_collected"))


def test_the_parts_that_wait_for_another_device_count_for_this_one(world: World) -> None:
    folder = resultfiles.directory(world.tmp)
    folder.mkdir()
    (folder / "placement.task.parts").write_bytes(bytes(HUB.device_bytes))

    async def body(runs: Runs) -> Any:
        full = await runs.execute(ctx("echo x > x", files=["x"]))
        (folder / "placement.task.parts").unlink()
        return full, await runs.execute(ctx("echo x > x; true", files=["x"]))

    full, fits = play(world, body)
    assert (full["files"]["count"], full["files"]["reason"]) == (0, "not_kept")
    assert (fits["files"]["count"], fits["files"]["reason"]) == (1, None)


@pytest.mark.parametrize("params", [{"files": ["x"]}, {"files_from": ["tr-0123456789ab"]}])
def test_no_run_with_files_starts_while_the_hub_names_no_or_no_readable_policy(
    world: World, params: dict[str, Any]
) -> None:
    def broken() -> Policy | None:
        raise PolicyMissing("x")

    for policy, code in ((lambda: None, "params_invalid"), (broken, "workvm_unavailable")):

        async def body(runs: Runs) -> Any:
            with pytest.raises(OperationFailed) as refused:
                await runs.execute(ctx("true", **params))
            return refused.value

        assert play_again(world, body, policy).code == code
    assert world.started == []
    assert any("decision_missing field=test_run_files" in line for line in world.logs)


def play_again(world: World, body: Callable[[Runs], Any], policy: Callable[[], Policy | None]) -> Any:
    """`play` without the guest's rows, which a world has once."""

    async def main(vms: WorkVms) -> Any:
        return await body(runs_for(world, vms, policy))

    return world.run(main)


def test_a_runner_without_a_store_of_files_offers_none(world: World) -> None:
    async def body(runs: Runs) -> Any:
        runs.files = None
        assert await runs.files_pass() == 0
        with pytest.raises(OperationFailed) as refused:
            await runs.execute(ctx("true", files=["x"]))
        return refused.value.code

    assert play(world, body) == "params_invalid"


@pytest.mark.parametrize("path", ["../x", "/etc/passwd", "a/../../b", ".git/config", "a//b", "./a", ""])
def test_a_path_outside_the_work_folder_is_refused_before_any_vm(world: World, path: str) -> None:
    async def body(runs: Runs) -> Any:
        with pytest.raises(OperationFailed) as refused:
            await runs.execute(ctx("true", files=["ok", path]))
        return refused.value.code

    assert play(world, body) == "params_invalid"
    assert world.started == []


def test_files_that_do_not_fit_beside_the_workspace_are_a_clear_refusal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(runs: Runs) -> Any:
        made = [await runs.execute(ctx(f"head -c {size} /dev/zero > big", files=["big"])) for size in (3000, 3001)]
        monkeypatch.setattr(sync, "MAX_BYTES", 4500)  # each archive reads, both beside the workspace are too much
        with pytest.raises(OperationFailed) as refused:
            await runs.execute(ctx("true", files_from=[run["run_id"] for run in made]))
        return refused.value

    assert play(world, body).code == "limit_exceeded"
    assert len(world.started) == 2


def test_another_error_of_the_merge_is_not_called_a_size(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> Any:
        raise RunnerError(sync.INVALID, "x")

    monkeypatch.setattr(resultfiles, "merge", broken)

    async def body(runs: Runs) -> Any:
        with pytest.raises(RunnerError) as raised:
            await runs.execute(ctx("true", files_from=["tr-0123456789ab"]))
        return raised.value.code

    assert play(world, body) == sync.INVALID


def test_a_vm_with_an_older_helper_runs_nothing(world: World) -> None:
    world.helper_fail["version"] = ShellResult(0, b"7\n", False)

    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx("true", files=["x"]))

    result = play(world, body)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "start_failed", resultfiles.OLD_HELPER)
    assert (result["files"]["reason"], result["files"]["missing"]) == ("not_collected", ["x"])
    assert world.started == []


@pytest.mark.parametrize("answer", [ShellResult(2, b"", False), ShellResult(0, b"", True)], ids=["failed", "cut"])
def test_a_collection_the_helper_does_not_finish_never_changes_the_run(world: World, answer: ShellResult) -> None:
    world.helper_fail["collect"] = answer

    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx("echo x > x", files=["x"]))

    result = play(world, body)
    assert (result["state"], result["files"]["count"]) == ("passed", 0)
    assert result["files"]["reason"] == ("limit" if answer.truncated else "not_collected")
    assert world.instances == {}  # the VM is gone all the same


class PatientHelper(RealHelper):
    """Answers the disk record only once the result files are asked for."""

    def __init__(self, world: World, root: Path) -> None:
        super().__init__(world, root)
        self.collecting = asyncio.Event()

    async def __call__(self, vm: WorkVm, argv: Sequence[str], **kwargs: Any) -> ShellResult:
        command = argv[3] if len(argv) > 3 else ""
        if command == "collect":
            self.collecting.set()
        if command == "disk":
            await asyncio.wait_for(self.collecting.wait(), 5)
        return await super().__call__(vm, argv, **kwargs)


def test_the_disk_record_takes_no_time_from_the_result_files(world: World, tmp_path: Path) -> None:
    """Review 2 of #3140: a slow record was waited for first, within the window of the result files, so files that need
    nearly all of it were lost. Now both are asked for side by side, and the run has both."""
    world.helper = PatientHelper(world, tmp_path / "patient")
    world.reported = []
    samples = [[0, 1, 1, 0, 0, 0]]
    world.timelines["*"] = {
        "interval_ms": 5000,
        "step_ms": 5000,
        "started_at": 1,
        "ended_at": 2,
        "peak_bytes": 1,
        "oom_kills": 0,
        "samples": samples,
    }
    quiet = {"count": 0, "total_ms": 0, "slowest_ms": None, "slowest_at_ms": None}
    world.disk_record = {
        "flushes": quiet,
        "writes": quiet,
        "slow_seconds": 0,
        "stall_ms": None,
        "stall_at_ms": None,
    }

    async def body(runs: Runs) -> Any:
        runs.workvms.deps.reports_job_disk = lambda: True
        return await runs.execute(ctx("echo x > x", files=["x"]))

    result = play(world, body)
    assert (result["state"], result["files"]["count"]) == ("passed", 1)
    (item,) = world.reported
    assert item["disk"] == world.disk_record


def test_a_vm_that_breaks_during_the_collection_is_deleted_and_the_files_are_missing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_args: Any) -> str | None:
        raise WorkVmError("upstream_error", "gone")

    monkeypatch.setattr(resultfiles, "collect", broken)

    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx("echo x > x", files=["x"]))

    result = play(world, body)
    assert (result["state"], result["files"]["reason"]) == ("passed", "not_collected")
    assert world.instances == {}


def test_an_archive_that_cannot_be_written_or_kept_is_named_with_its_reason(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = resultfiles.build
    calls: list[int] = []

    def once(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("full")
        real(*args, **kwargs)

    async def body(runs: Runs) -> Any:
        monkeypatch.setattr(resultfiles, "build", once)
        unwritten = await runs.execute(ctx("echo x > x", files=["x"]))
        monkeypatch.setattr(resultfiles, "build", real)

        def full(_path: Path) -> None:
            raise OSError("full")

        monkeypatch.setattr(resultfiles, "ensure_private_dir", full)
        return unwritten, await runs.execute(ctx("echo x > x;", files=["x"]))

    unwritten, unkept = play(world, body)
    assert (unwritten["state"], unwritten["files"]["reason"]) == ("passed", "not_collected")
    assert unwritten["files"]["kept_until"] is not None
    assert (unkept["state"], unkept["files"]["reason"], unkept["files"]["kept_until"]) == ("passed", "not_kept", None)
    assert len(archives(world)) == len(rows(world)) == 1  # nothing half-stored


@pytest.mark.parametrize("cut", [False, True], ids=["in-time", "too-slow"])
def test_the_end_of_the_vm_s_life_still_hands_over_what_time_allows(
    world: World, cut: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1849: a run its VM's lifetime ends gives its files within the window for the output, else none."""
    world.scripts["forever"] = (b"x", "running", None)
    world.workspace["x.txt"] = b"before the end"
    now = [0.0]
    real = resultfiles.collect

    async def sleep(seconds: float) -> None:
        now[0] += seconds
        await asyncio.sleep(0)

    async def slow(*args: Any) -> str | None:
        while cut:
            await sleep(30)
        return await real(*args)

    monkeypatch.setattr(resultfiles, "collect", slow)

    async def main(vms: WorkVms) -> Any:
        await guest(vms, [RUN_FILES.name, guest_features.RUN_LIFETIME.name])
        vms.deps.monotonic = lambda: now[0]
        vms.deps.sleep = sleep
        vms.deps.run_lifetime = lambda: Life(limit=180, finalize=60, teardown=60)
        runs = runs_for(world, vms)
        runs.clock, runs.poll_seconds = (lambda: now[0]), 5.0

        async def tick(_seconds: float) -> None:
            await asyncio.sleep(0)

        runs.tick = tick
        return await runs.execute(ctx("forever", files=["x.txt"]))

    result = world.run(main)
    assert (result["state"], result["reason"]) == ("timed_out", "lifetime")
    assert result["files"]["count"] == (0 if cut else 1)
    assert result["files"]["reason"] == ("not_collected" if cut else None)
    assert world.instances == {}


def test_a_cancelled_run_hands_nothing_over(world: World) -> None:
    world.scripts["forever"] = (b"x", "running", None)

    async def body(runs: Runs) -> Any:
        work = asyncio.ensure_future(runs.execute(ctx("forever", files=["calc.py"])))
        while not world.started:
            await asyncio.sleep(0.01)
        runs.cancel(reason="session_ended", session_id=session().id)
        return await work

    result = play(world, body)
    assert (result["state"], result["files"]["reason"]) == ("cancelled", "not_collected")
    assert isinstance(world.helper, RealHelper)
    assert world.helper.collected == 0


def test_an_older_guest_gets_the_result_it_knows(world: World) -> None:
    async def body(runs: Runs) -> Any:
        return await runs.execute(ctx("echo x > x", files=["x"], files_from=["tr-0123456789ab"]))

    result = play(world, body, changes=())
    assert "files" not in result
    assert "files_from" not in result
    assert len(archives(world)) == 1


# -- kept, taken and removed -------------------------------------------------------------------------------------------


def test_the_archive_is_sealed_with_the_task_s_key_and_goes_after_its_time(world: World) -> None:
    async def body(runs: Runs) -> None:
        old = await runs.execute(ctx("echo plain-content > x", files=["x"]))
        (archive,) = archives(world)
        assert archive.name == f"{session().task_id}.{old['run_id']}.tar"
        assert b"plain-content" not in archive.read_bytes()
        assert archive.stat().st_mode & 0o077 == 0
        stray = archive.with_name(f"{OTHER_TASK}.tr-ffffffffffff.tar")  # a store a restart cut before its row
        stray.write_bytes(b"x")
        parts = archive.with_name("a.b.parts")  # of a placed run: not the sweep's
        parts.write_bytes(b"x")
        assert await runs.files_pass() == 1
        assert (stray.exists(), parts.exists(), archive.exists()) == (False, True, True)
        world.now += timedelta(seconds=HUB.keep_seconds)
        late = await runs.execute(ctx("true", files_from=[old["run_id"]]))  # before any sweep
        assert late["files_from"][0]["present"] is False
        assert await runs.files_pass() == 1
        assert (archives(world), rows(world)) == ([], [])
        assert await runs.files_pass() == 0

    play(world, body)


def test_a_damaged_or_removed_archive_is_absent(world: World) -> None:
    async def body(runs: Runs) -> Any:
        first = await runs.execute(ctx("echo 1 > x", files=["x"]))
        (archive,) = archives(world)
        archive.write_bytes(b"damaged")
        second = await runs.execute(ctx("echo 2 > x", files=["x"]))
        named = [first["run_id"], second["run_id"]]
        (gone,) = [path for path in archives(world) if path != archive]
        gone.unlink()
        return await runs.execute(ctx("true", files_from=named))

    assert [item["present"] for item in play(world, body)["files_from"]] == [False, False]
    assert sum("files_unreadable" in line for line in world.logs) == 2


def test_the_sweep_without_a_folder_and_beside_a_wipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resultfiles._remove_others(tmp_path / "none", frozenset()) == 0
    monkeypatch.setattr(os, "listdir", lambda _root: [f"{OTHER_TASK}.tr-ffffffffffff.tar"])
    assert resultfiles._remove_others(tmp_path, frozenset()) == 1  # the wipe had removed the file


# -- the policy, the paths and the untrusted pack ----------------------------------------------------------------------


def named(policy: Policy = HUB) -> dict[str, Any]:
    return {key: getattr(policy, key) for key in resultfiles.KEYS}


def test_the_policy_is_the_hub_s_or_none() -> None:
    assert resultfiles.of(None) is resultfiles.of({}) is resultfiles.of({resultfiles.FIELD: None}) is None
    assert resultfiles.of({resultfiles.FIELD: named()}) == HUB
    for value in (5, {}, {**named(), "more": 1}, {**named(), "max_files": 0}, {**named(), "max_bytes": True}):
        with pytest.raises(PolicyMissing):
            resultfiles.of({resultfiles.FIELD: value})


def test_the_paths_and_the_order_form() -> None:
    assert resultfiles.clean(["a/", "a", "b/c"]) == ("a", "b/c")
    assert resultfiles.ask_of(None) is None
    assert resultfiles.ask_of(ASK.wire()) == ASK


def packed(tmp_path: Path, files: Mapping[str, bytes], excluded: Sequence[str] = ()) -> Path:
    path = tmp_path / "pack"
    sealfile.write_bytes(path, pack_tar(files, excluded))
    return path


def built(tmp_path: Path, files: Mapping[str, bytes], excluded: Sequence[str] = (), ask: Ask = ASK) -> dict[str, Any]:
    out = tmp_path / "out.tar"
    resultfiles.build(out, ask, state="passed", exit_code=0, packed=packed(tmp_path, files, excluded))
    return resultfiles.read(out)


def test_a_pack_with_anything_nobody_asked_for_is_refused(tmp_path: Path) -> None:
    assert built(tmp_path, {"out/a": b"1", "report.xml": b"2"})["reason"] is None
    for files in ({"other": b"1"}, {"outer/a": b"1"}):
        run = built(tmp_path, files)
        assert (run["files"], run["reason"], run["missing"]) == ([], "not_collected", ["out", "report.xml"])


def test_the_host_counts_a_pack_again(tmp_path: Path) -> None:
    assert built(tmp_path, {"out/a": b"1" * 1025})["reason"] == "limit"
    assert built(tmp_path, {f"out/{n}": b"" for n in range(21)})["reason"] == "limit"


def test_what_is_left_out_counts_for_the_limit_and_the_names_have_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    links = [f"out/link-{n}" for n in range(19)]
    assert built(tmp_path, {"out/a": b"1"}, links)["reason"] is None
    run = built(tmp_path, {"out/a": b"1"}, [*links, "out/one-more"])
    assert (run["reason"], run["files"], run["missing"]) == ("limit", [], ["out", "report.xml"])
    monkeypatch.setattr(resultfiles, "LIST_BYTES", 20)
    assert built(tmp_path, {"out/a": b"1"}, ["out/b"])["reason"] is None
    assert built(tmp_path, {"out/a": b"1"}, ["out/longer-name"])["reason"] == "limit"


@pytest.mark.parametrize(
    "ask",
    [Ask(("out",), 20, 1024), Ask(("other", "report.xml"), 20, 1024), Ask(ASK.paths, 0, 1024), Ask(ASK.paths, 20, 0)],
    ids=["asked", "named", "files", "bytes"],
)
def test_an_archive_of_another_device_is_held_to_what_this_run_asked(tmp_path: Path, ask: Ask) -> None:
    run = built(tmp_path, {"out/a": b"1"})
    resultfiles._verify(run, ASK)
    asked = {**run, "asked": list(ask.paths)} if ask.paths[0] == "other" else run
    with pytest.raises(RunnerError):
        resultfiles._verify(asked, ask)


def test_the_names_of_an_archive_of_another_device_are_bounded_before_they_are_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = built(tmp_path, {"out/a": b"1"})
    with pytest.raises(RunnerError):  # one file and 20 entries left out
        resultfiles._verify({**run, "missing": [f"out/{n}" for n in range(20)]}, ASK)
    with pytest.raises(RunnerError):
        resultfiles._verify({**run, "missing": [1]}, ASK)
    monkeypatch.setattr(resultfiles, "LIST_BYTES", 6)
    with pytest.raises(RunnerError):
        resultfiles._verify(run, ASK)
    monkeypatch.setattr(resultfiles, "ROW_BYTES", 1)
    with pytest.raises(RunnerError):  # `run.json` itself, before it is read
        resultfiles.read(tmp_path / "out.tar")


def test_the_count_of_what_the_workspace_left_out_stays(tmp_path: Path) -> None:
    export = tmp_path / "export.tar"
    sync.write_export(export, [sync.piece("w", b"w", mode="100644")], excluded=3)
    resultfiles.merge(export, [], tmp_path / "merged.tar")
    assert sync.read_export(tmp_path / "merged.tar").excluded == 3


def test_a_path_too_long_for_a_later_workspace_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resultfiles, "PATH_MAX", 8)
    run = built(tmp_path, {"out/a": b"1", "out/longer-name": b"2"}, ["out/link"])
    assert [item["path"] for item in run["files"]] == ["out/a"]
    assert run["missing"] == ["report.xml", "out/link", "out/longer-name"]


def test_a_broken_archive_is_refused_and_counts_as_absent(tmp_path: Path) -> None:
    def archive(run: object, files: Mapping[str, bytes]) -> Path:
        out = tmp_path / "bad.tar"
        pieces = [sync.piece(path, data, mode="100644") for path, data in files.items()]
        if run is not None:
            pieces.append(sync.piece(resultfiles.RUN_FILE, json.dumps(run).encode(), mode="100644"))
        sync.write_export(out, pieces)
        return out

    whole = {"state": "passed", "exit_code": 0, "reason": None, "asked": ["a"], "files": [], "missing": []}
    export = tmp_path / "export.tar"
    sync.write_export(export, [sync.piece("w", b"w", mode="100644")])
    broken: list[tuple[object, dict[str, bytes]]] = [
        (None, {"files/a": b"1"}),  # no run.json
        ([], {}),  # no object
        ({**whole, "reason": "other"}, {}),
        ({**whole, "missing": None}, {}),
        (whole, {"files/a": b"1"}),  # a file run.json does not name
        *(({key: value for key, value in whole.items() if key != gone}, {}) for gone in whole),  # a key is missing
    ]
    for run, files in broken:
        bad = archive(run, files)
        with pytest.raises(RunnerError):
            resultfiles.read(bad)
        (given,) = resultfiles.merge(export, [("tr-0123456789ab", bad)], tmp_path / "merged.tar")
        assert given["present"] is False
    assert resultfiles.read(archive(whole, {})) == whole
    entry = {"path": "a", "bytes": 1, "sha256": hashlib.sha256(b"1").hexdigest()}
    odd = {**whole, "files": [entry, {**entry, "more": "x"}], "run_id": "tr-ffffffffffff", "present": False, "more": 1}
    foreign = archive(odd, {"files/a": b"1"})
    assert resultfiles.read(foreign) == {**whole, "files": [entry]}  # each file once, no further key of either level
    (given,) = resultfiles.merge(export, [("tr-0123456789ab", foreign)], tmp_path / "merged.tar")
    assert (given["run_id"], given["count"]) == ("tr-0123456789ab", 1)
    listing = f"{resultfiles.FOLDER}/{resultfiles.RUNS_FILE}"
    (listed,) = json.loads(sync.read_files(tmp_path / "merged.tar", [listing], 4096)[listing])["runs"]
    assert (listed["run_id"], listed["present"], "more" in listed) == ("tr-0123456789ab", True, False)


def test_the_lists_of_a_result_are_bounded_and_its_counts_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    run = {"files": [], "missing": [f"m{n}" for n in range(150)], "reason": None}
    body = resultfiles.body(run, None)
    assert (len(body["missing"]), body["missing_count"]) == (100, 150)
    monkeypatch.setattr(resultfiles, "LISTED_BYTES", 12)
    assert resultfiles.body(run, None)["missing"] == ["m0", "m1", "m2"]


def test_an_older_answer_has_no_files() -> None:
    answer = {"status": "succeeded", "result": {"run_id": "tr-0123456789ab", "files": {}, "files_from": []}}
    assert guest_features.without_files(answer)["result"] == {"run_id": "tr-0123456789ab"}
    other = {"status": "succeeded", "result": {"files": [{"path": "x"}]}}
    assert guest_features.without_files(other) == other
