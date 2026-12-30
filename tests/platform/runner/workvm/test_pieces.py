"""The contents a placed work VM's device already holds do not travel again (`agent_runner.workvm.pieces`): the VM gets
the same workspace as from a whole push, and the stream carries only what the device lacks."""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import zlib
from pathlib import Path
from typing import Any, cast

import pytest

from agent_runner import sealfile
from agent_runner.workvm import jobs, pieces, remote
from agent_runner.workvm.placed_source import PlacedShell
from tests.platform.runner.workvm.test_remote_shell import TASK, Hub, SimVm, seal, sealed_scratch, tar_of

OTHER_TASK = "0193002d-0000-7000-8000-0000000000b8"
APPLY = ["sudo", "-n", jobs.HELPER, "apply", "."]
Files = dict[str, tuple[int, bytes]]


def noise(size: int, seed: int) -> bytes:
    """Bytes that do not compress, so the stream's bytes show what travelled."""
    return random.Random(seed).randbytes(size)


def workspace() -> Files:
    big = noise(3 * pieces.PIECE + 17, 1)
    files: Files = {"big.bin": (0o644, big), "copy/big.bin": (0o644, big), "tiny": (0o644, b"x"), "empty": (0o644, b"")}
    for index in range(12):
        files[f"src/{index}.bin"] = (0o755 if index % 2 else 0o644, noise(900_000, 100 + index))
    return files


def device(
    vm: SimVm, scratch: Path, contents: pieces.Task | None, **breaks: Any
) -> tuple[remote.RemoteShell, Hub, remote.RemoteServer]:
    keys = seal()
    server = remote.RemoteServer(vm, keys, scratch=sealed_scratch(scratch), contents=contents)
    hub = Hub(server, **breaks)
    return remote.RemoteShell(hub.opener, keys), hub, server


def written(path: Path, files: Files) -> Path:
    path.write_bytes(tar_of(files))
    return path


def there(vm: SimVm) -> Files:
    return {
        str(path.relative_to(vm.root)): (path.stat().st_mode & 0o777, path.read_bytes())
        for path in vm.root.rglob("*")
        if path.is_file()
    }


def carried(hub: Hub) -> int:
    return sum(map(len, hub.seen))


async def pushed(shell: remote.RemoteShell, tar: Path, sent: remote.Sent | None = None) -> int:
    return (await shell(APPLY, stdin=tar, timeout=60.0, limit=4096, sent=sent)).returncode


async def store(tmp_path: Path) -> pieces.Store:
    (tmp_path / "scratch").mkdir(exist_ok=True)
    return pieces.Store(tmp_path / "scratch")


def test_a_fresh_vm_gets_only_what_its_device_lacks(tmp_path: Path) -> None:
    """The first VM gets each content once, the second VM of the task on the device almost nothing but the changed file;
    both have the workspace of a whole push, with its modes."""

    async def scene() -> None:
        kept, files = await store(tmp_path), workspace()
        contents = await kept.open(TASK)
        first = SimVm(tmp_path / "vm-1")
        shell, hub, _ = device(first, tmp_path / "device-1", contents)
        known = remote.Sent()
        assert await pushed(shell, written(tmp_path / "1.tar", files), known) == 0
        await shell.close()
        whole = len(tar_of(files))
        assert there(first) == files
        assert first.calls == [tuple(APPLY)]
        assert known.ran is True
        assert known.moved is not None
        assert carried(hub) < whole - 3 * pieces.PIECE + 200_000  # the second copy of the big file did not travel
        kept.close(TASK)

        files["src/3.bin"] = (0o755, noise(900_000, 999))
        del files["src/4.bin"]
        again = await kept.open(TASK)
        assert again is contents
        second = SimVm(tmp_path / "vm-2")
        shell, hub, server = device(second, tmp_path / "device-2", again)
        assert await pushed(shell, written(tmp_path / "2.tar", files)) == 0
        await shell.close()
        assert there(second) == files
        assert carried(hub) < 1_000_000
        await server.close()
        assert not [path for path in (tmp_path / "device-2").rglob("*") if path.is_file()]

    asyncio.run(scene())


