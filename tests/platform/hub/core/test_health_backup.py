"""`GET /v1/health/backup` (03-api.md section 4.1, contracts/changes/HEALTH-BACKUP.md): the setting, the parser of the
status file, the bounded read, the pure rule from gauges and time to the state, the cache and the route."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.config import BACKUP_STATUS_DIR, ConfigError, HubConfig, load_config
from agent_hub.health import backup
from agent_hub.health import routes as health_routes
from agent_hub.health.backup import (
    FREE_BYTES,
    LAST_DUMP_TIMESTAMP,
    LAST_RUN_SUCCESS,
    LAST_RUN_TIMESTAMP,
    LAST_SUCCESS_TIMESTAMP,
    MAX_STATUS_BYTES,
    NEXT_DUMP_BYTES,
    NEXT_FULL_BYTES,
    PRUNABLE_BYTES,
    RESERVE_BYTES,
    STATUS_FILE,
    BackupState,
    StateCache,
    StatusUnparsable,
    backup_state,
    parse_gauges,
    read_status,
)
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
    """A FIFO without a writer would block a plain `open` for ever (and the thread pool `/v1/health` shares): it is
    opened without waiting and refused as no regular file."""
    os.mkfifo(tmp_path / STATUS_FILE)
    assert read_status(tmp_path) is None


def test_read_status_read_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_status(tmp_path, gauges())

    def failing_read(_descriptor: int, _size: int) -> bytes:
        raise OSError("read failed")

    # only the module's view of `os` changes, never the process's `os.read`
    fake_os = SimpleNamespace(open=os.open, fstat=os.fstat, read=failing_read, close=os.close)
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

    fake_os = SimpleNamespace(open=os.open, fstat=os.fstat, read=failing_read, close=os.close)
    monkeypatch.setattr(backup, "os", fake_os)
    for _ in range(20):
        assert read_status(failing) is None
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


class MovingClock:
    """The hub's clock in a cache test: stands still until the test moves it (also back)."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class GatedRead:
    """`read_status` that records every read and its thread, and takes `delay` seconds (a slow volume) or, without
    one, holds until `release` is set (a stalled volume)."""

    def __init__(self, delay: float | None = None, error: Exception | None = None) -> None:
        self.delay = delay
        self.error = error
        self.entered = threading.Event()
        self.release = threading.Event()
        self.reads = 0
        self.inside = 0
        self.most = 0
        self._guard = threading.Lock()

    def __call__(self, directory: Path) -> dict[str, int] | None:
        with self._guard:
            self.reads += 1
            self.inside += 1
            self.most = max(self.most, self.inside)
        self.entered.set()
        if self.delay is None:
            self.release.wait(30)
        else:
            time.sleep(self.delay)
        with self._guard:
            self.inside -= 1
        if self.error is not None:
            raise self.error
        return read_status(directory)


def run_loop(main: Callable[[], Awaitable[Any]], workers: int = 8) -> Any:
    """`main` on a fresh event loop whose default executor (the pool of `asyncio.to_thread`) has `workers` threads."""

    async def wrapper() -> Any:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=workers))
        return await main()

    return asyncio.run(wrapper())


async def burst(cache: StateCache, directory: Path, clock: MovingClock, count: int) -> list[backup.Served]:
    return list(await asyncio.gather(*(cache.state(directory, clock) for _ in range(count))))


def test_cache_serves_a_state_for_30_seconds(tmp_path: Path) -> None:
    """(c, e) A computed state is served for `CACHE_SECONDS` after its read, with the rest of that time to keep,
    and never later; a clock that went back reads anew; one entry per directory."""
    assert backup.CACHE_SECONDS == 30
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())

    async def main() -> None:
        first = await cache.state(tmp_path, clock)
        assert (first.state.status, first.keep_seconds) == ("ok", 30)
        write_status(tmp_path, gauges(run_success=0))
        clock.advance(10.5)
        assert await cache.state(tmp_path, clock) == backup.Served(first.state, 19)
        clock.advance(19.4)  # 29.9 s after the read
        assert await cache.state(tmp_path, clock) == backup.Served(first.state, 0)
        clock.advance(0.1)  # 30 s: expired, read anew
        assert (await cache.state(tmp_path, clock)).state.status == "failed"
        write_status(tmp_path, gauges())
        clock.advance(-1)  # the clock went back
        assert (await cache.state(tmp_path, clock)).state.status == "ok"
        other = tmp_path / "other"
        other.mkdir()
        assert (await cache.state(other, clock)).state == UNKNOWN_STATE

    run_loop(main)


