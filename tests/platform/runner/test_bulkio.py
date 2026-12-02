"""U-RUN-bulkio (HOT-49): the bulk file work of the daemon runs in a thread pool of its own that grows with the load
(review of HOT-43), never in the event loop's thread."""

from __future__ import annotations

import asyncio
import contextlib
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import BinaryIO

import pytest

from agent_runner import bulkio, threads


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
    assert isinstance(first, bulkio.GrowingPool)
    assert first.idle_s == bulkio.IDLE_S

    async def many() -> int:
        # more steps at once than the old fixed pool of 8 had threads: none waits for another to end
        gate = threading.Barrier(12, timeout=10)
        await asyncio.gather(*(bulkio.run(gate.wait) for _ in range(12)))
        return len(first.threads)

    assert asyncio.run(many()) >= 12
    bulkio.shutdown()
    assert bulkio._pool is None
    assert first.threads == set()  # every thread ended with the shutdown
    bulkio.shutdown()  # nothing to end
    second = bulkio.pool()
    assert second is not first
    bulkio.shutdown()


def _settled(baseline: int, timeout: float = 10.0) -> int:
    """The live threads of the process once they are back at `baseline`, or after `timeout`."""
    deadline = time.monotonic() + timeout
    while threading.active_count() > baseline and time.monotonic() < deadline:
        time.sleep(0.02)
    return threading.active_count()


