"""`GET /v1/health/backup` (03-api.md section 4.1, contracts/changes/HEALTH-BACKUP.md): the setting, the parser of the
status file, the bounded read, the pure rule from gauges and time to the state, the store, the job and the route."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import __version__
from agent_hub.config import BACKUP_STATUS_DIR, ConfigError, HubConfig, load_config
from agent_hub.errors import HubError
from agent_hub.health import backup
from agent_hub.health import jobs as health_jobs
from agent_hub.health import routes as health_routes
from agent_hub.health.backup import (
    FREE_BYTES,
    LAST_DUMP_TIMESTAMP,
    LAST_RUN_SUCCESS,
    LAST_RUN_TIMESTAMP,
    LAST_SUCCESS_TIMESTAMP,
    MAX_STATUS_BYTES,
    MAX_STATUS_OPENS,
    NEXT_DUMP_BYTES,
    NEXT_FULL_BYTES,
    PRUNABLE_BYTES,
    RESERVE_BYTES,
    STATUS_FILE,
    BackupState,
    Served,
    StateStore,
    StatusUnparsable,
    backup_state,
    parse_gauges,
    read_status,
)
from agent_hub.jobs import JobRunner
from agent_hub.registry import JOBS, discover
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubHarness, contracts_registry, hub_environ, start_hub

GIB = 1024**3
NOW = datetime(2026, 11, 21, 12, 0, 0, tzinfo=UTC)
T = int(NOW.timestamp())
HOUR = 3600
STALE = 26 * HOUR
RESPONSE = "api/health-backup.response.json"

FIXTURES = Path(__file__).resolve().parent / "health_backup"
SCRIPT_FILE = FIXTURES / "script-ed8701c.prom"
"""A real status file of the backup script with its space gauges (head ed8701c of its pull request): written by its
`write_status` under the stubs of its own test suite (the suite up to its block `backup_status`, then a run with
`--release` at 1795003800 and a successful full run at 1795090000), unchanged."""
DEVELOP_FILE = FIXTURES / "script-develop-36fcbbd.prom"
"""The same runs with the script of its base branch (commit 36fcbbd), which writes no `*_bytes` gauge yet."""
SCRIPT_RUN_AT = 1795090000
"""The end of the full run of both files."""


def gauges(**changes: float | None) -> dict[str, float]:
    """A healthy status (last run an hour ago, 90 GiB headroom, nothing to prune, 8 GiB per full run) with `changes` by
    short name
    (`free`, `prunable`, `reserve`, `next_full`, `next_dump`, `run_success`, `run_at`, `success_at`, `dump_at`);
    None removes the gauge."""
    names = {
        "free": FREE_BYTES,
        "prunable": PRUNABLE_BYTES,
        "reserve": RESERVE_BYTES,
        "next_full": NEXT_FULL_BYTES,
        "next_dump": NEXT_DUMP_BYTES,
        "run_success": LAST_RUN_SUCCESS,
        "run_at": LAST_RUN_TIMESTAMP,
        "success_at": LAST_SUCCESS_TIMESTAMP,
        "dump_at": LAST_DUMP_TIMESTAMP,
    }
    found: dict[str, float] = {
        LAST_RUN_SUCCESS: 1,
        LAST_RUN_TIMESTAMP: T - HOUR,
        LAST_SUCCESS_TIMESTAMP: T - HOUR,
        LAST_DUMP_TIMESTAMP: T - HOUR,
        FREE_BYTES: 100 * GIB,
        PRUNABLE_BYTES: 0,
        RESERVE_BYTES: 10 * GIB,
        NEXT_FULL_BYTES: 8 * GIB,
        NEXT_DUMP_BYTES: 4 * GIB,
    }
    for short, value in changes.items():
        if value is None:
            found.pop(names[short], None)
        else:
            found[names[short]] = value
    return found


def status_text(values: dict[str, float]) -> str:
    return "".join(f"# HELP {n} help\n# TYPE {n} gauge\n{n} {v:.0f}\n" for n, v in values.items())


def write_status(directory: Path, values: dict[str, float]) -> None:
    (directory / STATUS_FILE).write_text(status_text(values), encoding="utf-8")


# --- the rule --------------------------------------------------------------------------------------------------------


def test_healthy() -> None:
    state = backup_state(gauges(), NOW)
    assert state == BackupState(
        "ok", (), NOW - timedelta(hours=1), NOW - timedelta(hours=1), 11.2
    )  # (100 - 10) / 8 = 11.25
    assert state.healthy
    assert state.body() == {
        "status": "ok",
        "reasons": [],
        "last_success_at": "2026-11-21T11:00:00.000Z",
        "last_dump_at": "2026-11-21T11:00:00.000Z",
        "generations_fit": 11.2,
    }


def test_no_file_is_unknown() -> None:
    state = backup_state(None, NOW)
    assert state == BackupState("unknown", ("status_unreadable",), None, None, None)
    assert not state.healthy
    assert state.body() == {
        "status": "unknown",
        "reasons": ["status_unreadable"],
        "last_success_at": None,
        "last_dump_at": None,
        "generations_fit": None,
    }


@pytest.mark.parametrize("missing", ["run_success", "run_at"])
def test_no_run_gauges_is_unknown(missing: str) -> None:
    """A file without the gauges of a full run (only release runs so far) is `unknown`, and still shows the rest."""
    state = backup_state(gauges(**{missing: None}), NOW)
    assert state.status == "unknown"
    assert state.reasons == ("no_run_recorded",)
    assert state.last_success_at == NOW - timedelta(hours=1)
    assert not backup_state({}, NOW).healthy


@pytest.mark.parametrize("value", [0, 2])
def test_failed_run(value: float) -> None:
    state = backup_state(gauges(run_success=value), NOW)
    assert (state.status, state.reasons) == ("failed", ("last_run_failed",))
    assert not state.healthy


@pytest.mark.parametrize("value", [None, 0])
def test_no_success_is_stale(value: float | None) -> None:
    state = backup_state(gauges(success_at=value), NOW)
    assert (state.status, state.reasons, state.last_success_at) == ("stale", ("no_success_recorded",), None)


def test_stale_boundary() -> None:
    """Exactly 26 h is still fresh, one second more is stale."""
    assert backup_state(gauges(success_at=T - STALE), NOW).status == "ok"
    late = backup_state(gauges(success_at=T - STALE - 1), NOW)
    assert (late.status, late.reasons) == ("stale", ("last_success_too_old",))
    assert backup_state(gauges(success_at=T - 27 * HOUR), NOW).status == "stale"


@pytest.mark.parametrize("name", ["run_at", "success_at", "dump_at"])
def test_clock_skew_boundary(name: str) -> None:
    """A time of the file up to 1 h after the hub's time is accepted; one second more is `clock_skew` (`unknown`), so
    a time in the future never reads as fresh."""
    accepted = backup_state(gauges(**{name: T + HOUR}), NOW)
    assert (accepted.status, accepted.reasons) == ("ok", ())
    ahead = backup_state(gauges(**{name: T + HOUR + 1}), NOW)
    assert (ahead.status, ahead.reasons) == ("unknown", ("clock_skew",))
    assert not ahead.healthy
    far = backup_state(gauges(**{name: T + 30 * 24 * HOUR}), NOW)
    assert (far.status, far.reasons) == ("unknown", ("clock_skew",))


def test_clock_skew_with_a_failed_run_is_failed() -> None:
    state = backup_state(gauges(run_success=0, success_at=T + 2 * HOUR), NOW)
    assert (state.status, state.reasons) == ("failed", ("last_run_failed", "clock_skew"))


BEYOND_THE_CALENDAR = 10**12
"""Seconds after the year 9999 (about the year 33658), yet a figure (below 2**53): `datetime` cannot hold it."""


@pytest.mark.parametrize("name", ["run_at", "success_at", "dump_at"])
def test_timestamp_beyond_the_calendar_is_clock_skew(name: str) -> None:
    """A time the calendar cannot hold is far in the future: `clock_skew`, never dropped into a `200`."""
    state = backup_state(gauges(**{name: BEYOND_THE_CALENDAR}), NOW)
    assert (state.status, state.reasons) == ("unknown", ("clock_skew",))  # a time, not "none": no no_success_recorded
    assert not state.healthy
    shown = {"success_at": "last_success_at", "dump_at": "last_dump_at"}.get(name)
    assert shown is None or state.body()[shown] is None  # the calendar cannot show it
    assert parse_gauges(status_text(gauges(**{name: BEYOND_THE_CALENDAR}))) == gauges(**{name: BEYOND_THE_CALENDAR})


@pytest.mark.parametrize(
    "changes",
    [
        {"run_at": 1e20},
        {"dump_at": 1e20},
        {"success_at": 1e20},
        {"free": 1e308},
        {"next_full": 1e-300},
        {"next_dump": 0.5},
        {"reserve": float("inf")},
        {"prunable": float("nan")},
        {"free": -1},
        {"free": 2**53 + 1},
    ],
)
def test_a_value_that_is_no_figure_is_unreadable(changes: dict[str, float]) -> None:
    """The pure rule takes only whole numbers from 0 to 2**53 (what `parse_gauges` lets through): anything else is
    `unknown` with `status_unreadable`, never an `OverflowError` and never a figure dropped into `ok`."""
    state = backup_state(gauges(**changes), NOW)
    assert state == BackupState("unknown", ("status_unreadable",), None, None, None)


def test_the_largest_figures_compute() -> None:
    """2**53 is a figure, and no combination of figures overflows."""
    huge = backup_state(gauges(free=2**53, reserve=0, next_full=1, next_dump=1), NOW)
    assert (huge.status, huge.generations_fit) == ("ok", float(2**53))
    tiny = backup_state(gauges(free=0, reserve=2**53, next_full=1, next_dump=2**53), NOW)
    assert (tiny.status, tiny.generations_fit) == ("failed", 0.0)


def test_no_dump_yet() -> None:
    assert backup_state(gauges(dump_at=0), NOW).body()["last_dump_at"] is None
    assert backup_state(gauges(dump_at=None), NOW).body()["last_dump_at"] is None


def test_generations_boundary() -> None:
    """Exactly 2 further full backups fit: `ok`; one byte less: `degraded`."""
    exact = backup_state(gauges(free=26 * GIB), NOW)  # (26 - 10) / 8 = 2
    assert (exact.status, exact.reasons, exact.generations_fit) == ("ok", (), 2.0)
    short = backup_state(gauges(free=26 * GIB - 1), NOW)
    assert (short.status, short.reasons, short.generations_fit) == ("degraded", ("space_low",), 1.9)
    assert short.healthy


def test_prunable_counts() -> None:
    """What the next run may prune counts as free."""
    without = backup_state(gauges(free=20 * GIB), NOW)  # (20 + 0 - 10) / 8 = 1.25
    assert (without.status, without.generations_fit) == ("degraded", 1.2)
    with_prunable = backup_state(gauges(free=20 * GIB, prunable=6 * GIB), NOW)  # (20 + 6 - 10) / 8 = 2
    assert (with_prunable.status, with_prunable.reasons, with_prunable.generations_fit) == ("ok", (), 2.0)


def test_absent_prunable_is_not_known() -> None:
    """The script leaves the prunable space out when it cannot size a folder: never 0 (with 0 the same figures are a
    failed dump check), so a tight space without it is `degraded` with `space_unknown`, never `failed`."""
    absent = backup_state(gauges(free=13 * GIB, prunable=None), NOW)
    assert (absent.status, absent.reasons, absent.generations_fit) == ("degraded", ("space_unknown",), None)
    assert absent.healthy
    zero = backup_state(gauges(free=13 * GIB, prunable=0), NOW)
    assert (zero.status, zero.reasons) == ("failed", ("space_low", "no_space_for_dump"))


def test_absent_prunable_with_little_space_is_degraded() -> None:
    """1 GiB free, 10 GiB reserve, prunable space absent: the monitor warns (a `200` without `"status":"ok"`); free
    space below the reserve is `space_low` as well."""
    state = backup_state(gauges(free=1 * GIB, reserve=10 * GIB, prunable=None), NOW)
    assert state == BackupState(
        "degraded", ("space_unknown", "space_low"), NOW - timedelta(hours=1), NOW - timedelta(hours=1), None
    )
    assert state.healthy


def test_absent_prunable_with_plenty_of_space_is_ok() -> None:
    """Without the prunable space the headroom is a lower bound: when it holds two full runs and the next dump, the
    space is certainly enough - `ok` without a space reason, the generations of that bound."""
    state = backup_state(gauges(prunable=None), NOW)
    assert (state.status, state.reasons, state.generations_fit) == ("ok", (), 11.2)
    # exactly two full runs: still certainly enough; one byte less is not
    exact = backup_state(gauges(free=26 * GIB, prunable=None), NOW)
    assert (exact.status, exact.reasons, exact.generations_fit) == ("ok", (), 2.0)
    short = backup_state(gauges(free=26 * GIB - 1, prunable=None), NOW)
    assert (short.status, short.reasons, short.generations_fit) == ("degraded", ("space_unknown",), None)
    # two full runs fit, the next dump not: not certain either
    dump = backup_state(gauges(free=30 * GIB, next_dump=21 * GIB, prunable=None), NOW)
    assert (dump.status, dump.reasons) == ("degraded", ("space_unknown",))
    # without the dump estimate it is not judged, as with every figure
    no_dump = backup_state(gauges(prunable=None, next_dump=None), NOW)
    assert (no_dump.status, no_dump.reasons, no_dump.generations_fit) == ("ok", ("space_unknown",), 11.2)


def test_absent_prunable_dump_boundary() -> None:
    """Free space less the reserve exactly the next dump (and two full runs fit): certainly enough; one byte more of
    the dump estimate is not."""
    exact = backup_state(gauges(free=30 * GIB, next_dump=20 * GIB, prunable=None), NOW)  # bound 20 GiB
    assert (exact.status, exact.reasons, exact.generations_fit) == ("ok", (), 2.5)
    short = backup_state(gauges(free=30 * GIB, next_dump=20 * GIB + 1, prunable=None), NOW)
    assert (short.status, short.reasons, short.generations_fit) == ("degraded", ("space_unknown",), None)


@pytest.mark.parametrize("next_full", [None, 0])
def test_absent_prunable_without_the_full_estimate_judges_the_dump(next_full: float | None) -> None:
    """Without the prunable space and the full estimate the dump is still judged: below the next dump is `degraded`
    with `space_unknown` (never `failed`); exactly the next dump or more is `ok` with `space_unknown`, no generations
    (a script without the gauges must not warn for ever)."""
    low = backup_state(gauges(free=11 * GIB, prunable=None, next_full=next_full), NOW)  # bound 1 GiB < 4 GiB
    assert (low.status, low.reasons, low.generations_fit) == ("degraded", ("space_unknown",), None)
    exact = backup_state(gauges(free=14 * GIB, prunable=None, next_full=next_full), NOW)  # bound 4 GiB = next dump
    assert (exact.status, exact.reasons, exact.generations_fit) == ("ok", ("space_unknown",), None)
    short = backup_state(gauges(free=14 * GIB - 1, prunable=None, next_full=next_full), NOW)
    assert (short.status, short.reasons) == ("degraded", ("space_unknown",))
    neither = backup_state(gauges(free=11 * GIB, prunable=None, next_full=next_full, next_dump=None), NOW)
    assert (neither.status, neither.reasons, neither.generations_fit) == ("ok", ("space_unknown",), None)


@pytest.mark.parametrize("prunable", [None, 0, 1 * GIB])
@pytest.mark.parametrize("next_full", [None, 0, 8 * GIB])
@pytest.mark.parametrize("next_dump", [None, 4 * GIB])
def test_a_headroom_below_zero_is_always_space_low(
    prunable: float | None, next_full: float | None, next_dump: float | None
) -> None:
    """Free space (plus the prunable space when present) below the reserve is `space_low` whatever estimates are
    present or absent: never `ok`, at least `degraded` (`failed` with the dump estimate when the prunable space is
    known)."""
    state = backup_state(gauges(free=5 * GIB, prunable=prunable, next_full=next_full, next_dump=next_dump), NOW)
    assert "space_low" in state.reasons
    expected = "failed" if prunable is not None and next_dump is not None else "degraded"
    assert state.status == expected
    # exactly at the reserve (headroom 0) without estimates: no verdict, `ok`
    edge = backup_state(gauges(free=10 * GIB - (prunable or 0), prunable=prunable, next_full=None, next_dump=None), NOW)
    assert (edge.status, edge.reasons) == ("ok", ("space_unknown",))


def test_a_dump_estimate_of_0_is_a_figure() -> None:
    """The next full run of 0 counts as absent (no generations), the next dump of 0 is judged like any figure."""
    state = backup_state(gauges(next_full=0, next_dump=0), NOW)
    assert (state.status, state.reasons, state.generations_fit) == ("ok", ("space_unknown",), None)
    below = backup_state(gauges(free=9 * GIB, next_full=0, next_dump=0), NOW)
    assert (below.status, below.reasons) == ("failed", ("space_unknown", "space_low", "no_space_for_dump"))


def test_reserve_counts() -> None:
    """The reserve is not free for backups: without it 20 GiB would hold 2.5 full runs."""
    state = backup_state(gauges(free=20 * GIB, reserve=10 * GIB), NOW)
    assert (state.status, state.generations_fit) == ("degraded", 1.2)
    assert backup_state(gauges(free=20 * GIB, reserve=0), NOW).generations_fit == 2.5


def test_dump_boundary() -> None:
    """Headroom exactly the next dump: not failed; one byte less: failed (and fewer than 2 fit)."""
    exact = backup_state(gauges(free=14 * GIB), NOW)  # headroom 4 GiB = next dump
    assert (exact.status, exact.reasons, exact.generations_fit) == ("degraded", ("space_low",), 0.5)
    short = backup_state(gauges(free=14 * GIB - 1), NOW)
    assert (short.status, short.reasons) == ("failed", ("space_low", "no_space_for_dump"))
    assert not short.healthy
    prunable = backup_state(gauges(free=14 * GIB - 1, prunable=1), NOW)
    assert prunable.status == "degraded"


def test_below_the_reserve_fits_nothing() -> None:
    state = backup_state(gauges(free=5 * GIB), NOW)
    assert (state.status, state.generations_fit) == ("failed", 0.0)


@pytest.mark.parametrize("missing", ["free", "reserve"])
def test_no_space_verdict_without_free_or_reserve(missing: str) -> None:
    state = backup_state(gauges(**{missing: None}), NOW)
    assert (state.status, state.reasons, state.generations_fit) == ("ok", ("space_unknown",), None)
    # even with too little space by every other figure, and without the prunable space: no verdict
    tight = backup_state(
        gauges(**{missing: None, "prunable": None, "next_full": 1000 * GIB, "next_dump": 1000 * GIB}), NOW
    )
    assert (tight.status, tight.reasons) == ("ok", ("space_unknown",))


@pytest.mark.parametrize("next_full", [None, 0])
def test_no_generations_without_the_full_estimate(next_full: float | None) -> None:
    """Without (or with a 0) estimate of the next full run there are no generations; the dump verdict stays."""
    state = backup_state(gauges(next_full=next_full), NOW)
    assert (state.status, state.reasons, state.generations_fit) == ("ok", ("space_unknown",), None)
    tight = backup_state(gauges(next_full=next_full, free=12 * GIB), NOW)
    assert (tight.status, tight.reasons) == ("failed", ("space_unknown", "no_space_for_dump"))


def test_no_dump_verdict_without_the_dump_estimate() -> None:
    state = backup_state(gauges(next_dump=None, free=12 * GIB), NOW)
    assert (state.status, state.reasons, state.generations_fit) == ("degraded", ("space_unknown", "space_low"), 0.2)


def test_the_worst_state_wins() -> None:
    every = backup_state(gauges(run_success=0, success_at=T - 30 * HOUR, free=20 * GIB), NOW)
    assert (every.status, every.reasons) == ("failed", ("last_run_failed", "last_success_too_old", "space_low"))
    unknown = backup_state(gauges(run_at=None, success_at=0, free=20 * GIB), NOW)
    assert (unknown.status, unknown.reasons) == ("unknown", ("no_run_recorded", "no_success_recorded", "space_low"))
    stale = backup_state(gauges(success_at=T - 30 * HOUR, free=20 * GIB), NOW)
    assert (stale.status, stale.reasons) == ("stale", ("last_success_too_old", "space_low"))
    space = backup_state(gauges(run_at=None, free=12 * GIB), NOW)
    assert (space.status, space.reasons) == ("failed", ("no_run_recorded", "space_low", "no_space_for_dump"))


def test_every_reason_names_a_state() -> None:
    """The `200` body holds the healthy states and their reasons, the `503 backup_unhealthy` detail every reason and
    the other states."""
    registry = contracts_registry()
    healthy = registry.schemas[RESPONSE]["properties"]
    detail = registry.schemas["common.json"]["$defs"]["error"]["properties"]["detail"]["properties"]
    assert set(healthy["status"]["enum"]) == backup.HEALTHY
    assert set(detail["status"]["enum"]) == set(backup.SEVERITY) - backup.HEALTHY
    assert set(healthy["reasons"]["items"]["enum"]) == {
        reason for reason, state in backup.REASON_STATE.items() if state in backup.HEALTHY
    }
    assert set(detail["reasons"]["items"]["enum"]) == set(backup.REASON_STATE)
    assert set(backup.REASON_STATE.values()) <= set(backup.SEVERITY)


# --- the parser and the read -----------------------------------------------------------------------------------------


def test_the_script_file() -> None:
    """The real file of the script with its space gauges: every gauge with HELP/TYPE is read, nothing is missing and
    the space verdict holds (an hour after the run)."""
    text = SCRIPT_FILE.read_text(encoding="utf-8")
    # 6 of the full run, 2 of the release run, 7 of the space
    assert text.count("# HELP ") == text.count("# TYPE ") == 15
    found = parse_gauges(text)
    assert len(found) == 15
    assert found[PRUNABLE_BYTES] == 16384
    assert found["agent_hub_backup_last_release_run_timestamp_seconds"] == 1795003800
    assert found["agent_hub_backup_last_release_run_exit_code"] == 0
    state = backup_state(found, datetime.fromtimestamp(SCRIPT_RUN_AT + HOUR, UTC))
    assert (state.status, state.reasons) == ("ok", ())
    # (107374182400 free + 16384 prunable - 10737418240 reserve) / 44032 next full, one decimal rounded down
    assert state.generations_fit == 2194694.3
    assert state.last_success_at == state.last_dump_at == datetime.fromtimestamp(SCRIPT_RUN_AT, UTC)


def test_the_script_file_of_the_base_branch() -> None:
    """The script of its base branch writes no space gauge: `ok` with `space_unknown`, no generations."""
    found = parse_gauges(DEVELOP_FILE.read_text(encoding="utf-8"))
    assert len(found) == 8
    assert not [name for name in found if name.endswith("_bytes")]
    state = backup_state(found, datetime.fromtimestamp(SCRIPT_RUN_AT + HOUR, UTC))
    assert (state.status, state.reasons, state.generations_fit) == ("ok", ("space_unknown",), None)


def test_parse_simple_lines() -> None:
    assert parse_gauges("") == {}
    assert parse_gauges("a 15\nb 2000\nc 0\n") == {"a": 15, "b": 2000, "c": 0}
    assert parse_gauges(f"a {2**53}\n") == {"a": 2**53}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("garbage\n", "line 1 is no gauge"),
        ("# HELP a x\na 1\nnot a gauge line\n", "line 3 is no gauge"),
        ('a{job="x"} 1\n', "line 1 is no gauge"),  # labels are no output of the script
        ("a 1 1795000000\n", "line 1 is no gauge"),  # nor a timestamp
        ("1a 1\n", "line 1 is no gauge"),
        ("a -1\n", "line 1 is no gauge"),
        ("a NaN\n", "line 1 is no gauge"),
        ("a +Inf\n", "line 1 is no gauge"),
        ("a 1_000\n", "line 1 is no gauge"),
        ("a\n", "line 1 is no gauge"),
        ("a 1e999\n", "line 1 is no gauge"),
        ("a 1.5\n", "line 1 is no gauge"),  # a fraction
        ("a 123.0\n", "line 1 is no gauge"),  # the script writes whole numbers only
        ("a 1e-300\n", "line 1 is no gauge"),
        ("a 1e20\n", "line 1 is no gauge"),  # an exponent, however large
        ("a 2e3\n", "line 1 is no gauge"),
        ("a 1e308\n", "line 1 is no gauge"),
        (f"a {2**53 + 1}\n", "line 1 is out of range"),
        ("a 9999999999999999\n", "line 1 is out of range"),
        ("a 100000000000000000000\n", "line 1 is no gauge"),  # 1e20 written out: 21 digits
        ("a 1\n# TYPE a gauge\na 2\n", "line 3 names a gauge twice"),
    ],
)
def test_parse_refuses(text: str, message: str) -> None:
    with pytest.raises(StatusUnparsable, match=message):
        parse_gauges(text)


def test_read_status(tmp_path: Path) -> None:
    assert read_status(tmp_path) is None  # no file
    write_status(tmp_path, gauges())
    assert read_status(tmp_path) == gauges()
    # no UTF-8: the byte sits in a comment, which the parser would skip, so only the decoding refuses it
    (tmp_path / STATUS_FILE).write_bytes(b"# \xff\n" + status_text(gauges()).encode())
    assert read_status(tmp_path) is None
    (tmp_path / STATUS_FILE).write_text("a 1\na 1\n", encoding="utf-8")
    assert read_status(tmp_path) is None  # a gauge twice
    (tmp_path / STATUS_FILE).unlink()
    (tmp_path / STATUS_FILE).mkdir()
    assert read_status(tmp_path) is None  # unreadable: a directory


def test_read_status_refuses_a_fifo(tmp_path: Path) -> None:
    """A FIFO without a writer would block a plain `open` for ever, and with it the job's thread of the job runner's
    pool: it is opened without waiting and refused as no regular file."""
    os.mkfifo(tmp_path / STATUS_FILE)
    assert read_status(tmp_path) is None


def test_read_status_read_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_status(tmp_path, gauges())

    def failing_read(_descriptor: int, _size: int) -> bytes:
        raise OSError("read failed")

    # only the module's view of `os` changes, never the process's `os.read`
    fake_os = SimpleNamespace(**{**vars(os), "read": failing_read})
    monkeypatch.setattr(backup, "os", fake_os)
    assert read_status(tmp_path) is None


def open_descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


def test_read_status_closes_every_descriptor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A regular file, a FIFO, an oversized file and a failing read each leave no open descriptor behind."""
    regular, fifo, large, failing = (tmp_path / name for name in ("regular", "fifo", "large", "failing"))
    for directory in (regular, fifo, large, failing):
        directory.mkdir()
    write_status(regular, gauges())
    os.mkfifo(fifo / STATUS_FILE)
    (large / STATUS_FILE).write_bytes(b"#" * (MAX_STATUS_BYTES + 10))
    write_status(failing, gauges())
    before = open_descriptors()
    for _ in range(20):
        assert read_status(regular) == gauges()
        assert read_status(fifo) is None
        assert read_status(large) is None
    assert open_descriptors() == before

    def failing_read(_descriptor: int, _size: int) -> bytes:
        raise OSError("read failed")

    fake_os = SimpleNamespace(**{**vars(os), "read": failing_read})
    monkeypatch.setattr(backup, "os", fake_os)
    for _ in range(20):
        assert read_status(failing) is None
    assert open_descriptors() == before


