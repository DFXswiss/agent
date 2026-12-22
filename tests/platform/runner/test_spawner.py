"""U-RUN-spawner: the runner starts its helper processes through `posix_spawn`, never through `fork`.

`no_fork` (conftest) makes `os.fork` and `subprocess._fork_exec` fail and records every `os.posix_spawn`, so a start
that still works under it went through `posix_spawn`; the first test shows that a default `subprocess.run` does fail
under it. Helpers are real programs (`/bin/sh`, `/bin/cat`, this interpreter); the descriptor test holds a real
PostgreSQL connection, a pipe and a socket open and lists the descriptors the helper has.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import errno
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest

from agent_runner import spawner
from agent_runner.spawner import SpawnRefused

SH = "/bin/sh"
CAT = "/bin/cat"
LIST_DESCRIPTORS = """
import os, sys
found = []
for descriptor in range(3, int(sys.argv[1])):
    try:
        os.fstat(descriptor)
    except OSError:
        continue
    found.append(descriptor)
print(" ".join(map(str, found)))
"""


def test_the_guard_refuses_a_start_that_forks(no_fork: list[str]) -> None:
    """A start `subprocess` makes with `fork` on every supported version (`preexec_fn`) fails under the guard."""
    with pytest.raises(AssertionError, match="fork"):
        subprocess.run([SH, "-c", "true"], preexec_fn=os.getpid, check=False)
    assert no_fork == []


def test_run_goes_through_posix_spawn(no_fork: list[str]) -> None:
    argv = [SH, "-c", 'read line; echo "out:$line"; echo err >&2; exit 5']
    done = spawner.run(argv, input="x\n", capture_output=True, text=True, timeout=20, check=False)
    assert (done.returncode, done.stdout, done.stderr, done.args) == (5, "out:x\n", "err\n", argv)
    assert no_fork == [SH]


def test_run_keeps_check_bytes_and_the_environment(no_fork: list[str]) -> None:
    raw = spawner.run([SH, "-c", 'printf "%s" "$ONLY"'], capture_output=True, env={"ONLY": "value"}, check=True)
    assert raw.stdout == b"value"
    with pytest.raises(subprocess.CalledProcessError):
        spawner.run([SH, "-c", "exit 2"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def test_run_times_out_and_kills_the_child(tmp_path: Path, no_fork: list[str]) -> None:
    """`subprocess.run` kills the child at the time limit and raises. The child writes a marker only after its sleep:
    a child that was not killed would have written it before `run` returned (it waits for the child), so the marker
    is absent exactly when the kill happened (no wall-clock assertion)."""
    marker = tmp_path / "survived"
    with pytest.raises(subprocess.TimeoutExpired):
        spawner.run([SH, "-c", f"sleep 2 >/dev/null 2>&1; : > '{marker}'"], capture_output=True, timeout=0.3)
    with pytest.raises(FileNotFoundError):  # only a missing marker proves the kill (CONTRIBUTING.md, Python versions)
        marker.stat()
    assert no_fork == [SH]


def test_a_bare_name_is_found_on_the_path_of_the_child(tmp_path: Path, no_fork: list[str]) -> None:
    tool = tmp_path / "bin" / "helper-x"
    tool.parent.mkdir()
    tool.write_text('#!/bin/sh\necho "$0 $*"\n', encoding="utf-8")
    tool.chmod(0o755)
    done = spawner.run(["helper-x", "a"], capture_output=True, text=True, env={"PATH": str(tool.parent)})
    # the program is the absolute path on the child's PATH; the argv stays the one given
    assert (done.args, done.stdout) == (["helper-x", "a"], f"{tool} a\n")
    assert no_fork == [str(tool)]
    assert spawner.executable("helper-x", {"PATH": f"{tmp_path}/none:{tool.parent}"}) == str(tool)
    assert spawner.executable("./relative/x") == "./relative/x"


def test_a_relative_path_entry_gives_an_absolute_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = tmp_path / "helper-y"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    assert spawner.executable("helper-y", {"PATH": "."}) == str(tool)


def test_a_missing_program_raises_like_subprocess(tmp_path: Path, no_fork: list[str]) -> None:
    with pytest.raises(FileNotFoundError) as caught:
        spawner.run(["no-such-helper-x"], env={"PATH": str(tmp_path)})
    assert caught.value.filename == "no-such-helper-x"
    with pytest.raises(FileNotFoundError):
        spawner.run([str(tmp_path / "missing")], capture_output=True)
    assert no_fork == [str(tmp_path / "missing")]


def test_start_goes_through_posix_spawn(no_fork: list[str]) -> None:
    async def scenario() -> tuple[int, bytes]:
        process = await spawner.start([CAT], stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=16)
        out, _ = await process.communicate(b"through posix_spawn")
        return int(process.returncode or 0), out

    assert asyncio.run(scenario()) == (0, b"through posix_spawn")
    assert no_fork == [CAT]


def test_start_prepares_off_the_event_loop(monkeypatch: pytest.MonkeyPatch, no_fork: list[str]) -> None:
    """The descriptor discovery of `start` runs in a worker thread: it waits for a callback that only the running event
    loop can deliver. Prepared on the loop's own thread, the callback could never run and the wait would end unset at
    its safety bound (no wall-clock assertion: the outcome is the handshake, not a duration)."""
    real = spawner.seal
    released = threading.Event()
    handshakes: list[bool] = []

    def waiting(fd_dir: str) -> int:
        handshakes.append(released.wait(10))
        return real(fd_dir)

    monkeypatch.setattr(spawner, "seal", waiting)

    async def scenario() -> int:
        asyncio.get_running_loop().call_soon(released.set)
        process = await spawner.start([CAT], stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL)
        return await process.wait()

    assert asyncio.run(scenario()) == 0
    assert handshakes == [True]
    assert no_fork == [CAT]


def test_start_never_waits_for_a_blocked_default_pool(no_fork: list[str]) -> None:
    """Long `limactl` calls could hold every thread of the event loop's default pool, and every `limactl shell`
    (readiness probes, CI transfers and polls, session jobs) would wait for one of them to prepare its start. Here the
    only thread of the default pool is held until the start is done; the start is prepared in its own pool. Red before:
    the preparation waited for the held thread and the start ran into its bound."""

    async def scenario() -> int:
        asyncio.get_running_loop().set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=1))
        started, release = threading.Event(), threading.Event()

        def hold() -> None:
            started.set()
            release.wait(30)

        held = asyncio.ensure_future(asyncio.to_thread(hold))
        while not started.is_set():  # the only thread of the default pool is taken before the start
            await asyncio.sleep(0.01)
        try:
            process = await asyncio.wait_for(
                spawner.start(
                    [SH, "-c", "exit 3"], stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL
                ),
                10,
            )
            return await process.wait()
        finally:
            release.set()
            await held

    assert asyncio.run(scenario()) == 3
    assert no_fork == [SH]


def test_start_can_kill_a_child(no_fork: list[str]) -> None:
    async def scenario() -> int:
        process = await spawner.start(
            [SH, "-c", "exec sleep 30"], stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(process.wait(), 0.2)
        process.kill()
        return await process.wait()

    assert asyncio.run(scenario()) == -9
    assert no_fork == [SH]


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"cwd": "/"}, "cwd"),
        ({"start_new_session": True}, "start_new_session"),
        ({"pass_fds": (5,)}, "pass_fds"),
        ({"preexec_fn": os.getpid}, "preexec_fn"),
        ({"process_group": 0}, "process_group"),
        ({"umask": 0o22}, "umask"),
        ({"user": 0}, "user"),
        ({"group": 0}, "group"),
        ({"extra_groups": [0]}, "extra_groups"),
        ({"close_fds": True}, "close_fds"),
        ({"shell": True}, "shell"),
        ({"executable": SH}, "executable"),
        ({"stdin": 0}, "stdin"),
        ({"stdout": 1}, "stdout"),
        ({"stderr": 2}, "stderr"),
        ({"stdin": subprocess.STDOUT}, "stdin"),
        ({"stdout": subprocess.STDOUT}, "stdout"),
        ({"stdin": -4}, "stdin"),
        ({"stdout": -4}, "stdout"),
        ({"stderr": -4}, "stderr"),
        ({"stdout": subprocess.DEVNULL, "stderr": subprocess.STDOUT}, None),
        ({"stderr": subprocess.STDOUT}, "stderr"),
    ],
)
def test_a_start_that_would_fork_is_refused(options: dict[str, object], reason: str | None, no_fork: list[str]) -> None:
    if reason is None:  # stderr follows a stdout of its own: a new descriptor, no fork
        assert spawner.run([SH, "-c", "echo x >&2"], **options).returncode == 0
        assert no_fork == [SH]
        return
    with pytest.raises(SpawnRefused) as caught:
        spawner.run([SH, "-c", "true"], **options)
    assert (caught.value.code, caught.value.name) == ("spawn_refused", reason)
    with pytest.raises(SpawnRefused):
        asyncio.run(spawner.start([SH, "-c", "true"], **options))
    assert no_fork == []


def test_a_standard_stream_of_the_runner_itself_is_refused(tmp_path: Path, no_fork: list[str]) -> None:
    """A file object counts by its descriptor: the runner's own stdout is refused, a file of its own is not."""
    with os.fdopen(1, "wb", closefd=False) as own, pytest.raises(SpawnRefused) as caught:
        spawner.run([SH, "-c", "true"], stdout=own)
    assert caught.value.name == "stdout"
    with pytest.raises(SpawnRefused) as empty:
        spawner.run([])
    assert empty.value.name == "argv"
    assert no_fork == []
    with open(tmp_path / "out.txt", "wb") as target:
        assert spawner.run([SH, "-c", "echo into-file"], stdout=target).returncode == 0
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "into-file\n"
    assert no_fork == [SH]


