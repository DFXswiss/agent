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


class Process:
    """`sudo` running the wrapper: its output (`parts`, then the end once `ended`), its exit code, and how it takes the
    signals - `obeys` names the signals that end it (`term`, `kill`), `refuses` the ones that cannot be sent."""

    def __init__(
        self,
        parts: Sequence[bytes],
        code: int = 0,
        *,
        ends: bool = True,
        obeys: Sequence[str] = ("term", "kill"),
        refuses: dict[str, type[Exception]] | None = None,
    ) -> None:
        self.parts = list(parts)
        self.code = code
        self.returncode: int | None = None
        self.ended = asyncio.Event()
        if ends:
            self.ended.set()
        self.obeys = set(obeys)
        self.refuses = refuses or {}
        self.sent: list[str] = []
        self.stdout = self

    async def read(self, _size: int) -> bytes:
        if self.parts:
            return self.parts.pop(0)
        await self.ended.wait()
        return b""

    async def wait(self) -> int:
        await self.ended.wait()
        self.returncode = self.code if not self.sent else -15
        return self.returncode

    def _signal(self, name: str) -> None:
        self.sent.append(name)
        if name in self.refuses:
            raise self.refuses[name]
        if name in self.obeys:
            self.ended.set()

    def terminate(self) -> None:
        self._signal("term")

    def kill(self) -> None:
        self._signal("kill")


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


@pytest.mark.parametrize(
    ("obeys", "refuses", "sent"),
    [
        (("term",), {}, ["term"]),  # sudo forwards SIGTERM to the wrapper, which ends with its py-spy
        (("kill",), {}, ["term", "kill"]),  # SIGTERM changes nothing: SIGKILL to sudo
        ((), {"term": PermissionError, "kill": ProcessLookupError}, ["term", "kill"]),  # cannot be signalled at all
        ((), {}, ["term", "kill"]),  # nothing ends it: the handler still returns
    ],
)
def test_a_wrapper_that_does_not_end_never_blocks_the_handler(
    monkeypatch: pytest.MonkeyPatch, obeys: tuple[str, ...], refuses: dict[str, type[Exception]], sent: list[str]
) -> None:
    monkeypatch.setattr(profiler, "GRACE_SECONDS", 0.05)
    monkeypatch.setattr(host, "STOP_SECONDS", 0.05)
    process = Process([], ends=False, obeys=obeys, refuses=refuses)
    run, _seen = spawning(process)
    with pytest.raises(profiler.ProfileError) as raised:
        asyncio.run(host.capture(Options("dump"), run=run))
    assert (raised.value.code, process.sent) == ("timeout", sent)


def test_an_output_beyond_the_bound_is_too_large_and_the_rest_is_drained(monkeypatch: pytest.MonkeyPatch) -> None:
    """After `too_large` the rest of the output is read and dropped, so the wrapper's `cat` is never left waiting on
    a full pipe."""
    monkeypatch.setattr(profiler, "MAX_OUTPUT_BYTES", 3)
    monkeypatch.setattr(host, "STOP_SECONDS", 1.0)
    process = Process([b"ab", b"cd", b"ef", b"gh"], ends=False)
    run, _seen = spawning(process)
    with pytest.raises(profiler.ProfileError) as raised:
        asyncio.run(host.capture(Options("dump"), run=run))
    assert (raised.value.code, process.sent, process.parts) == ("too_large", ["term"], [])


def test_spawn_starts_a_process_with_its_output_piped() -> None:
    async def main() -> bytes:
        process = await host.spawn([sys.executable, "-c", "print('ok')"])
        data = await process.stdout.read()
        await process.wait()
        return bytes(data)

    assert asyncio.run(main()) == b"ok\n"
