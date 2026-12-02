"""U-RUN-profile (host): the runner's profile of itself through `sudo -n` and the root wrapper (05-runner.md section
5.6, ADR-465): the command line, bounded output and time, and no local variables."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from typing import Any

import pytest

from agent_guest import profiler
from agent_guest.profiler import Options
from agent_runner.profiling import host


def test_the_command_runs_only_the_wrapper_through_sudo() -> None:
    record = Options("record", 20, 250, ("threads", "subprocesses"))
    assert host.command(record) == [
        "/usr/bin/sudo",
        "-n",
        host.WRAPPER,
        "record",
        "20",
        "250",
        "--threads",
        "--subprocesses",
    ]
    assert host.command(Options("dump"), "/w") == ["/usr/bin/sudo", "-n", "/w", "dump"]


class Stream:
    def __init__(self, parts: Sequence[bytes], delay: float = 0.0) -> None:
        self.parts = list(parts)
        self.delay = delay

    async def read(self, _size: int) -> bytes:
        await asyncio.sleep(self.delay)
        return self.parts.pop(0) if self.parts else b""


class Process:
    def __init__(
        self, parts: Sequence[bytes], code: int = 0, delay: float = 0.0, kill_error: type[Exception] | None = None
    ) -> None:
        self.stdout = Stream(parts, delay)
        self.code = code
        self.returncode: int | None = None
        self.killed = False
        self.kill_error = kill_error

    async def wait(self) -> int:
        self.returncode = -9 if self.killed else self.code
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        if self.kill_error is not None:
            raise self.kill_error


def spawning(process: Process | Exception) -> tuple[Any, list[list[str]]]:
    seen: list[list[str]] = []

    async def run(argv: Sequence[str]) -> Process:
        seen.append(list(argv))
        if isinstance(process, Exception):
            raise process
        return process

    return run, seen


def test_the_output_of_the_wrapper_is_the_profile() -> None:
    run, seen = spawning(Process([b'{"a":', b"1}"]))
    assert asyncio.run(host.capture(Options("record", 1), run=run)) == b'{"a":1}'
    assert seen[0][:4] == ["/usr/bin/sudo", "-n", host.WRAPPER, "record"]


@pytest.mark.parametrize(
    ("process", "code"),
    [
        (Process([b"x"], code=1), "failed"),
        (OSError("no sudo"), "failed"),
    ],
)
def test_a_wrapper_that_fails_or_cannot_start_is_failed(process: Any, code: str) -> None:
    run, _seen = spawning(process)
    with pytest.raises(profiler.ProfileError) as raised:
        asyncio.run(host.capture(Options("dump"), run=run))
    assert raised.value.code == code


@pytest.mark.parametrize("kill_error", [None, ProcessLookupError, PermissionError])
def test_a_wrapper_that_does_not_end_is_killed(
    monkeypatch: pytest.MonkeyPatch, kill_error: type[Exception] | None
) -> None:
    monkeypatch.setattr(profiler, "GRACE_SECONDS", 0.05)
    process = Process([b"x"], delay=1.0, kill_error=kill_error)
    run, _seen = spawning(process)
    with pytest.raises(profiler.ProfileError) as raised:
        asyncio.run(host.capture(Options("dump"), run=run))
    assert (raised.value.code, process.killed) == ("timeout", True)


def test_an_output_beyond_the_bound_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiler, "MAX_OUTPUT_BYTES", 3)
    process = Process([b"ab", b"cd"])
    run, _seen = spawning(process)
    with pytest.raises(profiler.ProfileError) as raised:
        asyncio.run(host.capture(Options("dump"), run=run))
    assert (raised.value.code, process.killed) == ("too_large", True)


def test_spawn_starts_a_process_with_its_output_piped() -> None:
    async def main() -> bytes:
        process = await host.spawn([sys.executable, "-c", "print('ok')"])
        data = await process.stdout.read()
        await process.wait()
        return bytes(data)

    assert asyncio.run(main()) == b"ok\n"