def test_an_interpreter_without_posix_spawn_is_refused(monkeypatch: pytest.MonkeyPatch, no_fork: list[str]) -> None:
    monkeypatch.setattr(subprocess, "_USE_POSIX_SPAWN", False)
    with pytest.raises(SpawnRefused) as caught:
        spawner.run([SH, "-c", "true"])
    assert caught.value.name == "posix_spawn_unavailable"
    assert no_fork == []


def test_a_closed_standard_descriptor_of_the_runner_is_refused(no_fork: list[str]) -> None:
    """A pipe could land on the free descriptor 0 and make `subprocess` fork: refused instead."""
    saved = os.dup(0)
    try:
        os.close(0)
        with pytest.raises(SpawnRefused) as caught:
            spawner.run([SH, "-c", "true"], stdin=subprocess.DEVNULL)
    finally:
        os.dup2(saved, 0)
        os.close(saved)
    assert caught.value.name == "stdio_closed"
    assert no_fork == []


def test_an_unreadable_descriptor_listing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_fork: list[str]
) -> None:
    monkeypatch.setattr(spawner, "FD_DIR", str(tmp_path / "missing"))
    with pytest.raises(SpawnRefused) as caught:
        spawner.run([SH, "-c", "true"])
    assert caught.value.name == "descriptors_unreadable"
    assert no_fork == []


