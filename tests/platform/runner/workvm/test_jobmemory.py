"""U-RUN-workvm memory timeline of a job (JOB-TIMELINE; `agent_runner.workvm.jobmemory`, 08-monitoring.md section 4.1).

The answers are what `workvm-job memory ID` prints (`tests/platform/images/test_workvm_job.py` runs the helper itself)
and every malformed shape a VM root could print instead.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from agent_runner.workvm import jobmemory, work_cap
from agent_runner.workvm.jobmemory import Timeline
from agent_runner.workvm.jobs import HELPER, ShellResult

JOB = "j-0a1b2c3d4e5f"
SESSION = "01930004-0000-7000-8000-000000000004"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ANSWER: dict[str, Any] = {
    "interval_ms": 5000,
    "step_ms": 5000,
    "started_at": 1764590400000,
    "ended_at": 1764590420000,
    "peak_bytes": 3221225472,
    "oom_kills": 1,
    "samples": [
        [0, 12582912, 7516192768, 0, 0, 4000],
        [5003, 1073741824, 6442450944, 0.0, 0.0, 5_004_000],
        [10000, None, None, None, None, None],
        [15004, 3221225472, 268435456, 42.11, 10.32, 25_000_000],
    ],
}


def result(value: object, code: int = 0, truncated: bool = False) -> ShellResult:
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    return ShellResult(code, data, truncated)


class Shell:
    """`answer` for every call, or `disk` for the disk record of the job when it is given."""

    def __init__(self, answer: ShellResult | BaseException, disk: ShellResult | BaseException | None = None) -> None:
        self.answer = answer
        self.disk = disk
        self.calls: list[tuple[list[str], float, int]] = []

    async def __call__(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        assert stdin is None
        assert out is None
        self.calls.append((list(argv), timeout, limit))
        answer = self.disk if argv[3] == "disk" and self.disk is not None else self.answer
        if isinstance(answer, BaseException):
            raise answer
        return answer


def test_memory_argv_needs_a_job_id() -> None:
    assert jobmemory.memory_argv(JOB) == ["sudo", "-n", HELPER, "memory", JOB]
    with pytest.raises(ValueError, match="rm -rf"):
        jobmemory.memory_argv("j-1; rm -rf /")
    assert jobmemory.disk_argv(JOB) == ["sudo", "-n", HELPER, "disk", JOB]
    with pytest.raises(ValueError, match="rm -rf"):
        jobmemory.disk_argv("j-1; rm -rf /")


def test_a_complete_answer() -> None:
    found = jobmemory.parse(result(ANSWER))
    assert found == Timeline(
        5000,
        5000,
        3221225472,
        1,
        (
            (0, 12582912, 7516192768, 0.0, 0.0, 4000),
            (5003, 1073741824, 6442450944, 0.0, 0.0, 5_004_000),
            (10000, None, None, None, None, None),
            (15004, 3221225472, 268435456, 42.11, 10.32, 25_000_000),
        ),
        1764590400000,
        1764590420000,
    )


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (result(ANSWER, code=2), "exit_2"),
        (result(ANSWER, truncated=True), "invalid"),
        (result(b"\xff"), "invalid"),
        (result(b"not json"), "invalid"),
        (result({"error": "not_found"}), "not_found"),
        (result([1]), "invalid"),
        (result({**ANSWER, "extra": 1}), "invalid"),
        (result({**ANSWER, "interval_ms": 0}), "invalid"),
        (result({**ANSWER, "interval_ms": None}), "invalid"),
        (result({**ANSWER, "interval_ms": 3_600_001, "step_ms": 3_600_001}), "invalid"),
        (result({**ANSWER, "step_ms": 4999}), "invalid"),
        (result({**ANSWER, "step_ms": True}), "invalid"),
        (result({**ANSWER, "step_ms": jobmemory.MAX_STEP_MS + 1}), "invalid"),  # the hub would refuse the item
        (result({**ANSWER, "samples": "x"}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2, 0, 0, 0]] * (jobmemory.MAX_POINTS + 1)}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2, 0, 0]]}), "invalid"),  # a point without the CPU time
        (result({**ANSWER, "samples": [{"t": 0}]}), "invalid"),
        (result({**ANSWER, "samples": [[None, 1, 2, 0, 0, 0]]}), "invalid"),
        (result({**ANSWER, "samples": [[5, 1, 2, 0, 0, 0], [4, 1, 2, 0, 0, 0]]}), "invalid"),
        (result({**ANSWER, "samples": [[0, -1, 2, 0, 0, 0]]}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2.5, 0, 0, 0]]}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2, 100.5, 0, 0]]}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2, 0, True, 0]]}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2, 0, "0", 0]]}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2, 0, 0, -1]]}), "invalid"),
        (result({**ANSWER, "samples": [[0, 1, 2, 0, 0, 0.5]]}), "invalid"),
        (result({**ANSWER, "peak_bytes": -1}), "invalid"),
        (result({**ANSWER, "started_at": "x"}), "invalid"),
        # a time past year 9999 (the session is root in its VM): refused, never an exception at the teardown
        (result({**ANSWER, "started_at": 2**53 - 1}), "invalid"),
        (result({**ANSWER, "ended_at": jobmemory.MAX_TIME_MS + 1}), "invalid"),
    ],
)
def test_anything_else_is_no_timeline(answer: ShellResult, reason: str) -> None:
    assert jobmemory.parse(answer) == reason


def test_nan_is_no_pressure() -> None:
    text = json.dumps({**ANSWER, "samples": [[0, 1, 2, 0, 0, 0]]}).replace("[0, 1, 2, 0, 0, 0]", "[0, 1, 2, NaN, 0, 0]")
    assert jobmemory.parse(result(text.encode())) == "invalid"


def test_a_tiny_pressure_is_rounded() -> None:
    """A VM root can print 1e-50: the pressures are rounded to 4 decimals before the timeline leaves the runner."""
    found = jobmemory.parse(result({**ANSWER, "samples": [[0, 1, 2, 1e-50, 12.345678, 0]]}))
    assert isinstance(found, Timeline)
    assert found.samples == ((0, 1, 2, 0.0, 12.3457, 0),)


def test_fetch_asks_the_helper_with_bounds() -> None:
    shell = Shell(result(ANSWER))
    found = asyncio.run(jobmemory.fetch(shell, JOB))
    assert isinstance(found, Timeline)
    assert shell.calls == [(["sudo", "-n", HELPER, "memory", JOB], jobmemory.FETCH_TIMEOUT, jobmemory.FETCH_LIMIT)]


def remember(
    shell: Shell,
    report: Any,
    lines: list[str],
    ended: datetime | None = None,
    *,
    with_disk: bool = False,
    left: float | None = None,
) -> Timeline | None:
    return asyncio.run(
        jobmemory.remember(
            shell,
            report,
            lines.append,
            job_id=JOB,
            run_id="tr-0a1b2c3d4e5f",
            workvm_id="wvm-0a1b2c3d",
            session_id=SESSION,
            started_at=T0,
            ended_at=ended or T0 + timedelta(seconds=20),
            with_disk=with_disk,
            left=lambda: left,
        )
    )


def test_remember_reports_the_item() -> None:
    sent: list[dict[str, Any]] = []

    async def report(body: dict[str, Any]) -> None:
        sent.append(body)

    lines: list[str] = []
    assert remember(Shell(result(ANSWER)), report, lines) is not None
    assert lines == []
    assert sent == [
        {
            "job_id": JOB,
            "run_id": "tr-0a1b2c3d4e5f",
            "workvm_id": "wvm-0a1b2c3d",
            "session_id": SESSION,
            "started_at": "2026-12-01T12:00:00.000Z",
            "ended_at": "2026-12-01T12:00:20.000Z",
            "interval_ms": 5000,
            "step_ms": 5000,
            "peak_bytes": 3221225472,
            "oom_kills": 1,
            "samples": [list(point) for point in jobmemory.parse(result(ANSWER)).samples],  # type: ignore[union-attr]
        }
    ]
    # an end before the start (a clock that stepped back) is the start
    sent.clear()
    remember(Shell(result(ANSWER)), report, lines, ended=T0 - timedelta(seconds=1))
    assert sent[0]["ended_at"] == sent[0]["started_at"]


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


@pytest.mark.parametrize(
    ("started", "ended", "expected"),
    [
        # the job's own times inside the runner's window: they anchor the offsets
        (T0 + timedelta(seconds=3), T0 + timedelta(seconds=17), ("12:00:03.000", "12:00:17.000")),
        # a VM clock a little behind the host's (within CLOCK_SLACK) still counts
        (T0 - timedelta(seconds=30), T0 + timedelta(seconds=25), ("11:59:30.000", "12:00:25.000")),
        # a job that did not end (lost at teardown): nothing confirms the VM's start, the runner's window for both
        (T0 + timedelta(seconds=3), None, ("12:00:00.000", "12:00:20.000")),
        # a clock the session moved: the runner's window
        (T0 - timedelta(hours=2), T0 + timedelta(hours=2), ("12:00:00.000", "12:00:20.000")),
        (None, None, ("12:00:00.000", "12:00:20.000")),
        # only one of the two inside the window (a VM clock ahead or behind by more than CLOCK_SLACK): never one time
        # of each clock, the runner's window for both
        (T0 + timedelta(seconds=3), T0 + timedelta(seconds=90), ("12:00:00.000", "12:00:20.000")),
        (T0 - timedelta(seconds=90), T0 + timedelta(seconds=17), ("12:00:00.000", "12:00:20.000")),
    ],
)
def test_the_job_s_own_times_anchor_the_timeline(
    started: datetime | None, ended: datetime | None, expected: tuple[str, str]
) -> None:
    answer = {**ANSWER, "started_at": None if started is None else ms(started), "ended_at": None}
    answer["ended_at"] = None if ended is None else ms(ended)
    sent: list[dict[str, Any]] = []

    async def report(body: dict[str, Any]) -> None:
        sent.append(body)

    remember(Shell(result(answer)), report, [])
    assert (sent[0]["started_at"][11:23], sent[0]["ended_at"][11:23]) == expected


def test_a_time_the_platform_cannot_hold_falls_back_to_the_runner_s_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_anchor` never raises: a time `datetime` cannot turn into a date (here: an epoch the platform refuses) leaves
    the runner's window, so `remember` keeps its promise to never raise."""
    timeline = jobmemory.parse(result({**ANSWER, "started_at": jobmemory.MAX_TIME_MS, "ended_at": None}))
    assert not isinstance(timeline, str)

    class Refusing(datetime):
        @classmethod
        def fromtimestamp(cls, *_args: Any, **_kwargs: Any) -> Any:
            raise OverflowError("timestamp out of range for platform time_t")

    monkeypatch.setattr(jobmemory, "datetime", Refusing)
    body = jobmemory.item(
        timeline,
        job_id="j-0a1b2c3d4e5f",
        run_id=None,
        workvm_id="wvm-0a1b2c3d",
        session_id="0193000a-0000-7000-8000-0000000000a2",
        started_at=T0,
        ended_at=T0 + timedelta(seconds=20),
    )
    assert (body["started_at"][11:23], body["ended_at"][11:23]) == ("12:00:00.000", "12:00:20.000")


