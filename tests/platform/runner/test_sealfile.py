"""Sealed scratch files (`agent_runner.sealfile`, ADR-776 section 4)."""

from __future__ import annotations

import asyncio
import io
import os
import tarfile
from pathlib import Path

import pytest

from agent_runner import bulkio, sealfile, taskkeys
from agent_runner.crypto.errors import CryptoError

TASK = "0193000a-0000-7000-8000-0000000000a1"
OTHER = "0193000a-0000-7000-8000-0000000000a2"


@pytest.mark.parametrize(
    "size",
    [
        0,
        1,
        sealfile.SEGMENT - 1,
        sealfile.SEGMENT,
        sealfile.SEGMENT + 1,
        2 * sealfile.SEGMENT,
        3 * sealfile.SEGMENT + 7,
    ],
)
def test_a_sealed_file_reads_back_its_content_and_holds_none_of_it(tmp_path: Path, size: int) -> None:
    seal = sealfile.task_seal(TASK)
    data = os.urandom(size) if size < 64 else (b"secret answer " * (size // 14 + 1))[:size]
    path = tmp_path / "f"
    with sealfile.open_write(path, seal) as out:
        for at in range(0, size, 300_000):  # written in pieces that do not match the segments
            out.write(data[at : at + 300_000])
    assert sealfile.read_bytes(path, seal) == data
    assert sealfile.plain_size(path, seal) == size
    raw = path.read_bytes()
    assert raw.startswith(sealfile.MAGIC)
    if size >= 64:
        assert b"secret answer" not in raw
    assert (path.stat().st_mode & 0o777) == 0o600


def test_a_sealed_file_seeks_to_any_offset(tmp_path: Path) -> None:
    seal = sealfile.task_seal(TASK)
    data = bytes(range(256)) * (3 * sealfile.SEGMENT // 256 + 5)
    path = tmp_path / "f"
    sealfile.write_bytes(path, data, seal)
    with sealfile.open_read(path, seal) as source:
        for offset in (0, 5, sealfile.SEGMENT - 2, sealfile.SEGMENT, 2 * sealfile.SEGMENT + 9, len(data) - 3):
            source.seek(offset)
            assert source.read(10) == data[offset : offset + 10]
        source.seek(-4, io.SEEK_END)
        assert source.read() == data[-4:]
        assert source.read() == b""


def test_a_changed_cut_or_foreign_file_does_not_open(tmp_path: Path) -> None:
    seal = sealfile.task_seal(TASK)
    path = tmp_path / "f"
    sealfile.write_bytes(path, b"x" * (2 * sealfile.SEGMENT + 10), seal)
    raw = path.read_bytes()
    cut = tmp_path / "cut"
    cut.write_bytes(raw[: len(raw) - 10 - sealfile.TAG])  # one segment fewer: the new last one is not `final`
    with pytest.raises(CryptoError):
        sealfile.read_bytes(cut, seal)
    flipped = bytearray(raw)
    flipped[-1] ^= 1
    changed = tmp_path / "changed"
    changed.write_bytes(bytes(flipped))
    with pytest.raises(CryptoError):
        sealfile.read_bytes(changed, seal)
    with pytest.raises(CryptoError):  # another task's key
        sealfile.read_bytes(path, sealfile.task_seal(OTHER))
    plain = tmp_path / "plain"
    plain.write_bytes(b"not sealed")
    with pytest.raises(CryptoError):
        sealfile.read_bytes(plain, seal)


def test_the_bound_directory_chooses_sealing_and_the_nearest_binding_counts(tmp_path: Path) -> None:
    seal = sealfile.task_seal(TASK)
    bound = tmp_path / "op"
    (bound / "repository").mkdir(parents=True)
    sealfile.bind(bound, seal)
    sealfile.bind(bound / "repository", None)
    try:
        sealfile.write_bytes(bound / "a", b"sealed content")
        sealfile.write_bytes(bound / "repository" / "b", b"plain content")
        sealfile.write_bytes(tmp_path / "c", b"plain too")
        assert b"sealed content" not in (bound / "a").read_bytes()
        assert (bound / "repository" / "b").read_bytes() == b"plain content"
        assert (tmp_path / "c").read_bytes() == b"plain too"
        assert sealfile.read_bytes(bound / "a") == b"sealed content"
    finally:
        sealfile.unbind(bound)
    assert sealfile.seal_for(bound / "a") is None
    assert sealfile.seal_for(bound / "repository" / "b") is None  # the bindings below go with the directory


def test_a_tar_written_and_read_through_the_seal(tmp_path: Path) -> None:
    seal = sealfile.task_seal(TASK)
    path = tmp_path / "t.tar"
    with sealfile.open_write(path, seal) as out, tarfile.open(fileobj=out, mode="w|") as archive:
        info = tarfile.TarInfo("answer.txt")
        info.size = 6
        archive.addfile(info, io.BytesIO(b"answer"))
    with sealfile.open_read(path, seal) as source, tarfile.open(fileobj=source, mode="r|") as archive:
        member = archive.next()
        assert member is not None
        extracted = archive.extractfile(member)
        assert extracted is not None
        assert extracted.read() == b"answer"


def test_the_scratch_of_a_task_is_sealed_and_the_wipe_s_key_destruction_ends_every_copy(tmp_path: Path) -> None:
    """The proof on a file copy: a copy of a scratch file taken while the task ran (as a removed file's blocks, a
    backup of the disk) opens no more once the task's key is destroyed."""

    async def body() -> tuple[bytes, Path, sealfile.Seal]:
        async with bulkio.scratch_dir(tmp_path, TASK) as scratch:
            sink_path = scratch / "export.tar"
            async with bulkio.FileSink(sink_path) as sink:
                await sink.write(b"the session's transcript " * 1000)
            seal = sealfile.seal_for(sink_path)
            assert seal is not None
            assert seal.task_id == TASK
            copy = tmp_path / "copy-of-the-blocks"
            copy.write_bytes(sink_path.read_bytes())
            pieces = [piece async for piece in bulkio.read_chunks(sink_path)]
        return b"".join(pieces), copy, seal

    content, copy, seal = asyncio.run(body())
    assert content == b"the session's transcript " * 1000
    assert b"transcript" not in copy.read_bytes()
    assert sealfile.read_bytes(copy, seal) == content  # the key still exists: the copy opens
    keys = taskkeys.current()
    assert keys.destroy(TASK)
    assert keys.key(TASK, create=False) is None
    with pytest.raises(CryptoError):  # the wrapped file key opens with no key the device holds
        sealfile.read_bytes(copy, sealfile.task_seal(TASK))  # (a new key of the task, made here)
    assert list(tmp_path.glob("tmp*")) == []  # the scratch directory went