@pytest.mark.parametrize("delay", [0.05, 0.5])
@pytest.mark.parametrize("gap", [None, 30, 61, 300])
def test_cache_slow_healthy_read_answers_everyone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delay: float, gap: int | None
) -> None:
    """(a, f) A slow but healthy read (50 ms, 500 ms) with 25 requests at once - the first after a start (`gap`
    None), at expiry or after an idle gap - answers the true state to all of them, never `unknown`, with one read in
    one thread."""
    assert backup.WAIT_SECONDS == 5.0
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())

    async def main() -> list[backup.Served]:
        if gap is not None:
            assert (await cache.state(tmp_path, clock)).state.status == "ok"
            write_status(tmp_path, gauges(run_success=0))
            clock.advance(gap)
        gated = GatedRead(delay=delay)
        monkeypatch.setattr(backup, "read_status", gated)
        answers = await burst(cache, tmp_path, clock, 25)
        assert (gated.reads, gated.most) == (1, 1)
        return answers

    answers = run_loop(main)
    expected = "ok" if gap is None else "failed"
    assert [served.state.status for served in answers] == [expected] * 25
    assert {served.keep_seconds for served in answers} == {30}


def test_cache_hung_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(b, d) A read that hangs: its waiters answer `unknown` once `WAIT_SECONDS` have passed since it started; every
    later request answers `unknown` at once, without waiting and without another read; the timeouts never cancel the
    shared read, and when it ends, its state is cached and served."""
    monkeypatch.setattr(backup, "WAIT_SECONDS", 1.5)
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())
    gated = GatedRead()
    monkeypatch.setattr(backup, "read_status", gated)

    async def main() -> None:
        try:
            started = time.monotonic()
            answers = await burst(cache, tmp_path, clock, 10)
            waited = time.monotonic() - started
            assert answers == [backup.Served(UNKNOWN_STATE, 0)] * 10
            assert 1.5 - 0.05 <= waited < 1.5 + 2  # a bounded wait, about WAIT_SECONDS
            started = time.monotonic()
            later = await burst(cache, tmp_path, clock, 5)
            assert time.monotonic() - started < 0.75  # at once, no second wait of WAIT_SECONDS
            assert later == [backup.Served(UNKNOWN_STATE, 0)] * 5
            assert gated.reads == 1  # the hung read starts no further read
        finally:
            gated.release.set()
        for _ in range(500):  # the shared read ends and lands
            if not cache._flights:
                break
            await asyncio.sleep(0.01)
        resumed = await cache.state(tmp_path, clock)
        assert (resumed.state.status, resumed.keep_seconds) == ("ok", 30)
        assert gated.reads == 1  # its own result, not a new read: no waiter's timeout cancelled it

    run_loop(main)


def test_cache_a_hung_read_never_answers_the_expired_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(b) The state was `ok`, it expired and the next read hangs: its waiters after the wait and every later request
    at once answer `unknown`, never the expired `ok`, and no second read starts."""
    monkeypatch.setattr(backup, "WAIT_SECONDS", 0.2)
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())

    async def main() -> None:
        assert (await cache.state(tmp_path, clock)).state.status == "ok"
        clock.advance(30)
        gated = GatedRead()
        monkeypatch.setattr(backup, "read_status", gated)
        try:
            assert await burst(cache, tmp_path, clock, 3) == [backup.Served(UNKNOWN_STATE, 0)] * 3
            assert await cache.state(tmp_path, clock) == backup.Served(UNKNOWN_STATE, 0)
            assert gated.reads == 1
        finally:
            gated.release.set()

    run_loop(main)