@pytest.mark.parametrize("replaced", [MAX_STATUS_OPENS - 1, MAX_STATUS_OPENS])
def test_read_status_of_a_file_replaced_again_and_again(tmp_path: Path, replaced: int) -> None:
    """A replaced file is read again, each time with one open descriptor; at the bound nothing is read (`unknown`)."""
    write_status(tmp_path, gauges())
    before = open_descriptors()
    seen: list[int] = []

    def opened() -> None:
        seen.append(open_descriptors() - before)
        if len(seen) <= replaced:
            new = tmp_path / "new"
            new.write_text(status_text(gauges(free=len(seen))), encoding="utf-8")
            new.replace(tmp_path / STATUS_FILE)

    found = read_status(tmp_path, opened)
    assert found == (gauges(free=replaced) if replaced < MAX_STATUS_OPENS else None)
    assert seen == [1] * MAX_STATUS_OPENS
    assert open_descriptors() == before


def test_read_status_size_cap(tmp_path: Path) -> None:
    text = status_text(gauges())
    padded = text + "#" * (MAX_STATUS_BYTES - len(text) - 1) + "\n"
    assert len(padded.encode()) == MAX_STATUS_BYTES
    (tmp_path / STATUS_FILE).write_text(padded, encoding="utf-8")
    assert read_status(tmp_path) == gauges()
    (tmp_path / STATUS_FILE).write_text(padded + "\n", encoding="utf-8")
    assert read_status(tmp_path) is None


