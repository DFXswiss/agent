"""The states of a measuring run and of its jobs (ADR-2852), decided without a database.

A **run** goes `listing` (the hub plans its VMs from the two lists it holds), `measuring` (one VM per test run, one per
batch of endpoints), `entering` (VMs enter the results with the repository's own scripts, each at most `MAX_ROWS` of
them), `publishing` (the hub writes the commit and the pull request) and ends `done`, `failed` or `stopped`.

A **job** is one VM. A job whose VM the platform lost - a VM that went away, a set-up that failed - with rows that have
no result is placed once more for those; the second loss leaves it `unfinished`, and its rows without a report stay as
they were. A VM a device refused before it existed ran nothing: its job waits for another device and has lost nothing.
A red test run and an endpoint over its maximum are results: they are never repeated.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

from agent_hub.pulls.derive import storable
from agent_hub.pulls.list_entries import DEFAULT_MAX_MS, outgrown
from agent_hub.pulls.lists import MAX_DURATION, RUN, Row, one_line

LISTING, MEASURING, ENTERING, PUBLISHING = "listing", "measuring", "entering", "publishing"
DONE, FAILED, STOPPED = "done", "failed", "stopped"
WAITING, PLACED, UNFINISHED = "waiting", "placed", "unfinished"
"""The states of a job, with `DONE`."""
TEST, TIME, ENTER = "test", "time", "enter"
MAX_LOSSES = 2
NOTHING_MEASURED = "nothing_measured"
"""The reason of a run without a single result: it opens no pull request."""
NIGHT_BEGAN = "night_began"
"""The reason of a renewal the night took over from, because it still ran at `night.LAST`: the night's run measures its
rows with all the others (`agent_hub.measuring.night`)."""
NO_ORDER = "no_order"
"""The hub itself gave a placed VM back: it had no order for it (`agent_hub.measuring.orders.order`)."""
VERDICTS = ("pass", "fail")
MAX_LINE_BYTES = 4096
DEFAULT_MAXIMUM = int(DEFAULT_MAX_MS)
"""The maximum response time of an endpoint in ms where no reason is written down for a higher one: the owner's rule of
2026-12-30, as a whole number of the one place that defines it (`list_entries.DEFAULT_MAX_MS`, ADR-4525)."""
MAX_ROWS = 200
"""The most rows of one VM, and of one statement that writes rows: so a report stays within its maximum (ADR-1191)."""
NOT_STARTED = timedelta(minutes=15)
"""A device that did not start a VM placed on it within this time gives it back."""
OFFLINE = timedelta(minutes=15)
"""A device offline this long lost the VM it started, as for a placed CI check (`agent_hub.ciplace.store`)."""
SILENT = timedelta(hours=2)
"""A VM that has no end this long after its start is lost: a test VM lives at most 90 minutes (ADR-1849)."""
STANDS = SILENT + NOT_STARTED
"""A run nothing moved for this long stands still (`agent_hub.measuring.standstill`). Every VM that started ends or is
lost within `SILENT`, and a device gives a VM it did not start back after `NOT_STARTED`: so while one VM of the
organization runs after the other, something moves its runs more often than this, however long they take."""
MOVED = "measuring.moved"
"""The signal that something moved a run or ended it, sent after the commit (`agent_hub.measuring.signals`)."""
NO_ROOM = timedelta(hours=12)
"""A job that waited this long ends `unfinished` once no device started a VM of its organization within the same time.
While others start it only waits for its turn within the bounds (`settings.Bounds`)."""
MEASURED_WITHIN = timedelta(hours=20)
ENTERED_WITHIN = timedelta(hours=24)
"""The last limits, from the start of the run: a job that still waits then ends `unfinished`, whatever else goes on, so
that a run always ends. The first holds for a VM that measures, the second for one that enters the results. ADR-2852,
"Consequences", has the arithmetic: a sound night needs less, and every VM of a run of 02:00 has ended before 05:00 of
the next night."""
NO_DEVICE, TOO_LATE = "no_room", "too_late"
"""The reasons of a job that ended by `NO_ROOM`, and by a last limit."""
NOT_PLACED = "not_placed"
"""The reason while no device takes a VM that waits: of a run that stands still (`agent_hub.measuring.standstill`) and
of a row whose renewal waits for its VM (`agent_hub.measuring.renewal`)."""


def after_loss(losses: int, *, complete: bool) -> str:
    """The state of a job once the platform lost `losses` VMs of it; `complete` when every row it renews has its report,
    so nothing is left to repeat."""
    if complete:
        return DONE
    return WAITING if losses < MAX_LOSSES else UNFINISHED


def silent(now: datetime, *, placed_at: datetime, started_at: datetime | None, offline: datetime | None) -> str | None:
    """Why a placed job is not waited for any longer, or None while it is. `offline` is since when its device is
    offline, None while it is online."""
    if started_at is None:
        return "not_started" if now - placed_at >= NOT_STARTED else None
    if offline is not None and now - max(offline, started_at) >= OFFLINE:
        return "device_lost"
    return "vm_silent" if now - started_at >= SILENT else None


def fits(line: str, verdict: str) -> bool:
    """Whether the hub can keep what a VM reported for a row. A row whose report does not fit stays without a result: a
    report is content of the repository's scripts, so it must never hold its job or its run."""
    return verdict in VERDICTS and storable(line) and 1 <= len(line.encode()) <= MAX_LINE_BYTES


