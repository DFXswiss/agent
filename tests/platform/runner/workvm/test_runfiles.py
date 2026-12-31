"""`workvm_sync` with direction `from_run` (ADR-4574, `agent_runner.workvm.runfiles`): the kept result files of a test
run come into the workspace. The run, the helper that collects its files, the sealing and the store are those of
`test_resultfiles`; the guest is the kit's, whose imports are read back."""

from __future__ import annotations

import io
import json
import tarfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner import sealfile
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.workvm import resultfiles, runfiles, sync
from agent_runner.workvm.manager import CallFailed
from agent_runner.workvm.testrun import TestRuns as Runs

from .kit import VM_ID, World, session
from .test_resultfiles import HUB, OTHER_SESSION, OTHER_TASK, archives, ctx, play, world

__all__ = ["world"]

UNKNOWN = "tr-0123456789ab"
FOLDER = "repos/o/r/shots"
RENDER = f"mkdir -p {FOLDER}/dark && printf one > {FOLDER}/a.png && printf two > {FOLDER}/dark/b.png"


async def call(runs: Runs, arguments: dict[str, Any], local: Any = None) -> Any:
    assert runs.files is not None
    return await runfiles.bring(runs.workvms.deps, runs.files, "env", local or session(vm_id=VM_ID), arguments)


async def bring(runs: Runs, run_id: str, path: str = FOLDER, local: Any = None) -> Any:
    return await call(runs, {"direction": "from_run", "run_id": run_id, "path": path}, local)


async def refusal(runs: Runs, run_id: str, path: str = FOLDER, local: Any = None) -> tuple[str, str]:
    with pytest.raises(CallFailed) as caught:
        await bring(runs, run_id, path, local)
    assert len(caught.value.message) <= 1024
    assert all(" " <= char <= "~" for char in caught.value.message)
    return caught.value.error, caught.value.message


def imported(world: World) -> tuple[str, dict[str, tuple[bytes, int]]]:
    """The folder and the files with their modes of the one import into the workspace."""
    ((directory, data, replace),) = world.imports
    assert replace is True
    found = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            assert member.isreg() or member.isdir()
            reader = archive.extractfile(member)
            if reader is not None:
                found[member.name] = (reader.read(), member.mode)
    return directory, found


def test_the_files_of_a_run_come_to_the_same_path_of_the_workspace(world: World) -> None:
    world.workspace |= {
        f"{FOLDER}/a.png": b"old",
        "repos/o/r/.gitignore": b"shots/\n",  # what Git ignores arrives: the run named it
    }
    world.executable = {f"{FOLDER}/a.png"}

    async def body(runs: Runs) -> Any:
        made = await runs.execute(ctx(f"{RENDER}; exit 3", files=[FOLDER, "repos/o/r/gone", "report.xml"]))
        assert made["state"] == "failed"  # a red run hands its files over too
        world.workspace[f"{FOLDER}/mine.txt"] = b"mine"  # written after the run began
        vms = len(world.instances)
        answer = await bring(runs, made["run_id"], FOLDER + "/")
        assert len(world.instances) == vms  # no work VM is needed
        return answer

    assert play(world, body) == {
        "direction": "from_run",
        "path": FOLDER,
        "files": 2,
        "bytes": 6,
        "deleted": 0,
        "skipped": 0,
        "missing": [],
        "missing_count": 0,
    }
    directory, files = imported(world)
    assert directory == FOLDER
    assert files == {
        "a.png": (b"one", 0o700),  # keeps the mode of the workspace's file
        "dark/b.png": (b"two", 0o600),
        "mine.txt": (b"mine", 0o600),  # the workspace keeps what the run does not have
    }


def test_only_the_named_folder_comes_and_what_is_missing_there_is_named(world: World) -> None:
    command = f"{RENDER}; printf x > repos/o/r/shots2; ln -s a.png {FOLDER}/link"

    async def body(runs: Runs) -> Any:
        files = [FOLDER, "repos/o/r/shots2", f"{FOLDER}/light", "repos/o/r/gone"]
        made = await runs.execute(ctx(command, files=files))
        return await bring(runs, made["run_id"])

    answer = play(world, body)
    assert (answer["files"], answer["missing_count"]) == (2, 2)
    assert sorted(answer["missing"]) == [f"{FOLDER}/light", f"{FOLDER}/link"]
    assert sorted(imported(world)[1]) == ["a.png", "dark/b.png"]