UNKNOWN_STATE = BackupState("unknown", ("status_unreadable",), None, None, None)
"""The state without a readable file."""


class MovingClock:
    """The hub's clock in a store test: stands still until the test moves it (also back)."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def states(monkeypatch: pytest.MonkeyPatch) -> StateStore:
    """A fresh store of the process (`backup.STATES`) for one test."""
    store = StateStore()
    monkeypatch.setattr(backup, "STATES", store)
    return store


def job_context(directory: Path | None, clock: MovingClock) -> Any:
    """What the job reads of the `HubContext`: the setting and the clock."""
    return SimpleNamespace(config=SimpleNamespace(backup_status_dir=directory), clock=clock)


def test_store_serves_a_state_for_60_seconds(tmp_path: Path) -> None:
    """A stored state is served for `CACHE_SECONDS` after its read ended, with the rest of that time to keep,
    and never later; a clock that went back serves nothing; one entry per directory."""
    assert backup.CACHE_SECONDS == 60
    store = StateStore()
    clock = MovingClock()
    write_status(tmp_path, gauges())
    store.put(tmp_path, backup.compute(tmp_path, clock))
    healthy = backup_state(gauges(), NOW)
    assert store.served(tmp_path, clock()) == Served(healthy, 60)
    clock.advance(10.5)
    assert store.served(tmp_path, clock()) == Served(healthy, 49)
    clock.advance(49.4)  # 59.9 s after the read
    assert store.served(tmp_path, clock()) == Served(healthy, 0)
    clock.advance(0.1)  # 60 s: no read for 60 s, never the old state
    assert store.served(tmp_path, clock()) == Served(UNKNOWN_STATE, 0)
    store.put(tmp_path, backup.compute(tmp_path, clock))
    assert store.served(tmp_path, clock() - timedelta(seconds=1)) == Served(UNKNOWN_STATE, 0)  # the clock went back
    other = tmp_path / "other"
    other.mkdir()
    store.put(other, backup.compute(other, clock))
    assert store.served(other, clock()) == Served(UNKNOWN_STATE, 60)
    assert store.served(tmp_path, clock()) == Served(healthy, 60)
    assert len(store._entries) == 2


def test_store_before_the_first_read_is_unknown(tmp_path: Path) -> None:
    """Right after a start, before the job's first read ended, the answer is `unknown` with nothing to keep."""
    assert StateStore().served(tmp_path, NOW) == Served(UNKNOWN_STATE, 0)