def test_a_descriptor_that_cannot_be_sealed_is_refused(monkeypatch: pytest.MonkeyPatch, no_fork: list[str]) -> None:
    """Only a descriptor closed in the meantime (`EBADF`) may be skipped; another failure would leave it inheritable."""
    read, write = os.pipe()
    real = os.set_inheritable

    def interrupted(descriptor: int, inheritable: bool) -> None:
        if descriptor == read:
            raise OSError(errno.EINTR, "interrupted")
        real(descriptor, inheritable)

    try:
        os.set_inheritable(read, True)
        monkeypatch.setattr(os, "set_inheritable", interrupted)
        with pytest.raises(SpawnRefused) as caught:
            spawner.run([SH, "-c", "true"])
        assert caught.value.name == "descriptors_unreadable"
        assert no_fork == []
    finally:
        os.close(read)
        os.close(write)


def test_seal_skips_the_standard_and_closed_descriptors(tmp_path: Path) -> None:
    listing = tmp_path / "fd"
    listing.mkdir()
    read, write = os.pipe()
    try:
        os.set_inheritable(read, True)
        for name in ("0", "1", "2", str(read), str(write), "999999"):
            (listing / name).touch()
        inherited = os.get_inheritable(0)
        assert spawner.seal(str(listing)) == 1
        assert (os.get_inheritable(read), os.get_inheritable(write), os.get_inheritable(0)) == (False, False, inherited)
    finally:
        os.close(read)
        os.close(write)


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A device-wide bound of one process with a short wait; the lines the refusals log."""
    lines: list[str] = []
    monkeypatch.setattr(spawner, "RUNNING", spawner.Running(1))
    monkeypatch.setattr(spawner, "RUNNING_WAIT_S", 0.2)
    monkeypatch.setattr(spawner, "log", lines.append)
    return lines


def test_a_start_beyond_the_bound_waits_and_is_refused_visibly(bound: list[str], no_fork: list[str]) -> None:
    """2026-12-22: a production runner device's directory service answered no lookup, every helper of the runner hung
    in one, and the samplers and passes kept starting new ones without any bound (red before: the start below ran).
    With the bound full a start waits at most `RUNNING_WAIT_S`, starts nothing and is refused with a closed code and
    a log line; the place freed, the next start runs."""
    assert spawner.RUNNING.hold(0)
    with pytest.raises(SpawnRefused) as caught:
        spawner.run([SH, "-c", "true"])
    assert (caught.value.code, caught.value.name) == ("spawn_refused", "process_limit")
    with pytest.raises(SpawnRefused):
        asyncio.run(spawner.start([CAT], stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL))
    with pytest.raises(SpawnRefused):
        spawner.run([])
    assert no_fork == []
    assert bound == [
        "runner.spawn refused reason=process_limit running=1 limit=1 program=sh",
        "runner.spawn refused reason=process_limit running=1 limit=1 program=cat",
        "runner.spawn refused reason=process_limit running=1 limit=1 program=-",
    ]
    spawner.RUNNING.unhold()
    assert spawner.run([SH, "-c", "exit 4"]).returncode == 4
    assert spawner.RUNNING.count() == 0
    assert no_fork == [SH]


def test_a_started_process_holds_its_place_until_it_exited(bound: list[str], no_fork: list[str]) -> None:
    """A process of `start` holds its place until the event loop saw it exit; a start waiting for the place gets it
    then, within its wait, and a thread of `run` too."""

    async def scenario() -> tuple[int, int, int]:
        first = await spawner.start([SH, "-c", "exec sleep 30"], stdin=asyncio.subprocess.DEVNULL)
        assert spawner.RUNNING.count() == 1
        with pytest.raises(SpawnRefused):
            await spawner.start([CAT], stdin=asyncio.subprocess.DEVNULL)
        spawner.RUNNING_WAIT_S = 20.0  # the fixture's monkeypatch restores it
        waiting = asyncio.ensure_future(spawner.start([SH, "-c", "exit 6"], stdin=asyncio.subprocess.DEVNULL))
        await asyncio.sleep(0.1)
        assert not waiting.done()
        first.kill()
        killed = await first.wait()
        second = await waiting
        code = await second.wait()
        threaded = await asyncio.to_thread(spawner.run, [SH, "-c", "exit 7"])
        return killed, code, threaded.returncode

    assert asyncio.run(scenario()) == (-9, 6, 7)
    assert spawner.RUNNING.count() == 0
    assert len(bound) == 1
    assert no_fork == [SH, SH, SH]


def test_a_thread_waiting_for_the_bound_gets_the_freed_place(bound: list[str], no_fork: list[str]) -> None:
    spawner.RUNNING_WAIT_S = 20.0  # the fixture's monkeypatch restores it
    assert spawner.RUNNING.hold(0)
    timer = threading.Timer(0.1, spawner.RUNNING.unhold)
    timer.start()
    try:
        assert spawner.run([SH, "-c", "exit 3"]).returncode == 3
    finally:
        timer.join()
    assert (bound, no_fork, spawner.RUNNING.count()) == ([], [SH], 0)


def test_a_start_that_fails_gives_its_place_back(bound: list[str], tmp_path: Path, no_fork: list[str]) -> None:
    async def missing() -> None:
        await spawner.start([str(tmp_path / "missing")], stdin=asyncio.subprocess.DEVNULL)

    with pytest.raises(FileNotFoundError):
        asyncio.run(missing())
    with pytest.raises(FileNotFoundError):
        spawner.run([str(tmp_path / "missing")])
    assert spawner.RUNNING.count() == 0
    assert bound == []


def test_the_places_and_waits_of_a_closed_event_loop_no_longer_count(bound: list[str]) -> None:
    """A loop that ended without reaping its process holds no place; a wait that is cancelled leaves no entry behind."""

    async def held_and_left() -> object | None:
        return await spawner.RUNNING.hold_async(0)

    assert asyncio.run(held_and_left()) is not None
    assert spawner.RUNNING.count() == 0

    async def cancelled_wait() -> None:
        assert spawner.RUNNING.hold(0)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(spawner.RUNNING.hold_async(20.0), 0.05)
        assert spawner.RUNNING._waiting == []  # red before: the cancelled wait stayed listed

    asyncio.run(cancelled_wait())
    spawner.RUNNING.unhold()
    assert spawner.RUNNING.count() == 0


class _ClosedMeanwhile:
    """A waiting loop that closed between a check and the wakeup: `call_soon_threadsafe` raises as asyncio's does."""

    def is_closed(self) -> bool:
        return False

    def call_soon_threadsafe(self, *_args: object) -> None:
        raise RuntimeError("Event loop is closed")