def test_remember_without_a_reporter_reads_nothing() -> None:
    shell = Shell(result(ANSWER))
    assert remember(shell, None, []) is None
    assert shell.calls == []


async def _report(_body: dict[str, Any]) -> None:
    return None


@pytest.mark.parametrize(
    ("answer", "line"),
    [
        (result({"error": "not_found"}), f"runner.workvm job_memory_missing job_id={JOB} reason=not_found"),
        (result(b"", code=2), f"runner.workvm job_memory_missing job_id={JOB} reason=exit_2"),
        (OSError("gone"), f"runner.workvm job_memory_missing job_id={JOB} reason=error_OSError"),
    ],
)
def test_remember_logs_why_there_is_no_timeline(answer: ShellResult | BaseException, line: str) -> None:
    lines: list[str] = []
    assert remember(Shell(answer), _report, lines) is None
    assert lines == [line]


def test_remember_logs_an_outbox_failure() -> None:
    async def failing(_body: dict[str, Any]) -> None:
        raise RuntimeError("store down")

    lines: list[str] = []
    assert remember(Shell(result(ANSWER)), failing, lines) is None
    assert lines == [f"runner.workvm job_memory_failed job_id={JOB} error=RuntimeError"]


FLUSHES: dict[str, Any] = {"count": 0, "total_ms": 0, "slowest_ms": None, "slowest_at_ms": None}
WRITES: dict[str, Any] = {"count": 410, "total_ms": 2460, "slowest_ms": 187, "slowest_at_ms": 12003}
DISK: dict[str, Any] = {
    "flushes": FLUSHES,
    "writes": WRITES,
    "slow_seconds": 1,
    "stall_ms": 182,
    "stall_at_ms": 11805,
}


