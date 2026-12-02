"""U-RUN-bulkio (HOT-49): the bulk file work of the daemon runs in a thread pool of its own that grows with the load
(review of HOT-43), never in the event loop's thread."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from pathlib import Path
from typing import BinaryIO

import pytest

from agent_runner import bulkio


class Counting:
    """A file that notes the thread of every write."""

    def __init__(self, inner: BinaryIO, writers: list[str]) -> None:
        self.inner = inner
        self.writers = writers

    def write(self, data: bytes) -> int:
        self.writers.append(threading.current_thread().name)
        return self.inner.write(data)

    def close(self) -> None:
        self.inner.close()


def test_a_file_sink_writes_whole_pieces_in_the_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bulkio, "PIECE_BYTES", 4)
    writers: list[str] = []
    target = tmp_path / "out.bin"

    async def body() -> None:
        async with bulkio.FileSink(target) as sink:
            assert sink.file is not None
            sink.file = Counting(sink.file, writers)  # type: ignore[assignment]
            for chunk in (b"ab", b"cd", b"efg", b"h", b"ij"):
                await sink.write(chunk)

    asyncio.run(body())
    assert target.read_bytes() == b"abcdefghij"
    assert len(writers) == 3  # "abcd", "efgh", the rest "ij" at the end
    assert all(name.startswith("bulk-io") for name in writers)
    bulkio.shutdown()


def test_an_empty_stream_and_a_failed_stream(tmp_path: Path) -> None:
    async def body() -> None:
        async with bulkio.FileSink(tmp_path / "empty") as sink:
            assert sink.file is not None
            await sink.flush(sink.file)  # nothing gathered: nothing written
        with contextlib.suppress(RuntimeError):
            async with bulkio.FileSink(tmp_path / "failed") as sink:
                await sink.write(b"kept in memory")
                raise RuntimeError("the stream broke")

    asyncio.run(body())
    assert (tmp_path / "empty").read_bytes() == b""
    assert (tmp_path / "failed").read_bytes() == b""  # closed without the gathered rest: the caller removes it
    bulkio.shutdown()


def test_read_chunks_scratch_dir_and_run(tmp_path: Path) -> None:
    source = tmp_path / "in.bin"
    source.write_bytes(b"0123456789")

    async def body() -> tuple[list[bytes], list[bytes], Path, str]:
        pieces = [piece async for piece in bulkio.read_chunks(source, 4)]
        whole = [piece async for piece in bulkio.read_chunks(source)]
        async with bulkio.scratch_dir(tmp_path) as scratch:
            (scratch / "a" / "b").mkdir(parents=True)
            (scratch / "a" / "b" / "c").write_bytes(b"x")
            assert scratch.parent == tmp_path
        name = await bulkio.run(lambda: threading.current_thread().name)
        return pieces, whole, scratch, name

    pieces, whole, scratch, name = asyncio.run(body())
    assert pieces == [b"0123", b"4567", b"89"]
    assert whole == [b"0123456789"]
    assert not scratch.exists()
    assert name.startswith("bulk-io")
    bulkio.shutdown()


def test_the_pool_grows_is_kept_and_started_anew_after_its_end() -> None:
    first = bulkio.pool()
    assert first is bulkio.pool()
    assert first._max_workers == bulkio.GROWTH

    async def many() -> int:
        # more steps at once than the old fixed pool of 8 had threads: none waits for another to end
        gate = threading.Barrier(12, timeout=10)
        await asyncio.gather(*(bulkio.run(gate.wait) for _ in range(12)))
        return len(first._threads)

    assert asyncio.run(many()) >= 12
    bulkio.shutdown()
    assert bulkio._pool is None
    bulkio.shutdown()  # nothing to end
    second = bulkio.pool()
    assert second is not first
    bulkio.shutdown()