def test_cache_waiters_hold_no_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(b, g) The first read after a start hangs and 30 requests come at once: they await it on the event loop, so this
    route holds one thread of a pool of 2, and an unrelated `asyncio.to_thread` job runs at once."""
    monkeypatch.setattr(backup, "WAIT_SECONDS", 2.0)
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())
    gated = GatedRead()
    monkeypatch.setattr(backup, "read_status", gated)

    async def main() -> float:
        try:
            requests = asyncio.ensure_future(burst(cache, tmp_path, clock, 30))
            await asyncio.to_thread(gated.entered.wait, 5)
            await asyncio.sleep(0.2)  # every request is waiting now
            started = time.monotonic()
            assert await asyncio.to_thread(lambda: 7) == 7
            delay = time.monotonic() - started
            answers = await requests
            assert {served.state for served in answers} == {UNKNOWN_STATE}
            assert (gated.reads, gated.most) == (1, 1)
            return delay
        finally:
            gated.release.set()

    assert run_loop(main, workers=2) < 0.5


def test_cache_an_error_of_the_read_is_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(h) An exception of the read is the state `unknown`, cached as any state."""
    cache = StateCache()
    clock = MovingClock()
    gated = GatedRead(delay=0, error=OSError("stalled"))
    monkeypatch.setattr(backup, "read_status", gated)

    async def main() -> None:
        assert await cache.state(tmp_path, clock) == backup.Served(UNKNOWN_STATE, 30)
        clock.advance(5)
        assert await cache.state(tmp_path, clock) == backup.Served(UNKNOWN_STATE, 25)
        assert gated.reads == 1

    run_loop(main)


def test_cache_a_failed_task_is_unknown_and_not_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(h) A read that fails outside `compute` (the pool shut down) answers `unknown` and caches nothing."""
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())

    async def broken(*_args: Any) -> Any:
        raise RuntimeError("cannot schedule new futures after shutdown")

    async def main() -> None:
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "to_thread", broken)
            assert await cache.state(tmp_path, clock) == backup.Served(UNKNOWN_STATE, 0)
        assert cache._entries == {}
        assert cache._flights == {}
        assert (await cache.state(tmp_path, clock)).state.status == "ok"

    run_loop(main)


def test_cache_a_cancelled_waiter_leaves_the_shared_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(d) A request cancelled while it waits (its client went away) cancels only its own wait: the shared read goes
    on, the other waiter gets its state, the state is cached, and no second read starts."""
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())
    gated = GatedRead()
    monkeypatch.setattr(backup, "read_status", gated)

    async def main() -> None:
        try:
            cancelled = asyncio.ensure_future(cache.state(tmp_path, clock))
            other = asyncio.ensure_future(cache.state(tmp_path, clock))
            await asyncio.to_thread(gated.entered.wait, 5)
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert not cache._flights[tmp_path].task.done()
        finally:
            gated.release.set()
        assert (await other) == backup.Served(backup_state(gauges(), NOW), 30)
        assert cache._flights == {}
        assert (await cache.state(tmp_path, clock)).keep_seconds == 30
        assert gated.reads == 1

    run_loop(main)


def test_cache_a_flight_of_an_ended_loop_is_not_awaited(tmp_path: Path) -> None:
    """(i) A flight left by an event loop that ended without its callbacks is never awaited on another loop: the
    request there starts its own read and answers the true state, not `unknown`; when the old flight lands after
    all, it changes nothing."""
    cache = StateCache()
    clock = MovingClock()
    write_status(tmp_path, gauges())
    ended = asyncio.new_event_loop()
    left: asyncio.Future[tuple[datetime, backup.BackupState]] = ended.create_future()
    ended.close()
    old = backup._Flight(0.0, left)
    cache._flights[tmp_path] = old

    async def main() -> None:
        fresh = backup.Served(backup_state(gauges(), NOW), 30)
        assert await cache.state(tmp_path, clock) == fresh
        assert cache._flights == {}
        left.set_result((NOW, UNKNOWN_STATE))
        cache._land(tmp_path, old, left)  # the replaced flight lands late
        assert await cache.state(tmp_path, clock) == fresh

    run_loop(main)


