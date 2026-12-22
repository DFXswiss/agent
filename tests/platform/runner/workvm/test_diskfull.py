"""The full disk of a test or CI VM named at the job's end (`agent_runner.workvm.diskfull`, ADR-1085 addendum of
2026-12-22)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.ci.controller import describe
from agent_runner.workvm import diskfull
from agent_runner.workvm.jobs import ShellResult, WorkVmError


@pytest.mark.parametrize(
    ("stdout", "full"),
    [
        (b"Avail\n0\n4096\n", True),
        (b"Avail\n4096\n0\n", True),
        (b" Avail\n   12345\n   67890\n", False),
        (b"Avail\n0\n", False),  # one line short: not the answer of `ARGV`
        (b"Avail\n-\n0\n", False),
        (b"", False),
    ],
)
def test_full_is_a_file_system_without_an_available_byte(stdout: bytes, full: bool) -> None:
    assert diskfull.full(stdout) is full


def test_the_vm_is_asked_for_its_root_and_its_task_volume() -> None:
    assert diskfull.ARGV == ("df", "--output=avail", "-B1", "/", "/workspace")
    assert diskfull.REASON == "disk_full"
    assert frozenset({"failed", "timed_out"}) == diskfull.ENDS


def test_a_vm_that_does_not_answer_or_fails_the_command_gives_no_reason() -> None:
    async def refused(argv: Any, **_kwargs: Any) -> ShellResult:
        return ShellResult(1, b"Avail\n0\n0\n", False)

    async def silent(argv: Any, **_kwargs: Any) -> ShellResult:
        raise WorkVmError("workvm_unreachable")

    async def full(argv: Any, **kwargs: Any) -> ShellResult:
        assert tuple(argv) == diskfull.ARGV
        assert (kwargs["stdin"], kwargs["timeout"], kwargs["limit"]) == (None, 10.0, 4096)
        return ShellResult(0, b"Avail\n0\n8\n", False)

    async def body() -> tuple[bool, bool, bool]:
        return (
            await diskfull.disk_full(refused),
            await diskfull.disk_full(silent),
            await diskfull.disk_full(full),
        )

    assert asyncio.run(body()) == (False, False, True)


def test_the_status_of_a_check_names_a_full_disk() -> None:
    assert describe("failed", "disk_full", 182_000, None) == "failed in 3m02s (disk_full)"
    assert describe("timed_out", "disk_full", 60_000, None) == "timed out after 1m00s (disk_full)"
    assert describe("failed", None, 182_000, None) == "failed in 3m02s"
    assert describe("timed_out", "lifetime", 60_000, None) == "timed out after 1m00s"
