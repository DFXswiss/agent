"""Sealed scratch files (`agent_runner.sealfile`, ADR-776 section 2b)."""

from __future__ import annotations

import asyncio
import errno
import io
import os
import tarfile
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agent_runner import bulkio, sealfile, taskkeys
from agent_runner.contexts import cache as cache_module
from agent_runner.contexts.cache import Cache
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


def test_the_writer_and_the_reader_as_file_objects(tmp_path: Path) -> None:
    seal = sealfile.task_seal(TASK)
    path = tmp_path / "f"
    out = sealfile.open_write(path, seal)
    assert (out.writable(), out.seekable()) == (True, False)
    out.write(b"abc")
    assert out.tell() == 3
    out.close()
    out.close()  # a second close does nothing
    with pytest.raises(ValueError, match="closed"):
        out.write(b"x")
    source = sealfile.open_read(path, seal)
    with pytest.raises(ValueError, match="negative"):
        source.seek(-1)
    assert source.seek(100) == 100
    assert source.read() == b""  # past the end
    source.close()
    source.close()


class Watched:
    """Stands before the raw file and the cipher of an open writer: notes the index of every segment sealed and runs
    `before` ahead of each write to the disk."""

    def __init__(self, out: Any, before: Callable[[], None]) -> None:
        self.raw, self.aead, self.before = out._raw, out._aead, before
        self.indexes: list[int] = []
        out._raw = out._aead = self

    def encrypt(self, nonce: bytes, data: bytes, aad: bytes) -> bytes:
        self.indexes.append(int.from_bytes(nonce, "big"))
        return bytes(self.aead.encrypt(nonce, data, aad))

    def write(self, data: bytes) -> int:
        self.before()
        return int(self.raw.write(data))

    def close(self) -> None:
        self.raw.close()


@pytest.mark.parametrize("second", ["close", "write"])
def test_two_threads_on_one_writer_never_use_an_index_twice(tmp_path: Path, second: str) -> None:
    """A write whose awaiting call was cancelled goes on in its pool thread; a close or a write from another thread
    waits for it. Without that both sealed a segment with the same index: one key and nonce for two contents, in a file
    that opens no more."""
    seal = sealfile.task_seal(TASK)
    path = tmp_path / "f"
    data, more = os.urandom(2 * sealfile.SEGMENT + 7), b"" if second == "close" else os.urandom(sealfile.SEGMENT)
    begun, go = threading.Event(), threading.Event()

    def slowed() -> None:
        if not begun.is_set():
            begun.set()
            go.wait(5.0)

    out = sealfile.open_write(path, seal)
    watched = Watched(out, slowed)
    with ThreadPoolExecutor(2) as pool:
        writing = pool.submit(out.write, data)
        assert begun.wait(5.0)
        other: Future[Any] = pool.submit(out.close) if second == "close" else pool.submit(out.write, more)
        with pytest.raises(TimeoutError):
            other.result(0.2)  # it waits
        go.set()
        assert writing.result(5.0) == len(data)
        other.result(5.0)
    out.close()
    assert watched.indexes == list(range(len(watched.indexes)))
    assert sealfile.read_bytes(path, seal) == data + more


def test_nothing_is_sealed_after_a_write_that_failed(tmp_path: Path) -> None:
    """A segment that did not reach the disk (a full one) has used its index: the close seals nothing under it again,
    says that the file is not whole, and the file does not open."""
    seal = sealfile.task_seal(TASK)
    path = tmp_path / "f"

    def full() -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    out = sealfile.open_write(path, seal)
    watched = Watched(out, full)
    with pytest.raises(OSError, match="No space left"):
        out.write(b"x" * (sealfile.SEGMENT + 1))
    with pytest.raises(OSError, match="an earlier write") as refused:
        out.close()
    assert refused.value.errno == errno.ENOSPC
    assert out.closed
    assert watched.raw.closed
    assert watched.indexes == [0]
    with pytest.raises(CryptoError):
        sealfile.read_bytes(path, seal)