def test_thousands_of_steps_keep_the_threads_bounded_and_they_return_to_the_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-02: the daemon reached macOS's 16 384 threads per process two hours after its start. The pool of this
    module (then a `ThreadPoolExecutor` with a ceiling of 2^20) started a thread for many submits although idle threads
    waited, and kept every thread. Here the leaking path runs at the daemon's own shape - streams that each await one
    small step at a time (`FileSink` writes of `VmShell` output files, `read_chunks`, `run`) - about 38 000 steps from
    eight streams at once: the pool never holds more than a few threads per stream, and once the steps are done the idle
    threads end by themselves (no shutdown) and the process is back at its thread count from before. With the
    `ThreadPoolExecutor` of 2^20 this test failed at its first round with thousands of threads."""
    bulkio.shutdown()  # a pool of an earlier test (with the daemon's idle time) ends first
    monkeypatch.setattr(bulkio, "IDLE_S", 0.2)
    monkeypatch.setattr(bulkio, "PIECE_BYTES", 1)  # every chunk of a sink is one write in the pool
    streams, steps = 8, 2000
    source = tmp_path / "source.bin"
    source.write_bytes(b"x" * 64)
    baseline = threading.active_count()

    async def stream(number: int) -> None:
        async with bulkio.FileSink(tmp_path / f"sink-{number}.bin") as sink:
            for index in range(steps // 4):
                await sink.write(b"y")
                await bulkio.run(len, b"step")
                if index % 8 == 0:
                    async with contextlib.aclosing(bulkio.read_chunks(source, 32)) as chunks:
                        async for _chunk in chunks:
                            pass

    async def rounds() -> list[int]:
        peaks = []
        for _ in range(4):
            await asyncio.gather(*(stream(number) for number in range(streams)))
            peaks.append(threading.active_count() - baseline)
        return peaks

    peaks = asyncio.run(rounds())
    # one step per stream runs at a time; a thread that just ended its step may not wait yet when its stream submits
    # the next one, so a few more threads than streams can exist - never thousands
    assert max(peaks) <= 4 * streams, peaks
    assert _settled(baseline) == baseline  # the idle threads ended by themselves
    assert bulkio.pool().threads == set()
    assert bulkio.pool().idle == 0
    assert (tmp_path / "sink-0.bin").read_bytes() == b"y" * (steps // 4)
    bulkio.shutdown()


def test_a_step_is_handed_to_a_waiting_thread_and_an_idle_thread_ends() -> None:
    pool = bulkio.GrowingPool("test-pool", idle_s=0.2)
    assert pool.submit(threading.current_thread).result(timeout=5).name == "test-pool_0"
    deadline = time.monotonic() + 5
    while pool.idle != 1 and time.monotonic() < deadline:  # the thread waits for the next step
        time.sleep(0.005)
    assert pool.idle == 1
    assert pool.submit(threading.current_thread).result(timeout=5).name == "test-pool_0"  # the same thread
    assert len(pool.threads) == 1
    deadline = time.monotonic() + 5
    while pool.threads and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (pool.threads, pool.idle) == (set(), 0)
    assert pool.submit(threading.current_thread).result(timeout=5).name == "test-pool_1"  # a new one after that
    failing = pool.submit(int, "not a number")
    with pytest.raises(ValueError, match="invalid literal"):
        failing.result(timeout=5)
    pool.shutdown()
    with pytest.raises(RuntimeError, match="after shutdown"):
        pool.submit(int)


class Handover:
    """A queue whose first timed wait times out only after a step was submitted to the pool in the meantime - the race
    of a step that is handed to a thread right when its wait ends."""

    def __init__(self, pool: bulkio.GrowingPool, step: Callable[[], object]) -> None:
        self.inner = pool.queue
        self.pool = pool
        self.step = step
        self.handed: list[Future[object]] = []

    def put(self, item: object) -> None:
        self.inner.put(item)  # type: ignore[arg-type]

    def get_nowait(self) -> object:
        return self.inner.get_nowait()

    def get(self, timeout: float) -> object:
        if not self.handed:
            self.handed.append(self.pool.submit(self.step))  # the pool still counts this thread as waiting
            raise queue.Empty
        return self.inner.get(timeout=timeout)


def test_a_step_handed_over_when_the_wait_ends_is_run_by_that_thread() -> None:
    pool = bulkio.GrowingPool("test-pool", idle_s=5.0)
    handover = Handover(pool, threading.current_thread)
    pool.queue = handover  # type: ignore[assignment]
    first = pool.submit(threading.current_thread).result(timeout=5)
    deadline = time.monotonic() + 5
    while not handover.handed and time.monotonic() < deadline:
        time.sleep(0.005)
    assert handover.handed[0].result(timeout=5) is first  # no second thread: the waiting one took it
    assert len(pool.threads) == 1
    pool.shutdown()
    assert pool.threads == set()


class Gate:
    """A queue whose waits return only after `open`: steps stay queued for a waiting thread."""

    def __init__(self, pool: bulkio.GrowingPool) -> None:
        self.inner = pool.queue
        self.opened = threading.Event()

    def put(self, item: object) -> None:
        self.inner.put(item)  # type: ignore[arg-type]

    def get_nowait(self) -> object:
        return self.inner.get_nowait()

    def get(self, timeout: float) -> object:
        assert self.opened.wait(10)
        return self.inner.get(timeout=timeout)


def _waiting(pool: bulkio.GrowingPool, count: int) -> None:
    deadline = time.monotonic() + 5
    while pool.idle != count and time.monotonic() < deadline:
        time.sleep(0.005)
    assert pool.idle == count


def test_shutdown_cancels_queued_steps_and_ends_waiting_and_busy_threads() -> None:
    pool = bulkio.GrowingPool("test-pool", idle_s=5.0)
    gate = Gate(pool)
    pool.queue = gate  # type: ignore[assignment]
    release = threading.Event()
    pool.submit(lambda: None).result(timeout=5)  # thread 0 waits behind the gate
    _waiting(pool, 1)
    queued = pool.submit(int, "1")  # handed to the waiting thread 0, still queued behind the gate
    busy = pool.submit(release.wait, 10)  # no thread waits any more: thread 1 runs it until `release`
    assert pool.submit(int, "2").result(timeout=5) == 2  # thread 2, which then waits behind the gate as well
    _waiting(pool, 1)
    late = pool.submit(int, "3")  # handed to thread 2: queued
    assert late.cancel()
    assert len(pool.threads) == 3
    pool.shutdown(wait=False, cancel_futures=True)
    assert queued.cancelled()
    assert late.cancelled()
    pool.shutdown(wait=False, cancel_futures=True)  # again: the wake-ups of the first call are drained, not steps
    with pytest.raises(RuntimeError, match="after shutdown"):
        pool.submit(int)
    gate.opened.set()
    release.set()
    assert busy.result(timeout=5) is True
    pool.shutdown(wait=True)
    assert pool.threads == set()


def test_a_cancelled_queued_step_is_skipped_by_its_thread() -> None:
    pool = bulkio.GrowingPool("test-pool", idle_s=5.0)
    gate = Gate(pool)
    pool.queue = gate  # type: ignore[assignment]
    pool.submit(lambda: None).result(timeout=5)
    _waiting(pool, 1)
    skipped = pool.submit(int, "1")
    assert skipped.cancel()
    gate.opened.set()
    after = pool.submit(int, "2")  # thread 0 skipped the cancelled step and waits again, or a new thread runs it
    assert after.result(timeout=5) == 2
    assert skipped.cancelled()
    pool.shutdown()
    assert pool.threads == set()


def test_a_thread_that_cannot_start_fails_the_submit_and_leaves_the_pool_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At the system's limit `Thread.start` raises; the caller gets that error (never a step that waits for ever), it
    is named a thread exhaustion, and the pool keeps working once threads can start again."""
    pool = bulkio.GrowingPool("test-pool", idle_s=5.0)
    real = threading.Thread.start

    def refused(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refused)
    with pytest.raises(RuntimeError, match="can't start new thread") as caught:
        pool.submit(int, "1")
    assert threads.exhausted(caught.value)
    assert (pool.threads, pool.idle) == (set(), 0)
    monkeypatch.setattr(threading.Thread, "start", real)
    assert pool.submit(int, "1").result(timeout=5) == 1
    pool.shutdown()
