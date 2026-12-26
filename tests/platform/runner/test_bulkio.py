"""U-RUN-bulkio (HOT-49): the bulk file work of the daemon runs in a thread pool of its own that grows with the load
(review of HOT-43), never in the event loop's thread."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import threading
import time
import weakref
from collections import Counter
from collections.abc import AsyncGenerator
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


def test_a_file_sink_writes_through_a_file_its_caller_opened(tmp_path: Path) -> None:
    """A file opened by the caller (ADR-865: `O_EXCL | O_NOFOLLOW`, never by its name again) is written, left open."""
    with (tmp_path / "own.bin").open("w+b") as handle:

        async def body() -> None:
            async with bulkio.FileSink(handle) as sink:
                await sink.write(b"through the descriptor")

        asyncio.run(body())
        assert not handle.closed
        handle.seek(0)
        assert handle.read() == b"through the descriptor"
    bulkio.shutdown()


def test_read_chunks_scratch_dir_and_run(tmp_path: Path) -> None:
    source = tmp_path / "in.bin"
    source.write_bytes(b"0123456789")

    async def body() -> tuple[list[bytes], list[bytes], Path, str]:
        pieces = [piece async for piece in bulkio.read_chunks(source, 4)]
        whole = [piece async for piece in bulkio.read_chunks(source)]
        async with bulkio.scratch_dir(tmp_path, None) as scratch:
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


def test_all_transfers_share_the_places_of_a_pass_and_everything_else_runs_in_every_pass() -> None:
    """2026-12-26: with 30 transfers at once every pass of the loop did the work of 30, and the steps of the sessions
    waited that long each time. However many transfers run, a pass takes `PASS_BYTES` of them, in the order they
    came, and a large piece is cut so that no transfer takes the turns of the others."""
    transfers, pieces = 30, 4
    per_pass = bulkio.PASS_BYTES // bulkio.TURN_BYTES

    async def body() -> tuple[list[tuple[int, int]], int]:
        passes = 0
        taken: list[tuple[int, int]] = []  # (pass, transfer) of every piece

        async def source() -> AsyncGenerator[bytes]:
            yield bytes(pieces * bulkio.TURN_BYTES)

        async def transfer(number: int) -> None:
            async for piece in bulkio.in_turn(source()):
                assert len(piece) == bulkio.TURN_BYTES
                taken.append((passes, number))

        running = [asyncio.ensure_future(transfer(number)) for number in range(transfers)]
        while not all(task.done() for task in running):
            await asyncio.sleep(0)  # a step of a session: one pass each
            passes += 1
        await asyncio.gather(*running)
        return taken, passes

    taken, passes = asyncio.run(body())
    assert len(taken) == transfers * pieces
    assert max(Counter(number for number, _ in taken).values()) <= per_pass
    assert passes >= transfers * pieces // per_pass
    # first come, first served: no transfer waits for its first piece behind one that came later
    assert list(dict.fromkeys(number for _, number in taken)) == list(range(transfers))


def test_a_transfer_alone_never_waits_for_a_turn() -> None:
    async def body() -> int:
        passes = 0

        async def count() -> None:
            nonlocal passes
            while True:
                await asyncio.sleep(0)
                passes += 1

        counting = asyncio.ensure_future(count())
        await asyncio.sleep(0)
        before = passes
        for _ in range(bulkio.PASS_BYTES // bulkio.TURN_BYTES):
            await bulkio.turn(bulkio.TURN_BYTES)  # a free place: not even one pass goes by
        assert passes == before
        await bulkio.turn(1)  # the places of this pass are taken: the next pass has one
        waited = passes - before
        counting.cancel()
        return waited

    assert asyncio.run(body()) <= 2


def test_a_small_piece_counts_as_the_steps_it_costs() -> None:
    async def taken_at_once(small_pieces: int) -> bool:
        # made before the places are taken, so it runs in this pass, before the places are free again
        one_more = asyncio.ensure_future(bulkio.turn(1))
        for _ in range(small_pieces):
            await bulkio.turn(1)
        await asyncio.sleep(0)
        done = one_more.done()
        await one_more
        return done

    places = bulkio.PASS_BYTES // bulkio.PIECE_COST
    assert asyncio.run(taken_at_once(places - 1)) is True
    assert asyncio.run(taken_at_once(places)) is False


def test_pieces_of_mixed_sizes_never_take_more_than_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """A piece that no longer fits waits for the next pass and keeps its place; one larger than a pass goes alone."""
    small, full = bulkio.PIECE_COST, bulkio.TURN_BYTES
    sizes = [full] * 7 + [small, full, small, 2 * bulkio.PASS_BYTES, small, full]
    passes: list[list[int]] = [[]]
    real = bulkio._Turns.next_pass

    def next_pass(self: bulkio._Turns, loop: asyncio.AbstractEventLoop) -> None:
        passes.append([])
        real(self, loop)

    monkeypatch.setattr(bulkio._Turns, "next_pass", next_pass)

    async def take(size: int) -> None:
        await bulkio.turn(size)
        passes[-1].append(size)

    async def body() -> None:
        await asyncio.gather(*(take(size) for size in sizes))

    asyncio.run(body())
    taken = [found for found in passes if found]
    assert taken == [[full] * 7 + [small], [full, small], [2 * bulkio.PASS_BYTES], [small, full]]
    assert all(sum(found) <= bulkio.PASS_BYTES or len(found) == 1 for found in taken)


def test_a_file_sink_uses_up_its_turn_piece_by_piece(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream out of a guest comes in pieces of 8 KiB on macOS: one turn each gave it an eighth of the others."""
    turns: list[int] = []

    async def turn(size: int) -> None:
        turns.append(size)

    monkeypatch.setattr(bulkio, "turn", turn)

    async def body() -> None:
        async with bulkio.FileSink(tmp_path / "out.bin") as sink:
            for _ in range(16):
                await sink.write(bytes(8 * 1024))
            assert turns == [bulkio.TURN_BYTES] * 2
            await sink.write(bytes(3 * bulkio.TURN_BYTES))  # larger than a turn: counted in full
            assert turns[2:] == [3 * bulkio.TURN_BYTES]

    asyncio.run(body())
    assert (tmp_path / "out.bin").stat().st_size == 5 * bulkio.TURN_BYTES
    bulkio.shutdown()