@pytest.mark.parametrize("error", [RuntimeError("cipher"), OSError("no number")], ids=["no-os-error", "no-number"])
def test_a_write_that_failed_without_an_error_number_counts_as_an_io_error(tmp_path: Path, error: Exception) -> None:
    """A segment that failed for another reason than the system's, or without its number: the close says `EIO`."""
    path = tmp_path / "f"

    def failing() -> None:
        raise error

    out = sealfile.open_write(path, sealfile.task_seal(TASK))
    watched = Watched(out, failing)
    with pytest.raises(type(error), match=str(error)):
        out.write(b"x" * (sealfile.SEGMENT + 1))
    with pytest.raises(OSError, match="an earlier write") as refused:
        out.close()
    assert refused.value.errno == errno.EIO
    assert watched.indexes == [0]


def test_a_refusal_carries_no_context(tmp_path: Path) -> None:
    """`crypto.errors.fail`: a refusal is raised outside the `except` block, so it holds nothing of the input."""
    seal = sealfile.task_seal(TASK)
    path = tmp_path / "f"
    sealfile.write_bytes(path, b"content", seal)
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 1
    path.write_bytes(bytes(raw))
    with pytest.raises(CryptoError) as refused:
        sealfile.read_bytes(path, seal)
    assert refused.value.__context__ is None


def test_sizes_no_writer_makes_are_refused(tmp_path: Path) -> None:
    seal = sealfile.task_seal(TASK)
    sealed = tmp_path / "sealed"
    sealfile.write_bytes(sealed, b"", seal)
    header = len(sealed.read_bytes()) - sealfile.TAG
    whole = sealfile.SEGMENT + sealfile.TAG
    for name, body in (("short", 5), ("empty_last", whole + sealfile.TAG)):
        path = tmp_path / name
        path.write_bytes(sealed.read_bytes()[:header] + bytes(body))
        with pytest.raises(CryptoError):
            sealfile.plain_size(path, seal)
    plain = tmp_path / "plain"
    plain.write_bytes(b"not sealed at all")
    with pytest.raises(CryptoError):  # no header
        sealfile.plain_size(plain, seal)
    assert sealfile.plain_size(plain, None) == len(b"not sealed at all")


def test_no_opener_follows_a_symbolic_link(tmp_path: Path) -> None:
    seal = sealfile.task_seal(TASK)
    target = tmp_path / "target"
    sealfile.write_bytes(target, b"content", seal)
    link = tmp_path / "link"
    link.symlink_to(target)
    for call in (
        lambda: sealfile.plain_size(link, seal),
        lambda: sealfile.read_bytes(link, seal),
        lambda: sealfile.write_bytes(link, b"x", seal),
    ):
        with pytest.raises(OSError, match="symbolic link"):
            call()


def test_a_writer_that_cannot_start_closes_its_file(tmp_path: Path) -> None:
    before = len(os.listdir("/proc/self/fd"))
    with pytest.raises(CryptoError):  # a task key that is not 32 bytes: the file key cannot be wrapped
        sealfile.open_write(tmp_path / "f", sealfile.Seal(TASK, b"short"))
    assert len(os.listdir("/proc/self/fd")) == before


def test_forget_drops_every_binding_of_the_task(tmp_path: Path) -> None:
    seal, other = sealfile.task_seal(TASK), sealfile.task_seal(OTHER)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    sealfile.bind(tmp_path / "a", seal)
    sealfile.bind(tmp_path / "b", other)
    try:
        sealfile.forget(TASK)
        assert sealfile.seal_for(tmp_path / "a" / "f") is None
        assert sealfile.seal_for(tmp_path / "b" / "f") == other
    finally:
        sealfile.unbind(tmp_path / "b")


def test_a_cached_chunk_is_sealed_with_the_task_key_and_one_cached_before_reads_as_it_is(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "contexts")
    object_id, old = "0193000a-0000-7000-8000-0000000000b1", "0193000a-0000-7000-8000-0000000000b2"
    cache.write_chunk(TASK, object_id, 0, b"plain chunk content")
    stored = (cache.directory(object_id) / "0").read_bytes()
    assert stored.startswith(cache_module.MAGIC)
    assert b"plain chunk content" not in stored
    assert cache.read_chunk(TASK, object_id, 0) == b"plain chunk content"
    assert cache.read_chunk(OTHER, object_id, 0) is None  # another task's key does not open it
    cache.directory(old).mkdir(parents=True)
    (cache.directory(old) / "0").write_bytes(b"nonce and ciphertext of before")  # no prefix: cached before
    assert cache.read_chunk(TASK, old, 0) == b"nonce and ciphertext of before"
    assert taskkeys.current().destroy(TASK)
    assert cache.read_chunk(TASK, object_id, 0) is None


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