def test_a_run_that_is_not_here_for_the_task_is_named(world: World) -> None:
    async def body(runs: Runs) -> list[tuple[str, str]]:
        made = await runs.execute(ctx(RENDER, files=[FOLDER]))
        plain = await runs.execute(ctx("true"))
        stranger = session(OTHER_SESSION, task_id=OTHER_TASK, vm_id=VM_ID)
        found = [
            await refusal(runs, UNKNOWN),
            await refusal(runs, plain["run_id"]),
            await refusal(runs, made["run_id"], local=stranger),
        ]
        world.now += timedelta(seconds=HUB.keep_seconds)
        return [*found, await refusal(runs, made["run_id"])]

    found = play(world, body)
    assert [code for code, _message in found] == ["not_found"] * 4
    assert UNKNOWN in found[0][1]
    assert "kept_until" in found[3][1]
    assert world.imports == []


def test_a_damaged_archive_is_absent(world: World) -> None:
    async def body(runs: Runs) -> tuple[str, str]:
        made = await runs.execute(ctx(RENDER, files=[FOLDER]))
        (archive,) = archives(world)
        archive.write_bytes(archive.read_bytes()[:-20])
        return await refusal(runs, made["run_id"])

    assert play(world, body)[0] == "not_found"
    assert world.imports == []


def test_an_archive_that_breaks_the_form_is_absent(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> None:
        raise RunnerError(sync.INVALID, "manifest_invalid")

    async def body(runs: Runs) -> tuple[str, str]:
        made = await runs.execute(ctx(RENDER, files=[FOLDER]))
        monkeypatch.setattr(resultfiles, "pack_below", broken)
        return await refusal(runs, made["run_id"])

    assert play(world, body)[0] == "not_found"
    assert any(line.startswith("runner.workvm run_files_unreadable run_id=tr-") for line in world.logs)


def test_a_folder_without_files_says_why(world: World) -> None:
    async def body(runs: Runs) -> list[tuple[str, str]]:
        made = await runs.execute(ctx(RENDER, files=[FOLDER, "out"]))
        return [
            await refusal(runs, made["run_id"], "repos/o/other"),
            await refusal(runs, made["run_id"], f"{FOLDER}/a.png"),
            await refusal(runs, made["run_id"], "out/\u00e4"),
        ]

    other, file, missing = play(world, body)
    assert {other[0], file[0], missing[0]} == {"not_found"}
    assert "the files of its result" in other[1]
    assert "name the folder that holds it" in file[1]
    assert "1 missing" in missing[1]
    assert missing[1].endswith("Folder: out/?")
    assert world.imports == []


def test_a_run_whose_files_were_not_kept_names_the_reason(world: World) -> None:
    async def body(runs: Runs) -> tuple[str, str]:
        made = await runs.execute(ctx(RENDER, files=[FOLDER]))
        assert made["files"]["reason"] == "limit"
        return await refusal(runs, made["run_id"])

    policy = resultfiles.Policy(1, 1024, HUB.task_bytes, HUB.device_bytes, HUB.keep_seconds)
    code, message = play(world, body, policy=lambda: policy)
    assert code == "not_found"
    assert "(limit)" in message


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"direction": "from_run", "path": FOLDER}, runfiles.NEEDS),
        ({"direction": "from_run", "run_id": UNKNOWN}, runfiles.NEEDS),
        ({"direction": "from_vm", "path": FOLDER, "run_id": UNKNOWN}, runfiles.ONLY),
        ({"direction": "to_vm", "run_id": UNKNOWN}, runfiles.ONLY),
        *(
            ({"direction": "from_run", "run_id": UNKNOWN, "path": path}, runfiles.PATH)
            for path in (".", "..", "../x", "a//b", "a/./b", "repos/o/r/.git", "repos/o/r/.git/hooks", "a\\b")
        ),
    ],
)
def test_a_call_without_a_run_or_a_folder_is_refused(world: World, arguments: dict[str, Any], message: str) -> None:
    async def body(runs: Runs) -> tuple[str, str]:
        with pytest.raises(CallFailed) as caught:
            await call(runs, arguments)
        return caught.value.error, caught.value.message

    assert play(world, body) == ("params_invalid", message)
    assert (world.exports, world.imports) == ([], [])