async def _until(condition: Callable[[], bool], within: float = 20.0) -> None:
    """Poll `condition` every 10 ms; fail the test after `within` seconds instead of spinning."""
    deadline = asyncio.get_running_loop().time() + within
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "the condition did not come within its deadline"
        await asyncio.sleep(0.01)


def test_a_loop_closed_meanwhile_stops_no_wakeup_and_never_raises_into_the_freeing_run(
    bound: list[str], no_fork: list[str], tmp_path: Path
) -> None:
    """A wait of a loop that closed while it was still listed: the `run` that frees the place returns its own result
    (red before: `RuntimeError('Event loop is closed')` out of its `finally`), and the waits listed after it are still
    woken (red before: the wakeups stopped at the closed loop). The freeing process ends only once both waits are
    listed (a flag file), so the order never depends on time."""
    spawner.RUNNING_WAIT_S = 20.0  # the fixture's monkeypatch restores it
    gone = _ClosedMeanwhile()
    flag = tmp_path / "release"
    script = f"i=0; while [ ! -e '{flag}' ] && [ $i -lt 2000 ]; do sleep 0.01; i=$((i+1)); done; exit 5"

    async def scenario() -> tuple[int, bool]:
        freeing = asyncio.ensure_future(asyncio.to_thread(spawner.run, [SH, "-c", script]))
        await _until(lambda: spawner.RUNNING.count() == 1)
        with spawner.RUNNING._condition:
            spawner.RUNNING._waiting.append((gone, asyncio.get_running_loop().create_future()))  # type: ignore[arg-type]
        waiting = asyncio.ensure_future(spawner.RUNNING.hold_async(20.0))
        await _until(lambda: len(spawner.RUNNING._waiting) == 2)
        flag.touch()
        done = await freeing
        token = await waiting
        assert token is not None
        spawner.RUNNING.unhold_async(asyncio.get_running_loop(), token)
        return done.returncode, spawner.RUNNING._waiting == []

    assert asyncio.run(scenario()) == (5, True)
    assert spawner.RUNNING.count() == 0
    assert no_fork == [SH]