def test_a_sealed_push_of_the_sources_shell_goes_by_pieces(tmp_path: Path) -> None:
    """The way of production: the source's archive is ciphertext on its disk, and the VM gets its content."""

    async def scene() -> None:
        contents = await (await store(tmp_path)).open(TASK)
        source = sealed_scratch(tmp_path / "source")
        tar = source / "push.tar"
        sealfile.write_bytes(tar, tar_of(workspace()))
        assert tar.read_bytes().startswith(sealfile.MAGIC)
        carries: list[int] = []
        for number in range(2):
            vm = SimVm(tmp_path / f"vm-{number}")
            remote_shell, hub, _ = device(vm, tmp_path / f"device-{number}", contents)

            async def connect(found: remote.RemoteShell = remote_shell) -> remote.RemoteShell:
                return found

            shell = PlacedShell(connect, lambda _line: None)
            assert (await shell(APPLY, stdin=tar, timeout=60.0, limit=4096)).returncode == 0
            await shell.close()
            assert there(vm) == workspace()
            assert vm.calls == [tuple(APPLY)]
            carries.append(carried(hub))
        assert carries[1] * 50 < carries[0]

    asyncio.run(scene())


def test_text_travels_compressed(tmp_path: Path) -> None:
    async def scene() -> None:
        files: Files = {
            f"{n}.py": (0o644, f"def function_{n}() -> int:\n    return {n}\n".encode() * 4000) for n in range(20)
        }
        vm = SimVm(tmp_path / "vm")
        shell, hub, _ = device(vm, tmp_path / "device", await (await store(tmp_path)).open(TASK))
        assert await pushed(shell, written(tmp_path / "t.tar", files)) == 0
        await shell.close()
        assert there(vm) == files
        assert carried(hub) * 10 < len(tar_of(files))

    asyncio.run(scene())