def test_a_folder_that_grows_too_large_is_a_clear_refusal(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(runs: Runs) -> tuple[str, str]:
        made = await runs.execute(ctx(RENDER, files=[FOLDER]))
        world.workspace[f"{FOLDER}/big"] = b"x" * 4000
        monkeypatch.setattr(sync, "MAX_BYTES", 4003)
        return await refusal(runs, made["run_id"])

    assert play(world, body) == ("unavailable", runfiles.TOO_LARGE)
    assert world.imports == []


def test_another_error_of_the_merge_is_not_called_a_size(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> None:
        raise RunnerError(sync.INVALID, "content_mismatch")

    async def body(runs: Runs) -> None:
        made = await runs.execute(ctx(RENDER, files=[FOLDER]))
        monkeypatch.setattr(sync, "merge_from_vm", broken)
        with pytest.raises(RunnerError) as caught:
            await bring(runs, made["run_id"])
        assert caught.value.code == sync.INVALID

    play(world, body)
    assert world.imports == []


def test_a_guest_that_refuses_the_folder_is_the_tool_error_of_every_sync(world: World) -> None:
    async def body(runs: Runs) -> tuple[str, str]:
        made = await runs.execute(ctx(RENDER, files=[FOLDER]))
        world.import_error = GuestRefused("files", 400, "path_invalid")
        return await refusal(runs, made["run_id"])

    assert play(world, body)[0] == "params_invalid"


def test_the_pack_of_a_folder(tmp_path: Path) -> None:
    """Protected names never pass the merge, also from an archive that holds one."""
    archive, packed, workspace, merged = (tmp_path / name for name in ("run.tar", "pack.tar", "ws.tar", "merged.tar"))
    files = {"out/ok": b"ok", "out/AGENTS.md": b"no", "outer": b"no"}
    pieces = [sync.piece("files/" + path, data, mode="100644") for path, data in files.items()]
    listed = [{"path": item.path[6:], "bytes": item.entry.size, "sha256": item.entry.sha256} for item in pieces]
    missing = ["out/a", "o", "out2", "out"]
    run = {"state": "passed", "exit_code": 0, "reason": None, "asked": ["out"], "files": listed, "missing": missing}
    head = sync.piece(resultfiles.RUN_FILE, json.dumps(run).encode(), mode="100644")
    sync.write_export(archive, [head, *pieces])
    below = resultfiles.pack_below(archive, "out", packed)
    assert below == resultfiles.Below(2, ["out/a", "out"], None, False)
    assert below.answer() == {"missing": ["out/a", "out"], "missing_count": 2}
    sync.write_export(workspace, [])
    outcome = sync.merge_from_vm(workspace, packed, None, merged)
    assert (outcome.files, outcome.skipped) == (1, 2)  # counted as refused and as listed without a file
    with tarfile.open(fileobj=io.BytesIO(sealfile.read_bytes(merged))) as found:
        assert found.getnames() == ["ok"]
    packed.unlink()
    assert resultfiles.pack_below(archive, "outer", packed) == resultfiles.Below(0, [], None, True)
    assert not packed.exists()


def test_long_missing_paths_end_the_list_before_100_and_the_count_is_of_all() -> None:
    """The list ends at 16 KiB of paths as JSON as well: 81 of 202 bytes each, quotes included."""
    missing = [f"out/{number:03d}{'x' * 193}" for number in range(90)]
    answer = resultfiles.Below(1, missing, None, False).answer()
    assert answer == {"missing": missing[:81], "missing_count": 90}


@pytest.mark.parametrize(("name", "value"), [("MAX_ENTRIES", 1), ("MAX_BYTES", 3)])
def test_a_pack_beyond_the_limits_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: int
) -> None:
    pieces = [sync.piece(path, b"xx", mode=None) for path in ("a", "b")]
    monkeypatch.setattr(sync, name, value)
    with pytest.raises(RunnerError) as caught:
        sync.write_pack(tmp_path / "pack.tar", pieces)
    assert caught.value.code == sync.TOO_LARGE
    assert not (tmp_path / "pack.tar").exists()