def reported(shell: Shell, *, with_disk: bool = True) -> tuple[list[dict[str, Any]], list[str]]:
    """The items `remember` handed on and the lines it logged."""
    sent: list[dict[str, Any]] = []
    lines: list[str] = []

    async def report(body: dict[str, Any]) -> None:
        sent.append(body)

    assert remember(shell, report, lines, with_disk=with_disk) is not None
    return sent, lines


def test_the_disk_record_is_asked_for_on_its_own_and_goes_into_the_item() -> None:
    shell = Shell(result(ANSWER), result(DISK))
    sent, lines = reported(shell)
    assert sent[0]["disk"] == DISK
    assert lines == []
    assert shell.calls[1:] == [(jobmemory.disk_argv(JOB), jobmemory.DISK_TIMEOUT, jobmemory.DISK_LIMIT)]


def test_a_hub_that_does_not_take_the_record_gets_none() -> None:
    shell = Shell(result(ANSWER), result(DISK))
    sent, lines = reported(shell, with_disk=False)
    assert "disk" not in sent[0]
    assert (len(shell.calls), lines) == (1, [])


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (result(b"usage", code=2), "exit_2"),  # a helper before version 11
        (result({"error": "not_found"}), "not_found"),
        (result(b"\xff"), "invalid"),
        (result(DISK, truncated=True), "invalid"),
        (TimeoutError(), "error_TimeoutError"),
    ],
)
def test_a_job_without_a_disk_record_keeps_its_timeline(answer: ShellResult | BaseException, reason: str) -> None:
    sent, lines = reported(Shell(result(ANSWER), answer))
    assert sent[0]["samples"][0][0] == 0
    assert "disk" not in sent[0]
    assert lines == [f"runner.workvm job_disk_missing job_id={JOB} reason={reason}"]