def test_job_is_registered() -> None:
    """The backup job of the health area, discovered by the runner, every 15 s, its first run at once when the runner
    starts, and not `at_start`, so a hung mount never stops the start of the hub."""
    assert dict(discover(JOBS))["health"] == health_jobs.JOBS
    job = health_jobs.JOBS[0]
    assert (job.name, job.interval_seconds, job.initial_delay_seconds, job.at_start) == (
        "health.backup_state",
        15.0,
        0.0,
        False,
    )
    assert job.run is health_jobs.refresh_backup_state
    assert backup.REFRESH_SECONDS * 4 == backup.CACHE_SECONDS


def test_job_stores_the_state(tmp_path: Path, states: StateStore) -> None:
    """Each run reads the file once and stores its state, timed from the end of the read; the route's answer
    changes only with a run."""
    clock = MovingClock()
    write_status(tmp_path, gauges())
    context = job_context(tmp_path, clock)
    assert health_jobs.refresh_backup_state(context) is True
    assert states.served(tmp_path, clock()).state.status == "ok"
    write_status(tmp_path, gauges(run_success=0))
    clock.advance(15)
    assert states.served(tmp_path, clock()) == Served(backup_state(gauges(), NOW), 45)  # no run yet: the stored one
    assert health_jobs.refresh_backup_state(context) is True
    assert states.served(tmp_path, clock()) == Served(backup_state(gauges(run_success=0), clock()), 60)