def test_route_computes_off_the_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(h) The file is read in a thread of the pool (`asyncio.to_thread`), never on the event loop, where a stalled
    volume would stop every request of the hub."""
    write_status(tmp_path, gauges())
    loop_threads: list[bool] = []

    def recording_read(directory: Path) -> dict[str, int] | None:
        try:
            asyncio.get_running_loop()
            loop_threads.append(True)
        except RuntimeError:
            loop_threads.append(False)
        return read_status(directory)

    monkeypatch.setattr(backup, "read_status", recording_read)
    monkeypatch.setattr(health_routes, "backup_states", StateCache())
    context: Any = SimpleNamespace(config=SimpleNamespace(backup_status_dir=tmp_path), clock=lambda: NOW)
    response = asyncio.run(health_routes.health_backup(context))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=30"
    assert loop_threads == [False]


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


def test_route_absent_without_setting(hub: HubHarness) -> None:
    assert hub.config.backup_status_dir is None
    response = hub.anon.get("/v1/health/backup")
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}


def test_route_ok(backup_hub: HubHarness, status_dir: Path) -> None:
    write_status(status_dir, hub_gauges())
    response = backup_hub.anon.get("/v1/health/backup")  # anonymous; the contract hook validates the body
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["reasons"] == []
    assert body["generations_fit"] == 11.2
    assert body["last_success_at"] == "2026-11-21T11:00:00.000Z"
    assert response.headers["cache-control"] == "public, max-age=30"
    assert "agent-hub-signature" not in response.headers
    for leak in (str(status_dir), "backup-status", STATUS_FILE, str(100 * GIB), "localhost"):
        assert leak not in response.text


def test_route_degraded_is_200(backup_hub: HubHarness, status_dir: Path) -> None:
    write_status(status_dir, hub_gauges(free=20 * GIB))
    response = backup_hub.anon.get("/v1/health/backup")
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
    response = backup_hub.anon.get("/v1/health/backup")
    assert response.status_code == 503
    body = response.json()
    assert body["error"] == "backup_unhealthy"
    assert (body["detail"]["status"], body["detail"]["reasons"]) == (status, reasons)
    assert set(body["detail"]) == {"status", "reasons", "last_success_at", "last_dump_at", "generations_fit"}
    assert response.headers["cache-control"] == "public, max-age=30"
    assert str(status_dir) not in response.text


def test_route_without_file_is_503_unknown(backup_hub: HubHarness, status_dir: Path) -> None:
    response = backup_hub.anon.get("/v1/health/backup")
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
    response = backup_hub.anon.get("/v1/health/backup")
    assert (response.status_code, response.json()["detail"]["status"]) == (503, "unknown")


def test_route_fifo_is_unknown(backup_hub: HubHarness, status_dir: Path) -> None:
    os.mkfifo(status_dir / STATUS_FILE)
    response = backup_hub.anon.get("/v1/health/backup")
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
    response = backup_hub.anon.get("/v1/health/backup")
    assert response.status_code == 503
    body = response.json()
    assert (body["error"], body["detail"]["status"], body["detail"]["reasons"]) == (
        "backup_unhealthy",
        "unknown",
        reasons,
    )
    assert response.headers["cache-control"] == "public, max-age=30"


def test_route_absent_prunable_with_little_space_warns(backup_hub: HubHarness, status_dir: Path) -> None:
    """1 GiB free, 10 GiB reserve, prunable space absent: a `200` without `"status":"ok"`, so the monitor warns."""
    write_status(status_dir, hub_gauges(free=1 * GIB, prunable=None))
    response = backup_hub.anon.get("/v1/health/backup")
    assert response.status_code == 200
    assert (response.json()["status"], response.json()["reasons"]) == ("degraded", ["space_unknown", "space_low"])
    assert '"status":"ok"' not in response.text


def test_route_reads_at_most_every_30_seconds(backup_hub: HubHarness, status_dir: Path) -> None:
    """The state is served for 30 s after its read, `max-age` is the rest of that time, then the file is read anew."""
    write_status(status_dir, hub_gauges())
    assert backup_hub.anon.get("/v1/health/backup").status_code == 200
    write_status(status_dir, hub_gauges(run_success=0))
    backup_hub.clock.advance(12)
    cached = backup_hub.anon.get("/v1/health/backup")
    assert (cached.status_code, cached.headers["cache-control"]) == (200, "public, max-age=18")
    backup_hub.clock.advance(18)
    response = backup_hub.anon.get("/v1/health/backup")
    assert (response.status_code, response.json()["detail"]["status"]) == (503, "failed")
    assert response.headers["cache-control"] == "public, max-age=30"