def duration(milliseconds: float | None) -> float | None:
    """A reported duration the hub can keep, else None."""
    return milliseconds if milliseconds is not None and 0 <= milliseconds <= MAX_DURATION else None


def limit(row: Row) -> float:
    """The maximum in ms the row is judged by, in every repository: its own, or the default for one that names none."""
    return DEFAULT_MAX_MS if row.maximum is None else row.maximum


def good(row: Row | None) -> bool:
    """Whether a row holds a good result: a run that passed, or a response time within its maximum (`limit`)."""
    if row is None or row.state != RUN:
        return False
    return row.result == "pass" if row.duration is None or row.result else row.duration <= limit(row)


def has_left(row: Row | None) -> bool:
    """Whether a row holds a response time that was an overrun when its ignore was given and is within its maximum now
    (`list_entries.outgrown`): that ignore holds no later overrun. A test run never does."""
    if row is None or row.state != RUN or row.duration is None or row.result:
        return False
    return outgrown(row.duration, limit(row))


def at_most(at: datetime, ended: datetime) -> datetime:
    """The time `at` a VM named for its run, never later than `ended`, the end of the run by the hub's own clock: that
    of a VM may be ahead."""
    return min(at, ended)


def ignored(row: Row, ended: datetime) -> bool:
    """Whether the ignore of a row reaches beyond its run (`at_most`). One that had come before then holds nothing."""
    return row.ignored_until is not None and (row.at is None or row.ignored_until > at_most(row.at, ended))


def replaces(was: str, becomes: str) -> bool:
    """Whether the hub can keep a line of a list as it was and as it is: one line each (`lists.one_line`), within the
    bound of a report."""
    return all(storable(line) and one_line(line) and len(line.encode()) <= MAX_LINE_BYTES for line in (was, becomes))


def following(state: str, jobs: Iterable[tuple[str, str]], *, measured: bool) -> tuple[str, str | None]:
    """The state of a run after its jobs `(kind, state)` changed, and the reason of a run that failed. `measured` says
    whether any of its rows has a report. A run none of whose results can be entered fails; one with unfinished rows
    goes on, because they are named in its pull request."""
    states = list(jobs)
    if any(job in (WAITING, PLACED) for _kind, job in states):
        return state, None
    if state == MEASURING:
        return (ENTERING, None) if measured else (FAILED, NOTHING_MEASURED)
    if state == ENTERING:
        return (PUBLISHING, None) if (ENTER, DONE) in states else (FAILED, "enter_unfinished")
    return state, None