def test_job_times_the_state_from_the_end_of_its_read(
    tmp_path: Path, states: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that takes 20 s: the stored state counts from the end of the read, so it is served for the full
    60 s after it, and the rule judges the file at that end."""
    clock = MovingClock()
    write_status(tmp_path, gauges())

    def slow(directory: Path, opened: Callable[[], None]) -> dict[str, int] | None:
        found = read_status(directory, opened)
        clock.advance(20)
        return found

    monkeypatch.setattr(backup, "read_status", slow)
    health_jobs.refresh_backup_state(job_context(tmp_path, clock))
    assert states.served(tmp_path, clock()) == Served(backup_state(gauges(), clock()), 60)
    assert states.served(tmp_path, clock()).read_at == NOW  # two reads are told apart by when each opened the file


def test_job_without_setting_reads_nothing(states: StateStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without `AGENT_HUB_BACKUP_STATUS_DIR` the job reads no file and stores nothing."""

    def no_read(*_args: Any) -> None:
        raise AssertionError("read without a setting")

    monkeypatch.setattr(backup, "read_status", no_read)
    assert health_jobs.refresh_backup_state(job_context(None, MovingClock())) is False
    assert states._entries == {}


def test_job_an_error_of_the_read_is_unknown(
    tmp_path: Path, states: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception of the read is the stored state `unknown`; the job itself never fails for it, so the runner
    counts a successful run and goes on."""

    def broken(*_args: Any) -> None:
        raise OSError("stalled")

    monkeypatch.setattr(backup, "read_status", broken)
    clock = MovingClock()
    context = job_context(tmp_path, clock)
    job = health_jobs.JOBS[0]

    async def once() -> bool:
        runner = JobRunner([job], context)
        try:
            return await runner.run_once(job)
        finally:
            await runner.stop()  # ends the runner's threads

    assert asyncio.run(once()) is True
    assert states.served(tmp_path, clock()) == Served(UNKNOWN_STATE, 60)


def test_a_hung_read_answers_unknown_then_its_late_result(tmp_path: Path, states: StateStore) -> None:
    """The read of the job hangs (simulated: no run while the clock moves): 60 s after the last read that ended,
    the answer is `unknown`, never the old `ok`; when the hung read ends, its state is stored and served from its
    end."""
    clock = MovingClock()
    write_status(tmp_path, gauges())
    context = job_context(tmp_path, clock)
    health_jobs.refresh_backup_state(context)
    clock.advance(59)
    assert states.served(tmp_path, clock()).state.status == "ok"
    clock.advance(1)
    assert states.served(tmp_path, clock()) == Served(UNKNOWN_STATE, 0)
    clock.advance(600)
    assert states.served(tmp_path, clock()) == Served(UNKNOWN_STATE, 0)
    write_status(tmp_path, gauges(success_at=T + 600))
    health_jobs.refresh_backup_state(context)  # the late read ends
    assert states.served(tmp_path, clock()) == Served(backup_state(gauges(success_at=T + 600), clock()), 60)


def test_route_reads_only_the_store(tmp_path: Path, states: StateStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route reads no file and starts no thread: it answers from the store, also while a read would hang."""
    clock = MovingClock()
    write_status(tmp_path, gauges())
    context: Any = job_context(tmp_path, clock)
    health_jobs.refresh_backup_state(context)

    def hung(*_args: Any) -> None:
        raise AssertionError("the route read the file")

    async def no_thread(*_args: Any) -> None:
        raise AssertionError("the route started a thread")

    monkeypatch.setattr(backup, "read_status", hung)
    monkeypatch.setattr(asyncio, "to_thread", no_thread)
    response = asyncio.run(health_routes.health_backup(context))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=60"


class ProbePool:
    """The pool as the probe of `GET /v1/health` uses it: a connection that answers, or none (`down`)."""

    def __init__(self, down: bool) -> None:
        self.down = down
        self.statements: list[str] = []

    @contextlib.contextmanager
    def connection(self, timeout: float) -> Iterator[Any]:
        if self.down:
            raise OSError("no database")
        yield SimpleNamespace(execute=self.statements.append)


def test_health_probes_the_database() -> None:
    """`GET /v1/health`, the other route of this module, without a hub: `ok` while the probe answers, `503
    unavailable` when it fails, so the module is covered by its own targeted tests."""
    pool = ProbePool(down=False)
    context: Any = SimpleNamespace(pool=pool, config=SimpleNamespace(commit="unknown"))
    assert asyncio.run(health_routes.health(context)) == {"ok": True, "version": __version__, "commit": "unknown"}
    assert pool.statements == ["SELECT 1"]
    context.pool = ProbePool(down=True)
    with pytest.raises(HubError) as raised:
        asyncio.run(health_routes.health(context))
    assert raised.value.code == "unavailable"


# --- the setting -----------------------------------------------------------------------------------------------------


def test_setting(tmp_path: Path) -> None:
    assert BACKUP_STATUS_DIR == "AGENT_HUB_BACKUP_STATUS_DIR"
    assert load_config(hub_environ()).backup_status_dir is None
    assert load_config(hub_environ(AGENT_HUB_BACKUP_STATUS_DIR="")).backup_status_dir is None
    assert load_config(hub_environ(AGENT_HUB_BACKUP_STATUS_DIR=str(tmp_path))).backup_status_dir == tmp_path.resolve()
    message = "AGENT_HUB_BACKUP_STATUS_DIR must be the absolute path of an existing directory"
    with pytest.raises(ConfigError, match=message):
        load_config(hub_environ(AGENT_HUB_BACKUP_STATUS_DIR="relative/dir"))
    with pytest.raises(ConfigError, match=message):
        load_config(hub_environ(AGENT_HUB_BACKUP_STATUS_DIR=str(tmp_path / "missing")))


# --- the route -------------------------------------------------------------------------------------------------------


@pytest.fixture
def status_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "backup-status"
    directory.mkdir()
    return directory


@pytest.fixture
def backup_hub(
    hub_config: HubConfig,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    clock: FixedClock,
    status_dir: Path,
) -> Iterator[HubHarness]:
    """The test hub with `AGENT_HUB_BACKUP_STATUS_DIR` set to `status_dir`."""
    yield from start_hub(dataclasses.replace(hub_config, backup_status_dir=status_dir), hub_pool, clock)


def hub_seconds() -> int:
    """The test hub's clock (`FIXED_NOW`) in whole seconds."""
    return int(FIXED_NOW.timestamp())


def hub_gauges(**changes: float | None) -> dict[str, float]:
    """`gauges` shifted to the test hub's clock."""
    found = gauges(**changes)
    for name in (LAST_RUN_TIMESTAMP, LAST_SUCCESS_TIMESTAMP, LAST_DUMP_TIMESTAMP):
        if found.get(name):
            found[name] += hub_seconds() - T
    return found


def refreshed(harness: HubHarness) -> Any:
    """One run of the job `health.backup_state` on the test hub (which runs no periodic jobs), then the request."""
    assert health_jobs.refresh_backup_state(harness.app.state.hub) is True
    return harness.anon.get("/v1/health/backup")


def test_route_absent_without_setting(hub: HubHarness) -> None:
    assert hub.config.backup_status_dir is None
    response = hub.anon.get("/v1/health/backup")
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}


def test_route_ok(backup_hub: HubHarness, status_dir: Path) -> None:
    write_status(status_dir, hub_gauges())
    response = refreshed(backup_hub)  # anonymous; the contract hook validates the body
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["reasons"] == []
    assert body["generations_fit"] == 11.2
    assert body["last_success_at"] == "2026-11-21T11:00:00.000Z"
    assert response.headers["cache-control"] == "public, max-age=60"
    assert "agent-hub-signature" not in response.headers
    for leak in (str(status_dir), "backup-status", STATUS_FILE, str(100 * GIB), "localhost"):
        assert leak not in response.text


def test_route_degraded_is_200(backup_hub: HubHarness, status_dir: Path) -> None:
    write_status(status_dir, hub_gauges(free=20 * GIB))
    response = refreshed(backup_hub)
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"


@pytest.mark.parametrize(
    ("changes", "status", "reasons"),
    [
        ({"run_success": 0}, "failed", ["last_run_failed"]),
        ({"free": 12 * GIB}, "failed", ["space_low", "no_space_for_dump"]),
        ({"success_at": 0}, "stale", ["no_success_recorded"]),
        ({"run_at": None}, "unknown", ["no_run_recorded"]),
        ({"success_at": T + 2 * HOUR}, "unknown", ["clock_skew"]),
    ],
)
def test_route_bad_states_are_503(
    backup_hub: HubHarness, status_dir: Path, changes: dict[str, float | None], status: str, reasons: list[str]
) -> None:
    """The error body of the contract (the hook validates it against `api/error.response.json`) with the state as
    its detail."""
    write_status(status_dir, hub_gauges(**changes))
    response = refreshed(backup_hub)
    assert response.status_code == 503
    body = response.json()
    assert body["error"] == "backup_unhealthy"
    assert (body["detail"]["status"], body["detail"]["reasons"]) == (status, reasons)
    assert set(body["detail"]) == {"status", "reasons", "last_success_at", "last_dump_at", "generations_fit"}
    assert response.headers["cache-control"] == "public, max-age=60"
    assert str(status_dir) not in response.text


def test_route_without_file_is_503_unknown(backup_hub: HubHarness, status_dir: Path) -> None:
    response = refreshed(backup_hub)
    assert response.status_code == 503
    assert response.json() == {
        "error": "backup_unhealthy",
        "detail": {
            "status": "unknown",
            "reasons": ["status_unreadable"],
            "last_success_at": None,
            "last_dump_at": None,
            "generations_fit": None,
        },
    }
    assert str(status_dir) not in response.text


def test_route_oversized_file_is_unknown(backup_hub: HubHarness, status_dir: Path) -> None:
    (status_dir / STATUS_FILE).write_text(status_text(hub_gauges()) + "#" * MAX_STATUS_BYTES, encoding="utf-8")
    response = refreshed(backup_hub)
    assert (response.status_code, response.json()["detail"]["status"]) == (503, "unknown")


def test_route_fifo_is_unknown(backup_hub: HubHarness, status_dir: Path) -> None:
    os.mkfifo(status_dir / STATUS_FILE)
    response = refreshed(backup_hub)
    assert (response.status_code, response.json()["detail"]["reasons"]) == (503, ["status_unreadable"])


@pytest.mark.parametrize(
    ("line", "reasons"),
    [
        (f"{LAST_RUN_TIMESTAMP} 100000000000000000000", ["status_unreadable"]),  # 1e20 s, written out
        (f"{LAST_RUN_TIMESTAMP} 1e20", ["status_unreadable"]),
        (f"{LAST_DUMP_TIMESTAMP} 1e20", ["status_unreadable"]),
        (f"{FREE_BYTES} 1e308", ["status_unreadable"]),
        (f"{NEXT_FULL_BYTES} 1e-300", ["status_unreadable"]),
        (f"{RESERVE_BYTES} 1.5", ["status_unreadable"]),
        (f"{LAST_RUN_TIMESTAMP} {BEYOND_THE_CALENDAR}", ["clock_skew"]),
        (f"{LAST_DUMP_TIMESTAMP} {BEYOND_THE_CALENDAR}", ["clock_skew"]),
    ],
)
def test_route_values_out_of_range_are_unknown(
    backup_hub: HubHarness, status_dir: Path, line: str, reasons: list[str]
) -> None:
    """A time beyond the calendar or an extreme figure is the documented `503 backup_unhealthy` with `unknown`, never
    a `200` and never `503 unavailable`."""
    name = line.split(maxsplit=1)[0]
    text = status_text({key: value for key, value in hub_gauges().items() if key != name}) + line + "\n"
    (status_dir / STATUS_FILE).write_text(text, encoding="utf-8")
    response = refreshed(backup_hub)
    assert response.status_code == 503
    body = response.json()
    assert (body["error"], body["detail"]["status"], body["detail"]["reasons"]) == (
        "backup_unhealthy",
        "unknown",
        reasons,
    )
    assert response.headers["cache-control"] == "public, max-age=60"


def test_route_absent_prunable_with_little_space_warns(backup_hub: HubHarness, status_dir: Path) -> None:
    """1 GiB free, 10 GiB reserve, prunable space absent: a `200` without `"status":"ok"`, so the monitor warns."""
    write_status(status_dir, hub_gauges(free=1 * GIB, prunable=None))
    response = refreshed(backup_hub)
    assert response.status_code == 200
    assert (response.json()["status"], response.json()["reasons"]) == ("degraded", ["space_unknown", "space_low"])
    assert '"status":"ok"' not in response.text


def test_route_before_the_first_run_is_unknown(backup_hub: HubHarness, status_dir: Path) -> None:
    """Before the job's first read ended (right after a start) the answer is `503 unknown` with `max-age=0`."""
    write_status(status_dir, hub_gauges())
    response = backup_hub.anon.get("/v1/health/backup")
    assert (response.status_code, response.json()["detail"]["reasons"]) == (503, ["status_unreadable"])
    assert response.headers["cache-control"] == "public, max-age=0"


def test_route_serves_the_stored_state_for_60_seconds(backup_hub: HubHarness, status_dir: Path) -> None:
    """The route answers what the job stored, `max-age` is the rest of the 60 s after its read, a new run renews it,
    and 60 s without a run that ended (a hung read) is `unknown`, never the old `ok`."""
    write_status(status_dir, hub_gauges())
    assert refreshed(backup_hub).status_code == 200
    write_status(status_dir, hub_gauges(run_success=0))
    backup_hub.clock.advance(12)
    cached = backup_hub.anon.get("/v1/health/backup")
    assert (cached.status_code, cached.headers["cache-control"]) == (200, "public, max-age=48")
    response = refreshed(backup_hub)
    assert (response.status_code, response.json()["detail"]["status"]) == (503, "failed")
    assert response.headers["cache-control"] == "public, max-age=60"
    write_status(status_dir, hub_gauges())
    backup_hub.clock.advance(60)
    hung = backup_hub.anon.get("/v1/health/backup")
    assert (hung.status_code, hung.json()["detail"]["reasons"]) == (503, ["status_unreadable"])
    assert hung.headers["cache-control"] == "public, max-age=0"