@pytest.mark.parametrize("side", ["source_break_at", "break_at"])
def test_a_broken_stream_goes_on_where_it_stopped(tmp_path: Path, side: str) -> None:
    """Wherever the stream breaks the VM gets the push once, and at most one batch travels twice."""

    async def scene() -> None:
        files, tar = workspace(), written(tmp_path / "w.tar", workspace())
        vm = SimVm(tmp_path / "vm")
        shell, hub, _ = device(vm, tmp_path / "device", await (await store(tmp_path / "a")).open(TASK))
        assert await pushed(shell, tar) == 0
        await shell.close()
        unbroken, records = carried(hub), hub.sent["source" if side == "source_break_at" else "target"]
        for index, at in enumerate(sorted({1, 2, records // 3, records // 2, records - 1, records} - {0})):
            vm = SimVm(tmp_path / f"vm-{index}")
            kept = await store(tmp_path / f"s{index}")
            shell, hub, _ = device(vm, tmp_path / f"device-{index}", await kept.open(TASK), **{side: at})
            assert await pushed(shell, tar) == 0, at
            await shell.close()
            assert there(vm) == files, at
            assert vm.calls == [tuple(APPLY)], at
            assert hub.streams == 2, at
            assert carried(hub) < unbroken + pieces.BATCH + 2 * pieces.PIECE, at

    for name in ("a", *(f"s{index}" for index in range(6))):
        (tmp_path / name).mkdir()
    asyncio.run(scene())


def test_what_arrived_stays_for_the_next_push(tmp_path: Path) -> None:
    """A push given up after its first batch: the next one sends the rest only."""

    async def scene() -> None:
        contents = await (await store(tmp_path)).open(TASK)
        tar = written(tmp_path / "w.tar", workspace())
        plan = pieces.plan(tar)
        assert plan is not None
        batches = list(plan.batches(bytes(len(plan.contents))))
        assert len(batches) > 1
        batch = tmp_path / "batch"
        batch.write_bytes(pieces.pack(tar, batches[0]))
        await contents.put(batch)
        vm = SimVm(tmp_path / "vm")
        shell, hub, _ = device(vm, tmp_path / "device", contents)
        assert await pushed(shell, tar) == 0
        await shell.close()
        assert there(vm) == workspace()
        assert carried(hub) < sum(content.size for batch in batches[1:] for content in batch) + 200_000

    asyncio.run(scene())


def test_an_older_device_gets_the_whole_push(tmp_path: Path) -> None:
    """A target without these calls refuses the first one; it is asked once, and every push goes whole."""

    async def scene() -> None:
        files, tar = workspace(), written(tmp_path / "w.tar", workspace())
        vm = SimVm(tmp_path / "vm")
        shell, hub, server = device(vm, tmp_path / "device", None)
        known = remote.Sent()
        assert await pushed(shell, tar, known) == 0
        assert (known.refused, known.ran) == (None, True)
        opened = len(server.ran)
        assert await pushed(shell, tar) == 0
        assert len(server.ran) == opened + 1
        await shell.close()
        assert there(vm) == files
        assert carried(hub) > 2 * len(tar_of(files))

    asyncio.run(scene())


def test_a_lost_content_sends_the_push_whole(tmp_path: Path) -> None:
    """A batch file that went after `have` named its contents: the VM saw nothing of the recipe and gets the tar."""

    async def scene() -> None:
        contents = await (await store(tmp_path)).open(TASK)
        tar = written(tmp_path / "w.tar", workspace())
        first = SimVm(tmp_path / "vm-1")
        shell, _, _ = device(first, tmp_path / "device-1", contents)
        assert await pushed(shell, tar) == 0
        await shell.close()
        next(iter(contents.files)).unlink()
        second = SimVm(tmp_path / "vm-2")
        shell, _, _ = device(second, tmp_path / "device-2", contents)
        known = remote.Sent()
        assert await pushed(shell, tar, known) == 0
        await shell.close()
        assert there(second) == workspace()
        assert second.calls == [tuple(APPLY)]
        assert known.ran is True

    asyncio.run(scene())


def test_a_failing_step_sends_the_push_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scene() -> None:
        tar = written(tmp_path / "w.tar", workspace())

        async def full(_self: pieces.Task, _stdin: Path) -> None:
            raise OSError("no space")

        async def short(_self: pieces.Task, _stdin: Path) -> bytes:
            return b"\1"

        for name, method in (("put", full), ("have", short)):
            contents = await (await store(tmp_path)).open(TASK)
            with monkeypatch.context() as patch:
                patch.setattr(pieces.Task, name, method)
                vm = SimVm(tmp_path / f"vm-{name}")
                shell, _, _ = device(vm, tmp_path / f"device-{name}", contents)
                assert await pushed(shell, tar) == 0
                await shell.close()
                assert there(vm) == workspace()

    asyncio.run(scene())


def test_an_error_of_the_vm_is_no_reason_to_send_again(tmp_path: Path) -> None:
    """The helper's own failure and a shell that raises reach the caller as from a whole push, once."""

    class Failing(SimVm):
        async def __call__(self, argv: Any, **named: Any) -> jobs.ShellResult:
            self.calls.append(tuple(argv))
            if len(self.calls) == 1:
                return jobs.ShellResult(2, b"", False)
            raise RuntimeError("the VM is gone")

    async def scene() -> None:
        tar = written(tmp_path / "w.tar", workspace())
        vm = Failing(tmp_path / "vm")
        shell, _, _ = device(vm, tmp_path / "device", await (await store(tmp_path)).open(TASK))
        assert await pushed(shell, tar) == 2
        with pytest.raises(remote.CallFailed, match="RuntimeError"):
            await pushed(shell, tar)
        await shell.close()
        assert len(vm.calls) == 2

    asyncio.run(scene())


def test_small_and_foreign_inputs_go_as_they_are(tmp_path: Path) -> None:
    small = written(tmp_path / "small.tar", {"a": (0o644, b"a" * 1000)})
    assert pieces.plan(small) is None
    other = tmp_path / "other"
    other.write_bytes(noise(2 * pieces.PIECE, 5))
    assert pieces.plan(other) is None

    async def scene() -> None:
        vm = SimVm(tmp_path / "vm")
        shell, _, server = device(vm, tmp_path / "device", await (await store(tmp_path)).open(TASK))
        assert await pushed(shell, small) == 0
        await shell.close()
        assert len(server.ran) == 1

    asyncio.run(scene())


def test_only_the_closed_shapes_are_calls() -> None:
    assert remote.classify([pieces.NAME, "have"]) == "pieces.have"
    assert remote.classify([pieces.NAME, "put"]) == "pieces.put"
    assert remote.classify([pieces.NAME, "apply", "a/b"]) == "pieces.apply"
    for argv in ([pieces.NAME], [pieces.NAME, "have", "x"], [pieces.NAME, "apply", "../etc"], [pieces.NAME, "rm"]):
        with pytest.raises(remote.CallRefused):
            remote.classify(argv)


def test_one_task_never_learns_what_another_holds(tmp_path: Path) -> None:
    async def scene() -> None:
        kept = await store(tmp_path)
        mine, others = await kept.open(TASK), await kept.open(OTHER_TASK)
        data = noise(1000, 7)
        digest = hashlib.sha256(data).digest()
        (tmp_path / "batch").write_bytes(zlib.compress(digest + (1000).to_bytes(4, "big") + data))
        (tmp_path / "asked").write_bytes(digest)
        await mine.put(tmp_path / "batch")
        assert await mine.have(tmp_path / "asked") == b"\1"
        assert await others.have(tmp_path / "asked") == b"\0"
        stored = next(iter(mine.files))
        assert data[:64] not in stored.read_bytes()  # ciphertext on the disk
        assert TASK in stored.parent.name  # the task's wipe finds it by its name
        sealfile.forget(TASK)  # the wipe
        assert await mine.have(tmp_path / "asked") == b"\0"

    asyncio.run(scene())


def entry(data: bytes, digest: bytes | None = None, size: int | None = None) -> bytes:
    found = hashlib.sha256(data).digest() if digest is None else digest
    return found + (len(data) if size is None else size).to_bytes(4, "big") + data


@pytest.mark.parametrize(
    "batch",
    [
        b"no zlib",
        zlib.compress(entry(b"right")[:-1]),
        zlib.compress(entry(b"wrong", bytes(32))),
        zlib.compress(entry(b"", size=0)),
        zlib.compress(entry(b"x", size=pieces.PIECE + 1)),
        zlib.compress(b"".join(entry(bytes([n]) * pieces.PIECE) for n in range(19))),
        zlib.compress(entry(b"right"))[:-4],
    ],
)
def test_a_wrong_batch_leaves_nothing(tmp_path: Path, batch: bytes) -> None:
    async def scene() -> None:
        contents = await (await store(tmp_path)).open(TASK)
        (tmp_path / "batch").write_bytes(batch)
        with pytest.raises(pieces.PiecesInvalid):
            await contents.put(tmp_path / "batch")
        assert not contents.held
        assert contents.directory is not None
        assert not list(contents.directory.iterdir())
        (tmp_path / "asked").write_bytes(b"short")
        with pytest.raises(pieces.PiecesInvalid):
            await contents.have(tmp_path / "asked")

    asyncio.run(scene())


def recipe(*parts: bytes) -> bytes:
    return zlib.compress(b"".join(parts))


@pytest.mark.parametrize(
    "found",
    [
        recipe(b"X"),
        recipe(b"L" + (pieces.PIECE + 1).to_bytes(4, "big")),
        recipe(b"P" + bytes(32) + (5).to_bytes(4, "big")),
        recipe(b"L" + (1).to_bytes(4, "big") + b"a", b"E" + bytes(32) + (1).to_bytes(8, "big")),
        recipe(b"L" + (9).to_bytes(4, "big") + b"cut"),
        b"no zlib",
    ],
)
def test_a_wrong_recipe_builds_nothing(tmp_path: Path, found: bytes) -> None:
    async def scene() -> None:
        contents = await (await store(tmp_path)).open(TASK)
        (tmp_path / "recipe").write_bytes(found)
        with pytest.raises(pieces.PieceMissing):
            await contents.build(tmp_path / "recipe", tmp_path / "tar", sealfile.task_seal(TASK))

    asyncio.run(scene())


def test_a_recipe_builds_no_larger_tar_than_the_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scene() -> None:
        contents = await (await store(tmp_path)).open(TASK)
        data = noise(4000, 3)
        (tmp_path / "batch").write_bytes(zlib.compress(entry(data)))
        await contents.put(tmp_path / "batch")
        one = b"P" + hashlib.sha256(data).digest() + len(data).to_bytes(4, "big")
        (tmp_path / "recipe").write_bytes(recipe(one * 3))
        monkeypatch.setattr(pieces, "MAX_TAR", 9000)
        with pytest.raises(pieces.PieceMissing, match="size"):
            await contents.build(tmp_path / "recipe", tmp_path / "tar", sealfile.task_seal(TASK))

    asyncio.run(scene())


def test_a_file_shorter_than_its_archive_says_is_no_content(tmp_path: Path) -> None:
    tar = written(tmp_path / "w.tar", workspace())
    plan = pieces.plan(tar)
    assert plan is not None
    os.truncate(tar, plan.contents[-1].offset + 1)
    with pytest.raises(EOFError):
        pieces.pack(tar, plan.contents[-1:])


def test_the_kept_contents_stay_within_their_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Per task the oldest batch goes first; a task without a placement goes after its time or for the device's bound,
    one that is served never does."""

    async def scene() -> None:
        now = [0.0]
        (tmp_path / "scratch").mkdir()
        kept = pieces.Store(tmp_path / "scratch", clock=lambda: now[0])
        mine = await kept.open(TASK)
        monkeypatch.setattr(pieces, "TASK_BYTES", 2500)
        for seed in range(3):
            (tmp_path / "batch").write_bytes(zlib.compress(entry(noise(1000, seed))))
            await mine.put(tmp_path / "batch")
        assert (len(mine.files), len(mine.held), mine.size) == (2, 2, 2000)
        directory = mine.directory
        assert directory is not None
        assert len(list(directory.iterdir())) == 2
        assert hashlib.sha256(noise(1000, 0)).digest() not in mine.held

        now[0] = pieces.KEEP_SECONDS + 1
        await kept.open(TASK)
        await kept.sweep()
        assert TASK in kept.tasks  # served twice
        kept.close(TASK)
        await kept.sweep()
        assert TASK in kept.tasks  # still served once
        kept.close(TASK)
        await kept.open(OTHER_TASK)
        assert list(kept.tasks) == [OTHER_TASK]
        assert not directory.exists()

        other = kept.tasks[OTHER_TASK]
        await other.put(tmp_path / "batch")
        kept.close(OTHER_TASK)
        monkeypatch.setattr(pieces, "DEVICE_BYTES", 500)
        await kept.sweep()
        assert not kept.tasks

    asyncio.run(scene())


def test_nothing_is_made_before_the_first_batch_and_a_wipe_is_noticed(tmp_path: Path, monkeypatch: Any) -> None:
    """A placement without a large push leaves no file; a wipe between two batches starts anew; a wipe while the
    directory is made keeps nothing."""

    async def scene() -> None:
        kept = await store(tmp_path)
        contents = await kept.open(TASK)
        (tmp_path / "asked").write_bytes(bytes(32))
        assert await contents.have(tmp_path / "asked") == b"\0"
        assert not list((tmp_path / "scratch").iterdir())
        (tmp_path / "batch").write_bytes(zlib.compress(entry(b"first")))
        await contents.put(tmp_path / "batch")
        before = contents.directory
        sealfile.forget(TASK)
        (tmp_path / "batch").write_bytes(zlib.compress(entry(b"second")))
        await contents.put(tmp_path / "batch")
        assert contents.directory != before
        assert list(contents.held) == [hashlib.sha256(b"second").digest()]
        sealfile.forget(TASK)
        monkeypatch.setattr(sealfile, "seal_for", lambda _path: None)
        with pytest.raises(pieces.PieceMissing):
            await contents.put(tmp_path / "batch")

    asyncio.run(scene())


def test_an_input_that_comes_byte_by_byte_is_read_whole() -> None:
    class Slow:
        def __init__(self, data: bytes) -> None:
            self.data = data

        def read(self, _size: int) -> bytes:
            piece, self.data = self.data[:1], self.data[1:]
            return piece

    plain = pieces._Inflated(cast(Any, Slow(zlib.compress(b"content"))), 100)
    assert pieces._exactly(plain, 7) == b"content"
    assert plain.read(1) == b""


def test_a_task_that_kept_nothing_is_forgotten(tmp_path: Path) -> None:
    async def scene() -> None:
        kept = await store(tmp_path)
        await kept.open(TASK)
        kept.close(TASK)
        await kept.open(OTHER_TASK)
        assert list(kept.tasks) == [OTHER_TASK]

    asyncio.run(scene())


def test_many_small_files_need_no_kept_content(tmp_path: Path) -> None:
    async def scene() -> None:
        files: Files = {f"{n}": (0o644, noise(200, n)) for n in range(1500)}
        vm = SimVm(tmp_path / "vm")
        shell, hub, _ = device(vm, tmp_path / "device", await (await store(tmp_path)).open(TASK))
        assert await pushed(shell, written(tmp_path / "s.tar", files)) == 0
        await shell.close()
        assert there(vm) == files
        assert carried(hub) * 2 < len(tar_of(files))

    asyncio.run(scene())


def test_a_recipe_reads_from_many_batches(tmp_path: Path) -> None:
    """More batch files than are kept open at once."""

    async def scene() -> None:
        contents = await (await store(tmp_path)).open(TASK)
        found = [noise(2000, seed) for seed in range(pieces._Readers.OPEN + 3)]
        for data in found:
            (tmp_path / "batch").write_bytes(zlib.compress(entry(data)))
            await contents.put(tmp_path / "batch")
        whole = b"".join(found)
        named = [b"P" + hashlib.sha256(data).digest() + len(data).to_bytes(4, "big") for data in found]
        end = b"E" + hashlib.sha256(whole).digest() + len(whole).to_bytes(8, "big")
        (tmp_path / "recipe").write_bytes(recipe(*named, end))
        key = sealfile.task_seal(TASK)
        await contents.build(tmp_path / "recipe", tmp_path / "tar", key)
        assert sealfile.read_bytes(tmp_path / "tar", key) == whole

    asyncio.run(scene())