def test_a_start_without_streams_inherits_them_like_create_subprocess_exec(
    capfd: pytest.CaptureFixture[str], no_fork: list[str]
) -> None:
    """A stream the caller names not is inherited, as `asyncio.create_subprocess_exec` does (red before: `start` called
    `subprocess_exec`, whose defaults are pipes nobody reads, so the child's line never reached the descriptor)."""

    async def scenario() -> tuple[bool, int]:
        process = await spawner.start([SH, "-c", "echo inherited-out; echo inherited-err >&2"])
        missing = (process.stdin, process.stdout, process.stderr) == (None, None, None)
        return missing, await process.wait()

    assert asyncio.run(scenario()) == (True, 0)
    captured = capfd.readouterr()
    assert "inherited-out" in captured.out
    assert "inherited-err" in captured.err
    assert no_fork == [SH]


def test_the_refusal_line_goes_to_the_standard_error(capsys: pytest.CaptureFixture[str]) -> None:
    spawner._write_log("runner.spawn refused reason=process_limit")
    line = capsys.readouterr().err
    assert line.startswith("ts=")
    assert line.endswith(" runner.spawn refused reason=process_limit\n")


def _listing(output: str) -> list[int]:
    return [int(word) for word in output.split()]


def test_a_helper_inherits_no_descriptor_of_the_runner(runner_dsn: str, no_fork: list[str]) -> None:
    """What a runner holds open, every one made inheritable: a pipe, a socket and the socket of a real PostgreSQL
    connection (libpq marks it close-on-exec itself; forced here, as a C library that does not would leave it)."""
    read, write = os.pipe()
    plain = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    conn = psycopg.connect(runner_dsn, autocommit=True)
    conn.execute("SELECT 1")
    held = [read, write, plain.fileno(), conn.pgconn.socket]
    for descriptor in held:
        os.set_inheritable(descriptor, True)
    try:
        bound = str(max(held) + 16)
        argv = [sys.executable, "-I", "-S", "-c", LIST_DESCRIPTORS, bound]
        # the measurement sees them: a plain posix_spawn start without the starter hands them all to the child
        leaked = subprocess.run(argv, capture_output=True, text=True, close_fds=False, check=True)
        assert set(held) <= set(_listing(leaked.stdout))
        done = spawner.run(argv, capture_output=True, text=True, check=True)
        assert _listing(done.stdout) == []

        async def started() -> bytes:
            for descriptor in held:
                os.set_inheritable(descriptor, True)
            process = await spawner.start(argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE)
            out, _ = await process.communicate()
            return out

        assert _listing(asyncio.run(started()).decode()) == []
        assert not any(os.get_inheritable(descriptor) for descriptor in held)
    finally:
        os.close(read)
        os.close(write)
        plain.close()
        conn.close()
    assert no_fork == [sys.executable, sys.executable, sys.executable]