@pytest.mark.parametrize(("left", "wait"), [(None, 5.0), (60.0, 5.0), (6.0, 5.0), (3.5, 2.5)])
def test_the_record_is_waited_for_only_while_the_vm_has_time(left: float | None, wait: float) -> None:
    shell = Shell(result(ANSWER), result(DISK))
    sent: list[dict[str, Any]] = []

    async def report(body: dict[str, Any]) -> None:
        sent.append(body)

    assert remember(shell, report, [], with_disk=True, left=left) is not None
    assert sent[0]["disk"] == DISK
    assert [call[1] for call in shell.calls[1:]] == [wait]


def test_a_shell_that_outlives_its_time_limit_costs_only_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3140: the timeline was handed over only after the call for the record returned."""
    monkeypatch.setattr(jobmemory, "SHELL_SLACK", 0.0)

    class Hanging(Shell):
        async def __call__(self, argv: Sequence[str], **named: Any) -> ShellResult:
            if argv[3] == "disk":
                await asyncio.Event().wait()
            return await super().__call__(argv, **named)

    sent: list[dict[str, Any]] = []
    lines: list[str] = []

    async def report(body: dict[str, Any]) -> None:
        sent.append(body)

    assert remember(Hanging(result(ANSWER)), report, lines, with_disk=True, left=1.05) is not None
    assert "disk" not in sent[0]
    assert lines == [f"runner.workvm job_disk_missing job_id={JOB} reason=error_TimeoutError"]


@pytest.mark.parametrize("left", [1.0, 0.0, -4.0])
def test_without_time_the_timeline_goes_alone_at_once(left: float) -> None:
    """The finalization of a run is nearly over: the VM is not asked again, and the timeline is not lost with it."""
    shell = Shell(result(ANSWER), result(DISK))
    sent: list[dict[str, Any]] = []
    lines: list[str] = []

    async def report(body: dict[str, Any]) -> None:
        sent.append(body)

    assert remember(shell, report, lines, with_disk=True, left=left) is not None
    assert "disk" not in sent[0]
    assert len(shell.calls) == 1
    assert lines == [f"runner.workvm job_disk_missing job_id={JOB} reason=no_time"]


BROKEN: list[object] = [
    None,
    [],
    {**DISK, "extra": 1},
    {**DISK, "slow_seconds": None},
    {**DISK, "slow_seconds": -1},
    {**DISK, "writes": 1},
    {**DISK, "writes": {"count": 1, "total_ms": 1}},
    {**DISK, "writes": {**WRITES, "count": None}},
    {**DISK, "writes": {**WRITES, "total_ms": None}},
    {**DISK, "writes": {**WRITES, "slowest_ms": "187"}},
    {**DISK, "writes": {**WRITES, "slowest_at_ms": None}},  # a slowest reading without its moment
    {**DISK, "writes": {**WRITES, "count": 0}},  # a slowest reading of nothing
    {**DISK, "flushes": {**FLUSHES, "count": 1}},  # something ended without a slowest reading
    {**DISK, "flushes": {**FLUSHES, "total_ms": 1}},  # time without anything that ended
    {**DISK, "writes": {**WRITES, "total_ms": 186}},  # a mean above the sum
    {**DISK, "writes": {**WRITES, "slowest_at_ms": 20_005}},  # after the job (15,004 ms and one step)
    {**DISK, "slow_seconds": 22},  # more seconds than the job had
    {**DISK, "slow_seconds": 0},  # a slow reading without a slow second
    {**DISK, "writes": {**WRITES, "slowest_ms": 99}},  # a slow second without a slow reading
    {**DISK, "stall_ms": None},
    {**DISK, "stall_at_ms": None},
    {**DISK, "stall_ms": 8_200},  # a stall that outlasts the job
]


@pytest.mark.parametrize("disk", BROKEN)
def test_a_record_that_contradicts_itself_is_left_out(disk: object) -> None:
    timeline = jobmemory.parse(result(ANSWER))
    assert isinstance(timeline, Timeline)
    assert jobmemory.parse_disk(result(disk), timeline) == "invalid"


@pytest.mark.parametrize(
    "disk",
    [
        DISK,
        {**DISK, "writes": {**WRITES, "slowest_ms": 99}, "slow_seconds": 0, "stall_ms": None, "stall_at_ms": None},
        {**DISK, "writes": {**WRITES, "slowest_at_ms": 20_004}, "slow_seconds": 21, "stall_ms": 8_199},
        {"flushes": FLUSHES, "writes": FLUSHES, "slow_seconds": 0, "stall_ms": 0, "stall_at_ms": 0},
    ],
)
def test_a_record_within_the_job_counts_and_the_hub_takes_it(disk: dict[str, Any]) -> None:
    """The bounds of the runner are the hub's (`JobMemoryBody`), so no record costs a job its timeline."""
    timeline = jobmemory.parse(result(ANSWER))
    assert isinstance(timeline, Timeline)
    assert jobmemory.parse_disk(result(disk), timeline) == disk


def test_a_job_shorter_than_one_sample_has_a_record() -> None:
    timeline = jobmemory.parse(result({**ANSWER, "samples": []}))
    assert isinstance(timeline, Timeline)
    early = {**DISK, "writes": {**WRITES, "slowest_at_ms": 5000}, "stall_ms": None, "stall_at_ms": None}
    assert jobmemory.parse_disk(result(early), timeline) == early
    assert jobmemory.parse_disk(result(DISK), timeline) == "invalid"


def test_the_hub_says_that_it_takes_the_record() -> None:
    assert work_cap.reports_job_disk({"report_job_disk": True})
    assert not work_cap.reports_job_disk({"report_job_disk": "true"})
    assert not work_cap.reports_job_disk({})
    assert not work_cap.reports_job_disk(None)


def test_the_hub_says_that_it_takes_the_split_of_the_host_cpu() -> None:
    """HOST-CPU-SPLIT: only a true `report_host_cpu`; an older hub names nothing and would refuse the fields."""
    assert work_cap.reports_host_cpu({"report_host_cpu": True})
    for desired in ({"report_host_cpu": "true"}, {"report_host_cpu": False}, {}, None):
        assert not work_cap.reports_host_cpu(desired)