def test_a_cancelled_transfer_leaves_its_place_to_the_next() -> None:
    async def body() -> list[str]:
        order: list[str] = []

        async def wait(name: str) -> None:
            await bulkio.turn(1)
            order.append(name)

        # made before the places are taken: all three wait for a place in this pass, and the second is cancelled there
        waiting = [asyncio.ensure_future(wait(name)) for name in ("a", "b", "c")]
        asyncio.get_running_loop().call_soon(waiting[1].cancel)
        for _ in range(bulkio.PASS_BYTES // bulkio.TURN_BYTES):
            await bulkio.turn(bulkio.TURN_BYTES)
        async with asyncio.timeout(5):
            await asyncio.gather(*waiting, return_exceptions=True)
            await bulkio.turn(1)  # and the places are free again afterwards
        return order

    assert asyncio.run(body()) == ["a", "c"]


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
    eight streams at once: after each round the process holds at most four threads per stream more than before (not
    a peak within a round: the leak showed in the count after each round), and once the steps are done the idle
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
    assert _settled(baseline) <= baseline  # the idle threads ended by themselves (another test's may have ended too)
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


class Payload:
    """An argument or a result of a step that can be watched with a weak reference."""


def test_a_waiting_thread_keeps_no_step_it_ran() -> None:
    """Review 2 of this change: the first step of a thread was its `Thread` argument, which the thread keeps for its
    whole life - with the step's arguments and result (a 1 MiB piece of a `FileSink`). Neither the first step of a
    thread nor a later one stays referenced while the thread waits."""
    pool = bulkio.GrowingPool("test-pool", idle_s=60.0)
    refs = []
    for _ in range(2):  # the step that starts the thread, then a step handed to the waiting thread
        argument, result = Payload(), Payload()
        refs += [weakref.ref(argument), weakref.ref(result)]
        assert pool.submit(lambda given, kept=result: (given, kept), argument).result(timeout=5)[0] is argument
        del argument, result
        _waiting(pool, 1)
        gc.collect()
    assert len(pool.threads) == 1
    assert [ref() for ref in refs] == [None, None, None, None]
    pool.shutdown()


def _waiting(pool: bulkio.GrowingPool, count: int) -> None:
    deadline = time.monotonic() + 5
    while pool.idle != count and time.monotonic() < deadline:
        time.sleep(0.005)
    assert pool.idle == count


def test_a_step_handed_right_after_the_wait_timed_out_is_run_by_that_thread() -> None:
    """The thread's wait times out while the test holds the pool's lock; the step submitted before the thread gets
    the lock is still handed to it and run - no second thread, no lost step."""
    pool = bulkio.GrowingPool("test-pool", idle_s=0.05)
    first = pool.submit(threading.current_thread).result(timeout=5)
    _waiting(pool, 1)
    with pool.lock:
        time.sleep(0.3)  # the wait of the thread times out; it waits for the lock now
        handed = pool.submit(threading.current_thread)
        assert pool.idle == 0
    assert handed.result(timeout=5) is first
    assert len(pool.threads) <= 1
    pool.shutdown()
    assert pool.threads == set()


def test_after_a_burst_a_trickle_of_single_steps_keeps_one_thread() -> None:
    """Review 1 of this change: with one shared queue a steady trickle of single steps spread over every idle thread
    and kept a burst's threads alive for ever. The thread that waited the shortest takes the next step, so the others
    reach their idle time and end."""
    pool = bulkio.GrowingPool("test-pool", idle_s=1.0)
    burst = 40
    gate = threading.Barrier(burst + 1, timeout=10)
    started = [pool.submit(gate.wait) for _ in range(burst)]
    gate.wait()
    for future in started:
        future.result(timeout=5)
    assert len(pool.threads) == burst
    deadline = time.monotonic() + 3.5
    while time.monotonic() < deadline:  # a step every 10 ms: each of 40 threads would get one every 0.4 s
        pool.submit(time.sleep, 0.001).result(timeout=5)
        time.sleep(0.01)
    assert len(pool.threads) <= 2
    pool.shutdown()
    assert pool.threads == set()


def test_shutdown_cancels_a_handed_step_and_ends_waiting_and_busy_threads() -> None:
    pool = bulkio.GrowingPool("test-pool", idle_s=5.0)
    gate = threading.Barrier(4, timeout=10)
    started = [pool.submit(gate.wait) for _ in range(3)]
    gate.wait()
    for future in started:
        future.result(timeout=5)
    _waiting(pool, 3)
    release = threading.Event()
    busy = pool.submit(release.wait, 10)  # one thread runs it until `release`; two wait
    _waiting(pool, 2)
    deadline = time.monotonic() + 5
    while not busy.running() and time.monotonic() < deadline:  # taken by its thread, no longer only handed
        time.sleep(0.005)
    assert busy.running()
    with pool.lock:  # the thread a step is handed to cannot take it before the lock is free
        handed = pool.submit(int, "3")
        assert pool.idle == 1
        pool.shutdown(wait=False, cancel_futures=True)
        assert handed.cancelled()  # handed, not started: cancelled; its thread skips it
        assert pool.idle == 0  # the last waiting thread is woken to end
        pool.shutdown(wait=False, cancel_futures=True)  # again: nothing changes
        with pytest.raises(RuntimeError, match="after shutdown"):
            pool.submit(int)
    release.set()
    assert busy.result(timeout=5) is True  # a busy thread ends its step and then ends itself
    pool.shutdown(wait=True)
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
