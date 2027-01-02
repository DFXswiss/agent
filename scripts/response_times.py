"""Merge the hub's request lines into the response-time file: the slowest request of every endpoint in the fed log.

`docs/platform/measurements/response-times.csv` holds one row per endpoint of the hub, with the duration of the slowest
request of its last fed log in ms, the time of the newest request of that log, until when the row is ignored, and the
maximum response time of the endpoint in ms with its reason (columns
`endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason`, rows sorted by path, then method, and one blank line
between two rows, so git merges changes of two neighbouring rows without a conflict; a file without these lines is read
as well and stays without them, and so is one from before the last columns). An endpoint that was never measured has the
row `<endpoint>,0,0,,500,`: `0` in both columns says that there is no measurement, never that the endpoint took 0 ms.

**The maximum** (owner's rule of 2026-12-30): every single request stays within `max_ms` of its own row. The default is
`DEFAULT_MAX_MS` of `scripts/list_entries.py`; more needs a `max_reason`, less needs none (`maximum_problem`). It stands
in the CSV file alone: no measurement and no entry changes it, only

    python3 scripts/response_times.py --maximum "<endpoint>" <ms> "<reason>"
    python3 scripts/response_times.py --table

where `--table` writes the maxima other than the default for the hub (`TABLE`), as `--maximum` and `--routes` do too.

The hub writes one line `hub.request` per request (`agent_hub.http.timing`), with the maximum it judged the request by:

    hub.request method=GET route=/v1/tasks/{task} kind=plain status=200 ms=12.3 max_ms=500 budget=ok statements=2 ...

The line itself names no time, so the time of a measurement is the timestamp in front of it, as the container log
writes it with `docker logs --timestamps` (`2026-12-24T08:58:05.531234567Z INFO:     hub.request ...`); an offset
other than `Z` is turned into UTC. The person or session that operates the hub feeds the lines after each release:

    timeout 24h docker logs --timestamps --follow <hub container> 2>&1 | python3 scripts/response_times.py

Every `hub.request` line counts, and the maximum holds for every single request (ADR-1191): the slowest request of the
fed log decides an endpoint (`<method> <route>`), never its newest line alone. Its row gets that duration and the time
of the endpoint's newest line in the log, up to which it was judged. A line the hub flags `budget=over` with a
duration that is not over its `max_ms` (it writes one decimal) counts as `ROUNDED` more than that maximum, so the hub's
verdict holds for a maximum of any decimals. The line names that maximum with ten digits, so the entered duration is
judged by the maximum of the endpoint's own row: it is over that one too, at every magnitude (`judged`). An endpoint
whose newest
line is not newer than its row keeps the row, except that the slower one of two logs that end with the same request
stays; a measured route the file does not hold yet is added. So feeding the same log twice, in any order of its lines,
or an older one, changes nothing (a time in the future, from a wrong clock, counts as older). What is no route of the
hub, such as `(unmatched)` for the requests no route serves, gets no row and is named on standard error. Lines that are
no `hub.request` line are ignored; a `hub.request` line without a timestamp in front or with a field that does not parse
is skipped and counted on standard error. Standard library only.

Every endpoint with a request over its maximum in the fed log is named on standard error with its count, also when a
newer row stays. `request-counts.csv` beside the file keeps, for each endpoint, how many requests its last fed log of
more than one had, how many of them were over its maximum and the time of the newest one (columns
`endpoint,requests,over_max,measured_at`, with the blank lines of the file). A single request, such as the one line
of a test VM, writes no count: its row says everything, and the count of the last log stays. Of two counted logs that
end at the same time, the row and the count come from the same one, and a count of that time without a request over the
bound goes when a single request puts the row over it. The counts have a file of their own because the readers of
the response times (the hub, the release gate, the merge of the lists) refuse a file with other columns. A file from
before 2026-12-30 counted the requests over the former bound of 100 ms: only its counts without one are read, because
the others say nothing about the maximum.

    python3 scripts/response_times.py --routes

reads no log. It gives every route of the hub exactly one row: a route the file does not hold yet gets `0,0`, and a row
of no route goes, named on standard error. The routes are those of the hub call inventory
(`docs/platform/hub-call-inventory/routes/`). A pull request that adds or removes a route runs it; the light test
`tests/platform/test_response_times.py` fails while a route has no row or a row has no route.
`scripts/response_times_check.py` judges the values.

Beside the routes the list holds a row for each piece of the hub's work that `measured-work.csv` beside the file names
(`WORK_FILE`, columns `work,test`): work that is no route of its own, such as a statement of a job, whose time a test
measured and whose bound the test no longer judges (ADR-3753). Its row is `WORK <name>`, and `--routes` gives it one
like a route. The test writes its figure as one line `hub.measured work=<name> ms=<ms> kind=work` on the hub's timing
logger (`tests/platform/hub/measured.py`), and the line is fed like a `hub.request` line. A file without
`measured-work.csv` beside it holds routes alone.

    python3 scripts/response_times.py --ignore "<endpoint>" 2027-01-10T00:00:00Z
    python3 scripts/response_times.py --unignore "<endpoint>"

set and take back `ignored_until`. Until that time the row holds nothing back, whatever it says; it lies at most
`IGNORE_DAYS` days ahead at every moment a check reads it (`ignored`). When it may be used says
`images/harness/topics/tests.md`. A value within the maximum of its row that is entered takes the time back
by itself, a slower one leaves it: a log with a request over the maximum never takes it back. Nothing
here changes a duration or its time. An `ignored_until` that is not after the `measured_at` of its row ignores
nothing: the nightly measuring run wrote it there to end an older ignore (`scripts/list_entries.py`).

A file whose header has no `ignored_until` yet keeps that form: only a row that is ignored gets the column, so a change
of one row changes no other line. `--column` gives the header and every row the column.

    python3 scripts/response_times.py --keep-production

merges lines of a test VM for endpoints no change touches, as the measuring run of develop does (ADR-2852). A test's
database is smaller than production's, so a value of a test VM says nothing against a slow one of production:
`production-values.csv` beside the file holds the values over their maximum measured in production, and a row of one of
them stays as it is, also its `ignored_until`, unless the test VM was slower than production. The row stays kept after
such a slower value too, until a value no slower than production's is entered without this option. Standard output names
each kept row with both values. The counts stay as they are.

A kept row is renewed by nobody, so it stays only while it holds nothing back until the next night's values can be
merged (`lasts`): its ignore still holds `RENEWAL_HOURS` ahead, or its value is at most `KEPT_HOURS` old. After that
the value of the test VM is entered like any other, by no hand and no new ignore. `production-values.csv` keeps the
value of production, and `scripts/response_times_check.py` goes on naming it.

A small database is no proof against a volume like production's either: `volume-values.csv` beside the file holds the
values over their maximum that the volume scenes measured (`scripts/measure_response_time.py --volume`, `update` with
`volume`), in the form of `production-values.csv`, and `--keep-production` keeps a row of one of them the same way and
as long. Only a measuring run of the scenes changes that file: it puts in each route it measured over its maximum and
takes out each one it measured within it. No run of the other list shows such an overrun, because a duration makes no
test run red (ADR-3753): once the row holds a faster value, that file alone keeps it, and
`scripts/response_times_check.py` names it. The lines of such a run replace a value of the file only as a row is
replaced (`replaces`): an older measurement, or a faster one of the same time, leaves the value. The run's standard
output marks each line `scene=volume` (`VOLUME_MARK`), so feeding it into another checkout treats the routes of those
lines as the run itself does, `volume-values.csv` included.

    python3 scripts/response_times.py --judge ["<endpoint>" ...]

judges the kept values again after a maximum changed: a value of `production-values.csv` or `volume-values.csv` within
the maximum of its row leaves its file, one over it stays, and no value changes. An endpoint it names stays in
`production-values.csv` too: production answered another request of it over the maximum, which the value of one request
does not show. The counts are written with the columns above.

    python3 scripts/response_times.py --resolve

resolves the conflict markers a merge left in the file: each endpoint gets its newer measurement of the two sides, and
`ignored_until` as `kept_until` says. The counts get their newer ones the same way.
`scripts/last_test_results.py` uses the functions about `ignored_until` and the markers for the list of the test runs.

While the file has a folder of its name beside it (`response-times/`), nobody changes the file: every call that enters
something adds one entry to that folder, and the list is the file with its entries (`scripts/list_entries.py`,
ADR-3245). Only a file without a row is still written as a whole.

    python3 scripts/response_times.py --show
    python3 scripts/response_times.py --fold <before>
    python3 scripts/response_times.py --new

print the list as it stands, write each row into the file that is another one than in `<before>`, an earlier output of
`--show`, and give the file a row without a measurement for each one only its entries have. The hub's measuring run of
develop alone changes the file, with the last two (`.agent/measuring.json`): it takes over the rows it entered itself,
never one that only another entry renewed.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import hashlib
import importlib.util
import io
import math
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, NamedTuple, TextIO

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "docs" / "platform" / "measurements" / "response-times.csv"
"""The response-time file of the repository."""
PRODUCTION = "production-values.csv"
"""The file beside it with the values of the endpoints that were over their maximum in production, in the form of
`OLDER[1]`."""
VOLUME_VALUES = "volume-values.csv"
"""The file beside it with the values over the maximum of the volume scenes, in the form of `PRODUCTION`."""
COUNTS = "request-counts.csv"
"""The file beside it with the requests of each endpoint's last fed log of more than one; there once a log was fed."""
COUNT_HEADER = ("endpoint", "requests", "over_max", "measured_at")
FORMER_COUNT_HEADER = ("endpoint", "requests", "over_100_ms", "measured_at")
"""The columns while one bound of 100 ms held for every endpoint (`read_counts`)."""
ROUTES = Path("docs", "platform", "hub-call-inventory", "routes")
"""The route files of the hub call inventory, below the root of a checkout: one per route and method of the hub."""
NEVER = "0"
"""Both values of an endpoint that was never measured; the hub writes a measured duration with a decimal (`0.0`)."""
HEADER = ("endpoint", "duration_ms", "measured_at", "ignored_until", "max_ms", "max_reason")
"""Its columns; a file or a row of `OLDER` is read as well."""
OLDER = (HEADER[:4], HEADER[:3])
"""The columns from before the maxima, and from before `ignored_until`."""
TABLE = Path("src", "agent_hub", "http", "maximum_table.py")
"""The maxima other than the default as the hub reads them, below the root of a checkout (`table_text`)."""
IGNORE_DAYS = 30
"""How far ahead an `ignored_until` of one of the two lists may lie. The one place of this number."""
RENEWAL_HOURS = 48
"""How long a row a night leaves as it is must still hold nothing back (`lasts`): a day until the next night, and one
more until somebody merged what that one entered."""
KEPT_HOURS = 24
"""How old a kept value without an ignore may be (`lasts`): it is then `RENEWAL_HOURS` away from the 72 hours of
`scripts/response_times_check.py`."""
UNTIL = "%Y-%m-%dT%H:%M:%SZ"
UNTIL_FORM = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
_AGAIN = 'set it again with the script of the list (`--ignore "<name>" <time>`) or take it back (`--unignore`)'
IGNORE_REASONS = {
    "ignored_unreadable": ("with an unreadable ignored_until", _AGAIN),
    "ignored_too_far": (f"ignored for over {IGNORE_DAYS} days", _AGAIN),
}
"""Why an `ignored_until` does not pass, in either list: the words of a message and what to do."""
LINE = re.compile(
    r"^(?P<at>\S+)\s.*?\bhub\.request\s+method=(?P<method>\S+)\s+route=(?P<route>\S+)\s.*?\bms=(?P<ms>\S+)"
)
"""A timestamped `hub.request` line: its timestamp, method, route and duration in ms."""
OVER = re.compile(r"\smax_ms=(?P<max>\S+)\s+budget=over(?:\s|$)")
"""The hub's own flag of a request over its maximum, which also marks one its duration rounds down to it."""
ROUNDED = 0.01
"""What a flagged request whose written duration is not over its maximum gets more than that maximum: the hub writes the
duration with one decimal, so the request took less than 0.05 ms more than it wrote, and this value keeps its row over
the maximum, whatever decimals that one has (`above`)."""
WRITTEN = 0.05
"""How much longer a request can have taken than its line says: the hub writes the duration with one decimal. A flagged
request whose written duration is within the maximum of its row was over that maximum when the maximum is at most this
much more than the written duration (`judged`)."""
WORK_LINE = re.compile(r"^(?P<at>\S+)\s.*?\bhub\.measured\s+work=(?P<route>\S+)\s.*?\bms=(?P<ms>\S+)")
"""A timestamped `hub.measured` line of a test: its timestamp, the name of the work and its duration in ms."""
VOLUME_MARK = " scene=volume"
"""What `slowest` of `scripts/measure_response_time.py --volume` appends to each line it gives: the line is a request
of a measuring run of the volume scenes, fed again (`update`)."""
VOLUME_LINE = re.compile(r"\sscene=volume(?:\s|$)")
"""A line with `VOLUME_MARK`."""
REQUEST = re.compile(r"\bhub\.(?:request|measured)\s")
"""Any `hub.request` or `hub.measured` line, also one that `LINE` or `WORK_LINE` does not take (counted as skipped)."""
WORK = "WORK"
"""What stands in the place of the method in the row of measured work (`WORK <name>`)."""
WORK_FILE = "measured-work.csv"
"""The file beside the list that names the measured work, each with the pytest ID of the test that measures it."""
WORK_HEADER = ("work", "test")
WORK_NAME = re.compile(r"[A-Za-z0-9_.:-]+", re.ASCII)
"""The name of a piece of work: one word, as the line of its figure writes it."""
FRACTION = re.compile(r"\.(\d+)")
"""The fraction of a second of a timestamp, which `datetime` takes with at most six digits."""
NUMBER = re.compile(r"[0-9]{1,18}")
"""A count of requests as the file writes it."""


class Row(NamedTuple):
    """One row: the endpoint, the duration of the slowest request of its last fed log in ms as written, the time of the
    newest request of that log (UTC), its `ignored_until` and its maximum with the reason, as written; an endpoint that
    was never measured has the duration `NEVER` and no time."""

    endpoint: str
    duration_ms: str = NEVER
    measured_at: datetime | None = None
    ignored_until: str = ""
    max_ms: str = ""
    max_reason: str = ""

    @property
    def maximum(self) -> float:
        """The maximum the row is judged by in ms, the default while it says none (`maximum_problem` names that)."""
        return entries.maximum(self.max_ms) or DEFAULT_MAX_MS


class Count(NamedTuple):
    """The requests of an endpoint in a fed log, how many of them were over its maximum and the time of the newest."""

    endpoint: str
    requests: int
    over: int
    measured_at: datetime


def ignored(until: str, now: datetime) -> tuple[datetime | None, str]:
    """Until when a row with this `ignored_until` is ignored at the time `now`, None when it is not, and the reason of
    `IGNORE_REASONS` for a value that is never valid. A time that has come is none: the row counts again."""
    if not until:
        return None, ""
    try:
        end = datetime.strptime(until, UNTIL).replace(tzinfo=UTC) if UNTIL_FORM.fullmatch(until) else None
    except ValueError:
        end = None
    if end is None:
        return None, "ignored_unreadable"
    if end > now + timedelta(days=IGNORE_DAYS):
        return None, "ignored_too_far"
    return end if end > now else None, ""


def settable(until: str, now: datetime) -> str:
    """`until`, when a row may be ignored until then from `now` on; ValueError otherwise."""
    if ignored(until, now)[0] is None:
        raise ValueError(
            f"{until}: not a time in the future, at most {IGNORE_DAYS} days ahead, such as"
            f" {now + timedelta(days=7):{UNTIL}}"
        )
    return until


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package, and `python3 -I` leaves it out of the path)."""
    spec = importlib.util.spec_from_file_location(f"response_times_{name}", Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entries = beside("list_entries")
DEFAULT_MAX_MS: float = entries.DEFAULT_MAX_MS
"""The maximum of an endpoint without one of its own, in ms."""
DEFAULT_TEXT = f"{DEFAULT_MAX_MS:g}"
"""It as the column `max_ms` says it."""
MAXIMUM_REASONS = {
    "no_maximum": ("without maximum", 'give it one: `scripts/response_times.py --maximum "<endpoint>" <ms>`'),
    "no_reason": (
        f"over {DEFAULT_TEXT} ms without reason",
        'write the reason: `scripts/response_times.py --maximum "<endpoint>" <ms> "<reason>"`',
    ),
}
"""Why the maximum of a row does not pass: the words of a message and what to do."""


def maximum_problem(row: Any) -> str:
    """The reason of `MAXIMUM_REASONS` the maximum of a row does not pass for, empty when it does: every row has one,
    and one above the default says why."""
    found = entries.maximum(row.max_ms)
    if found is None:
        return "no_maximum"
    return "no_reason" if found > DEFAULT_MAX_MS and not row.max_reason.strip() else ""


def bare(row: Any) -> Any:
    """A row of either list without its `ignored_until` and its maximum, to compare the runs or measurements alone."""
    return row._replace(**{name: "" for name in HEADER[3:] if name in row._fields})


def limited(row: Any, held: Any) -> Any:
    """The row with the maximum and the reason of the row `held` of its endpoint, None for an endpoint without one."""
    return row if held is None else row._replace(max_ms=held.max_ms, max_reason=held.max_reason)


def kept_until(mine: Any, old: Any, base: Any, won: Any, good: bool) -> str:
    """The `ignored_until` of the row a merge of `mine` and `base` gives, for either list; `old` is their common
    ancestor. A good result (`good`) that replaces another one brings its own, so it takes an older time back; else the
    side that changed the time since `old` decides, and the later time when both did."""
    if good and bare(mine) != bare(base):
        return str((mine if bare(won) == bare(mine) else base).ignored_until)
    if mine.ignored_until == old.ignored_until:
        return str(base.ignored_until)
    if base.ignored_until == old.ignored_until:
        return str(mine.ignored_until)
    return str(max(mine.ignored_until, base.ignored_until))


def kept_maximum(mine: Row, old: Row, base: Row) -> Row:
    """The row whose maximum a merge of `mine` and `base` gives; `old` is their common ancestor. The side that
    changed it decides, and the lower maximum when both did; a side from before the maxima says none."""
    if not (mine.max_ms and base.max_ms):
        return mine if mine.max_ms else base
    if (mine.max_ms, mine.max_reason) == (old.max_ms, old.max_reason):
        return base
    if (base.max_ms, base.max_reason) == (old.max_ms, old.max_reason):
        return mine
    return min(mine, base, key=lambda row: row.maximum)


def sides(text: str) -> tuple[str, str, str]:
    """The two sides of a file with the conflict markers of a merge and their common ancestor: `(mine, ancestor,
    base)`. A line outside of a conflict belongs to all three; the ancestor is empty when the markers do not show it.
    ValueError for a conflict without its end."""
    mine: list[str] = []
    old: list[str] = []
    base: list[str] = []
    everywhere = (mine, old, base)
    here: tuple[list[str], ...] = everywhere
    for line in text.splitlines(keepends=True):
        if line.startswith("<<<<<<<"):
            here = (mine,)
        elif line.startswith("|||||||"):
            here = (old,)
        elif line.startswith("======="):
            here = (base,)
        elif line.startswith(">>>>>>>"):
            here = everywhere
        else:
            for part in here:
                part.append(line)
    if here is not everywhere:
        raise ValueError("a conflict has no end marker")
    shown = "\n|||||||" in text
    return "".join(mine), "".join(old) if shown else "", "".join(base)


def newer(row: Row | Count, held: Row | Count | None) -> bool:
    """Whether the measurement `row` is newer than `held`, or nothing was measured yet. A time in the future comes from
    a wrong clock, so it counts as older than every other time."""
    if held is None or held.measured_at is None:
        return True
    if row.measured_at is None:
        return False
    now = datetime.now(UTC)
    return (row.measured_at <= now, row.measured_at) > (held.measured_at <= now, held.measured_at)


def replaces(row: Row, held: Row | None) -> bool:
    """Whether the measurement `row` replaces the row `held`: when it is newer, or slower and of the same time. Two logs
    that end with the same request can reach back differently far, and the shorter one never hides the slow request of
    the longer one."""
    if held is None or newer(row, held):
        return True
    return row.measured_at == held.measured_at and float(row.duration_ms) > float(held.duration_ms)


def later(count: Count, row: Row | None, held: Count | None, before: Row | None) -> bool:
    """Whether `count` replaces `held`; `row` and `before` are the rows beside them. It does when it is newer. Of the
    same time, the log with the slower request counts, as it decides the row (`replaces`), then the one with more
    requests over the maximum, then the one with more requests."""
    if held is None or newer(count, held):
        return True
    if count.measured_at != held.measured_at:
        return False
    if row is not None and before is not None and row.measured_at == before.measured_at == count.measured_at:
        slowest, other = float(row.duration_ms), float(before.duration_ms)
        if slowest != other:
            return slowest > other
    return (count.over, count.requests) > (held.over, held.requests)


def inventory() -> ModuleType:
    """`tests/platform/hub_call_inventory.py`, the one reader of the inventory's files (standard library only)."""
    name = "response_times_hub_call_inventory"
    path = ROOT / "tests" / "platform" / "hub_call_inventory.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # its dataclass looks its module up while the module runs
    spec.loader.exec_module(module)
    return module


def endpoints(root: Path = ROOT) -> set[str]:
    """Every route of the hub in the checkout `root` as the hub names it in its lines (`GET /v1/tasks/{task}`); the hub
    writes the method of a WebSocket as `GET`. ValueError when a route file has another form or there is none."""
    reader = inventory()
    found = set()
    for path in sorted((root / ROUTES).iterdir()):
        (method, route, _auth, _kind), _state = reader.read_route(path)
        found.add(f"{'GET' if method == 'WEBSOCKET' else method} {route}")
    if not found:
        raise ValueError(f"no route file in {ROUTES}")
    return found


def work_of(path: Path) -> dict[str, str]:
    """The measured work beside the list at `path` (`WORK_FILE`): each row name (`WORK <name>`) with the pytest ID of
    the test that measures it; none when the file is missing. ValueError for a file of another shape."""
    file = path.with_name(WORK_FILE)
    if not file.exists():
        return {}
    lines = cells(file.read_text(encoding="utf-8"))
    if not lines or tuple(lines[0]) != WORK_HEADER:
        raise ValueError(f"the header of {WORK_FILE} is not {','.join(WORK_HEADER)}")
    found: dict[str, str] = {}
    for number, fields in enumerate(lines[1:], start=2):
        if not fields:
            continue
        name = f"{WORK} {fields[0]}"
        if len(fields) != len(WORK_HEADER) or not WORK_NAME.fullmatch(fields[0]) or not fields[1] or name in found:
            raise ValueError(f"line {number} of {WORK_FILE} is no row of its own of {','.join(WORK_HEADER)}")
        found[name] = fields[1]
    return found


def listed(root: Path = ROOT) -> set[str]:
    """Every name the list of the checkout `root` holds a row for: the routes of the hub (`endpoints`) and the measured
    work beside the list (`work_of`)."""
    return set(endpoints(root)) | set(work_of(root / FILE.relative_to(ROOT)))


def timestamp(text: str) -> datetime | None:
    """The UTC time of an ISO-8601 timestamp with a time zone (`Z` or an offset), else None; digits of the fraction
    beyond milliseconds are cut."""
    text = FRACTION.sub(lambda found: "." + found.group(1)[:6], text, count=1)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    try:
        moment = moment.astimezone(UTC)
    except OverflowError:  # an offset that leads out of the years 1 to 9999
        return None
    # the file keeps milliseconds, so times compare at milliseconds: an older line of the same millisecond never wins
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


def written(moment: datetime) -> str:
    """The time as the file writes it: UTC with milliseconds (`2026-12-24T08:58:05.531Z`)."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def duration(text: str) -> str | None:
    """A duration in ms as the hub writes it (a number >= 0), else None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return text if math.isfinite(value) and value >= 0 else None


def measurement(line: str) -> Row | None:
    """The measurement of a timestamped `hub.request` or `hub.measured` line, else None. A request the hub flags over
    its maximum (`budget=over`) is over it here too, also when its written duration rounds down to that maximum or
    below it (`ROUNDED`)."""
    found = LINE.match(line) or WORK_LINE.match(line)
    if found is None:
        return None
    moment, ms = timestamp(found.group("at")), duration(found.group("ms"))
    if moment is None or ms is None:
        return None
    limit = None if (over := OVER.search(line)) is None else entries.maximum(over.group("max"))
    if limit is not None and float(ms) <= limit:
        ms = above(limit)
    method = found.group("method") if found.re is LINE else WORK
    # `NEVER` is no duration in the file, so a whole `0` gets the decimal the hub writes
    return Row(f"{method} {found.group('route')}", "0.0" if ms == NEVER else ms, moment)


def above(maximum: float) -> str:
    """A duration in ms over this maximum, as little over it as the file can say: `ROUNDED` more with two decimals,
    which take at most 0.005 off, and where a number of that size cannot hold so small a step, the next number it can
    hold. What it returns reads back as a number over the maximum, at every magnitude and precision."""
    step = math.nextafter(maximum, math.inf)
    return next(text for text in (f"{maximum + ROUNDED:.2f}", f"{step:.2f}", repr(step)) if float(text) > maximum)


def judged(line: str, limits: Mapping[str, Row]) -> Row | None:
    """The measurement of a line (`measurement`) with the maximum of the row of its endpoint in `limits` (`limited`),
    else None. The line names its maximum with ten digits and its duration with one decimal, so a request the hub flags
    over its maximum can read as within the maximum of its own row: it is entered over that one (`above`) when the
    written duration reaches it (`WRITTEN`). A request flagged by another maximum than the row has, which its written
    duration cannot reach, stays as the line says it."""
    row, found = measurement(line), LINE.match(line) or WORK_LINE.match(line)
    if row is None or found is None or row.endpoint not in limits:
        return row
    held: Row = limited(row, limits[row.endpoint])
    if OVER.search(line) is None or not within(held) or held.maximum > float(found.group("ms")) + WRITTEN:
        return held
    return held._replace(duration_ms=above(held.maximum))


def newest(lines: Iterable[str]) -> tuple[dict[str, Row], int]:
    """The newest measurement of every endpoint in `lines` and the count of `hub.request` lines that were skipped. Of
    two measurements of the same time the first one stays. It picks the one answer a test measures
    (`scripts/measure_response_time.py`) and never judges a log (`fed`)."""
    found: dict[str, Row] = {}
    skipped = 0
    for line in lines:
        if not REQUEST.search(line):
            continue
        row = measurement(line)
        if row is None:
            skipped += 1
            continue
        if newer(row, found.get(row.endpoint)):
            found[row.endpoint] = row
    return found, skipped


def fed(
    lines: Iterable[str], limits: Mapping[str, Row] = MappingProxyType({})
) -> tuple[dict[str, Row], dict[str, Count], int]:
    """What the log `lines` says of every endpoint: the duration of its slowest request with the time of its newest one,
    the counts of its requests, and the count of `hub.request` lines that were skipped. Each request is judged by the
    maximum of its endpoint in the rows `limits` (`judged`). It keeps no line, so a log of any length can be fed."""
    rows: dict[str, Row] = {}
    counts: dict[str, Count] = {}
    skipped = 0
    for line in lines:
        if not REQUEST.search(line):
            continue
        row = judged(line, limits)
        if row is None or row.measured_at is None:
            skipped += 1
            continue
        name = row.endpoint
        held, seen = rows.get(name, row), counts.get(name, Count(name, 0, 0, row.measured_at))
        last = row if newer(row, seen) else seen
        assert last.measured_at is not None
        rows[name] = max(held, row, key=lambda one: float(one.duration_ms))._replace(measured_at=last.measured_at)
        counts[name] = Count(name, seen.requests + 1, seen.over + (not within(row)), last.measured_at)
    return rows, counts, skipped


def cells(text: str) -> list[list[str]]:
    """The lines of a CSV text as fields; ValueError when it is none."""
    try:
        return list(csv.reader(io.StringIO(text)))
    except csv.Error as error:  # no ValueError by itself, for example a field over the reader's limit
        raise ValueError(f"no readable CSV: {error}") from error


def read_counts(text: str) -> dict[str, Count]:
    """The counts of the text of `COUNTS`, by endpoint, of one with `FORMER_COUNT_HEADER` those without a request over
    the former bound; ValueError for a file of another shape."""
    lines = cells(text)
    former = bool(lines) and tuple(lines[0]) == FORMER_COUNT_HEADER
    if lines and not former and tuple(lines[0]) != COUNT_HEADER:
        raise ValueError(f"the header of {COUNTS} is {','.join(lines[0])!r}, not {','.join(COUNT_HEADER)!r}")
    counts: dict[str, Count] = {}
    for number, fields in enumerate(lines[1:], start=2):
        if not fields:
            continue
        count = count_of(fields)
        if count is None or count.endpoint in counts:
            raise ValueError(f"line {number} of {COUNTS} is no row of its own of {','.join(COUNT_HEADER)}")
        counts[count.endpoint] = count
    return {name: count for name, count in counts.items() if not (former and count.over)}


def count_of(fields: Sequence[str]) -> Count | None:
    """The count of the fields of one line of `COUNTS`, None when they have another form."""
    if len(fields) != len(COUNT_HEADER):
        return None
    endpoint, requests, over, at = fields
    moment = timestamp(at)
    if moment is None or not (NUMBER.fullmatch(requests) and NUMBER.fullmatch(over)) or int(over) > int(requests):
        return None
    return Count(endpoint, int(requests), int(over), moment)


def read(text: str) -> dict[str, Row]:
    """The rows of the file's text, by endpoint, with or without blank lines between them; ValueError for a file of
    another shape."""
    lines = cells(text)
    if not lines:
        return {}
    header = lines[0]
    if tuple(header) not in (HEADER, *OLDER):
        raise ValueError(f"the header is {','.join(header)!r}, not {','.join(HEADER)!r}")
    rows: dict[str, Row] = {}
    for number, fields in enumerate(lines[1:], start=2):
        if not fields:
            continue
        row = row_of(fields)
        if row is None or row.endpoint in rows:
            raise ValueError(f"line {number} is no row of its own of {','.join(HEADER)}")
        rows[row.endpoint] = row
    return rows


def row_of(fields: Sequence[str]) -> Row | None:
    """The row of the fields of one line of the file, None when they have another form; `NEVER` in only one of the two
    values is no row."""
    if len(fields) not in {len(header) for header in (HEADER, *OLDER)}:
        return None
    endpoint, ms, at, *rest = *fields, *[""] * (len(HEADER) - len(fields))
    if NEVER in (ms, at):
        return Row(endpoint, NEVER, None, *rest) if ms == at else None
    moment = timestamp(at)
    return None if moment is None or duration(ms) is None else Row(endpoint, ms, moment, *rest)


def merged(held: Mapping[str, Row], found: Mapping[str, Row]) -> list[Row]:
    """The rows of the file after the measurements of `found` that replace theirs (`replaces`), sorted by path, then
    method. One within the maximum of its row takes the `ignored_until` of the row back, a slower one keeps it, unless
    it was given for an overrun the row has left since (`outgrown` of `scripts/list_entries.py`); the row keeps its
    maximum."""
    rows = dict(held)
    for endpoint, measured in found.items():
        before = rows.get(endpoint)
        row = limited(measured, before)
        if replaces(row, before):
            until = "" if before is None or within(row) or has_left(before) else before.ignored_until
            rows[endpoint] = row._replace(ignored_until=until)
    return sorted(rows.values(), key=order)


def production_kept(
    held: Mapping[str, Row], found: Mapping[str, Row], production: Mapping[str, Row], now: datetime
) -> list[str]:
    """The endpoints of `found` whose row holds a value of `PRODUCTION` that a test VM does not replace at the time
    `now`: the row is still that value, or a slower one entered since, the new one is no slower than production was, and
    the row holds nothing back until a later night renewed it (`lasts`)."""
    kept = []
    for endpoint in sorted(found.keys() & held.keys() & production.keys()):
        row, real = held[endpoint], production[endpoint]
        same = row.measured_at == real.measured_at or float(row.duration_ms) > float(real.duration_ms)
        if same and float(found[endpoint].duration_ms) <= float(real.duration_ms) and lasts(row, now):
            kept.append(endpoint)
    return kept


def lasts(row: Row, now: datetime) -> bool:
    """Whether a row nobody renews at the time `now` holds nothing back until the values of the next night can be merged
    (`RENEWAL_HOURS`, `KEPT_HOURS`)."""
    if ignored(row.ignored_until, now + timedelta(hours=RENEWAL_HOURS))[0] is not None:
        return True
    return row.measured_at is not None and now - row.measured_at <= timedelta(hours=KEPT_HOURS)


def within(row: Row) -> bool:
    """Whether the row holds a measurement within its maximum."""
    return row.measured_at is not None and float(row.duration_ms) <= row.maximum


def has_left(row: Row) -> bool:
    """Whether the row was an overrun when its time was given and is within its maximum now: that time holds no later
    overrun."""
    return row.measured_at is not None and bool(entries.outgrown(float(row.duration_ms), row.maximum))


def resolved(text: str, routes: Iterable[str]) -> list[Row]:
    """The rows of a file with the conflict markers of a merge, one for each of `routes`: the newer measurement of the
    two sides, the slower one of the same time (module docstring)."""
    mine, old, base = (read(side) for side in sides(text))
    rows = []
    for name in routes:
        ours, theirs = mine.get(name), base.get(name)
        if ours is None or theirs is None:
            rows.append(ours or theirs or Row(name))
            continue
        before = old.get(name, Row(name))
        won = limited(ours if replaces(ours, theirs) else theirs, kept_maximum(ours, before, theirs))
        until = kept_until(ours, before, theirs, won, within(won))
        rows.append(won._replace(ignored_until=until))
    return sorted(rows, key=order)


def counted(
    held: Mapping[str, Count], before: Mapping[str, Row], found: Mapping[str, Count], rows: Mapping[str, Row]
) -> dict[str, Count]:
    """The counts `held` beside the rows `before`, after those of `found` beside `rows` that replace theirs
    (`later`)."""
    won = dict(held)
    for name, count in found.items():
        if later(count, rows.get(name), held.get(name), before.get(name)):
            won[name] = count
    return won


def without_singles(counts: Mapping[str, Count], rows: Iterable[Row]) -> dict[str, Count]:
    """The `counts` without those that name no request over the maximum although the row of the same time is over it: a
    single request, which writes no count, decided that row."""
    slow = {(row.endpoint, row.measured_at) for row in rows if row.measured_at is not None and not within(row)}
    return {name: count for name, count in counts.items() if count.over or (name, count.measured_at) not in slow}


def order(row: Row | Count) -> tuple[str, str]:
    """The order of the file: the path (the route), then the method."""
    method, _, path = row.endpoint.partition(" ")
    return path, method


def apart(text: str) -> bool:
    """Whether the file has a blank line between its rows. One of fewer than two rows does not show it and gets them."""
    return "\n\n" in text or len(text.splitlines()) < 3


def full(text: str, header: Sequence[str] = HEADER) -> bool:
    """Whether every row of a file of either list is written with its last column: its header has it (one of the two
    headers in the conflict of a merge), or there is no file yet."""
    return not text or ",".join(header) in text.splitlines()


def line_of(values: Sequence[str], every: bool) -> Sequence[str]:
    """The fields of a line of either list: without an empty last one, unless `every` row has it (`full`)."""
    return values if every or values[-1] else values[:-1]


def header_of(text: str) -> tuple[str, ...]:
    """The columns a file with this text is written with: the most any header in it has (two in the conflict of a
    merge), or all of them for a file that has none yet."""
    lines = text.splitlines()
    return next((header for header in (HEADER, *OLDER) if ",".join(header) in lines), HEADER)


def text_of(rows: Sequence[Row], blank: bool = True, header: Sequence[str] = HEADER) -> str:
    """The file's text of `rows` with the columns of `header`, and with a blank line between two of them unless `blank`
    is false. A header without `ignored_until` has it only in a row that is ignored."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    for number, row in enumerate(rows):
        if number and blank:
            out.write("\n")
        at = written(row.measured_at) if row.measured_at else NEVER
        values = (row.endpoint, row.duration_ms, at, *row[3:])
        writer.writerow(values if len(header) == len(HEADER) else line_of(values[:4], len(header) == 4))
    return out.getvalue()


def counts_text(counts: Iterable[Count]) -> str:
    """The text of `COUNTS`, in the order of the response-time file and with a blank line between two rows."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COUNT_HEADER)
    for number, count in enumerate(sorted(counts, key=order)):
        if number:
            out.write("\n")
        writer.writerow((count.endpoint, count.requests, count.over, written(count.measured_at)))
    return out.getvalue()


def file_rows(path: Path) -> dict[str, Row]:
    """The rows of the file at `path` alone, none when it is missing."""
    return read(path.read_text(encoding="utf-8")) if path.exists() else {}


def values_of(rows: Iterable[Row]) -> dict[str, tuple[str, ...]]:
    """The rows as `list_entries` takes them, without their maxima, which no entry holds."""
    return {
        row.endpoint: (row.duration_ms, written(row.measured_at) if row.measured_at else NEVER, row.ignored_until)
        for row in rows
    }


def form_of(rows: Mapping[str, Row]) -> Any:
    """The form of the list (`list_entries.TIMES`) with the maxima of these rows."""
    return entries.TIMES.limited({name: row.maximum for name, row in rows.items()})


def with_entries(base: Mapping[str, Row], texts: Mapping[str, str], production: str = "") -> dict[str, Row]:
    """The rows of the list whose file has the rows `base` and whose entries have these `texts`, each with its maximum
    of the file; `production` is the text of `PRODUCTION` beside it. ValueError for an entry with a value of another
    form."""
    if not texts:
        return dict(base)
    rows: dict[str, Row] = {}
    real = entries.rows_in(entries.TIMES, production)
    for name, values in entries.merged(form_of(base), values_of(base.values()), texts, real).rows.items():
        row = row_of((name, *values))
        if row is None:
            raise ValueError(f"{name}: an entry holds a value of another form")
        rows[name] = limited(row, base.get(name))
    return rows


def held_in(path: Path) -> dict[str, Row]:
    """The rows of the list at `path`, its entries included, none when it is missing."""
    return with_entries(file_rows(path), entries.held(path), entries.production_of(entries.TIMES, path))


def list_text(path: Path) -> str:
    """The text of the list at `path` with its entries, for a reader that judges each row itself."""
    text, form = path.read_text(encoding="utf-8"), entries.TIMES
    return str(entries.merged_text(form, text, entries.held(path), entries.production_of(form, path)))


def counts_beside(path: Path) -> dict[str, Count]:
    """The counts in the file `COUNTS` beside the response-time file `path`, none when it is missing."""
    file = path.with_name(COUNTS)
    return read_counts(file.read_text(encoding="utf-8")) if file.exists() else {}


@contextlib.contextmanager
def alone(path: Path) -> Iterator[None]:
    """Hold the file at `path` from reading to writing: a second run waits, so neither loses the row of the other. The
    lock is on the directory, because the file itself is replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        yield
    finally:
        os.close(directory)


@contextlib.contextmanager
def scratch(prefix: str, parent: Path | None = None) -> Iterator[str]:
    """A temporary directory. One that cannot be removed at the end is named on standard error and changes no result:
    what was written before stands."""
    directory = tempfile.mkdtemp(prefix=prefix, dir=parent)
    try:
        yield directory
    finally:
        try:
            shutil.rmtree(directory)
        except OSError as error:
            print(f"the temporary directory {directory} was not removed: {error}", file=sys.stderr)


def put(path: Path, text: str) -> None:
    """Write the file at `path` (created when missing) in one replace."""
    with scratch(".response-times-", path.parent) as directory:
        temporary = Path(directory, path.name)
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)


def given(row: Row) -> Row:
    """The row with the default for a maximum it does not say, as the file holds it."""
    return row if row.max_ms else row._replace(max_ms=DEFAULT_TEXT)


def store(path: Path, rows: Sequence[Row], every: bool = False) -> None:
    """Write the file at `path` in the form it has (`apart`, `header_of`), a row without a maximum with the default;
    with `every` each row gets the column `ignored_until`."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    header = header_of(text)
    put(path, text_of([given(row) for row in rows], apart(text), OLDER[0] if every and header == OLDER[1] else header))


Reads = Callable[[dict[str, Any], Mapping[str, str]], Any]
"""`with_entries` of the list: ValueError for an entry it cannot read."""


def unchanged(path: Path, blob: str) -> str | None:
    """The text of the file at `path` when it is there with the content git names `blob`, else None. It is read once:
    a call may replace the file at any moment, and the text must be the one that was compared."""
    try:
        data = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None  # also when a file took the place of the folder, or a folder the one of the entry
    if hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest() != blob:
        return None
    return io.StringIO(data.decode("utf-8"), newline=None).read()  # line ends as `read_text` gives them


def entry_at(git: Callable[..., str], root: Path, commit: str, name: str, reads: Reads) -> str | None:
    """The text of the entry `name` as it is in the repository `root`, or for a removed one at `commit`
    (`from_commit`): the light check has the history without the contents of its files."""
    try:
        return (root / name).read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return from_commit(git, commit, name, reads)


def from_commit(git: Callable[..., str], commit: str, name: str, reads: Reads) -> str | None:
    """The text of the entry `name` at `commit`, None for one that `reads` cannot read: removed, it is no entry any
    more, while one that is still there is an error for whoever reads it."""
    try:
        text = git("show", f"{commit}:{name}")
        reads({}, {Path(name).name: text})
    except ValueError:  # also a text that is no UTF-8
        return None
    return text


def entries_at(git: Callable[..., str], root: Path, file: Path, commit: str, reads: Reads) -> dict[str, str]:
    """The entries the list `file` of the repository `root` had at `commit`. One that is still the same is read here
    (`unchanged`): the light check has the history without the contents of its files. A removed one, and one the branch
    changed in place, which nobody may do, is read from the commit (`from_commit`)."""
    listed = git("ls-tree", commit, "--", f"{entries.folder(file).as_posix()}/").splitlines()
    texts: dict[str, str] = {}
    for about, _tab, name in (line.partition("\t") for line in listed):
        if name.endswith(".csv"):
            text = unchanged(root / name, about.split()[2])
            if text is None:
                text = from_commit(git, commit, name, reads)
            if text is not None:
                texts[Path(name).name] = text
    return texts


def branch_entries(
    git: Callable[..., str], root: Path, file: Path, reads: Reads, *, start: str, base: str
) -> dict[str, str]:
    """The entries of the list `file` this branch added since `start`, also one that is not committed yet and one it
    removed again; none that `base` ever had, however it came here. A removed one that `reads` cannot read is no
    entry any more, so a wrong file holds the branch only as long as it is there."""
    place = f"{entries.folder(file).as_posix()}/"
    added = ("-c", "--no-renames", "--diff-filter=A", "--format=@%H", "--name-only", f"{start}..HEAD")
    found: dict[str, str | None] = {}
    commit = ""
    for line in git("log", "--full-history", *added, "--", place).splitlines():
        if line.startswith("@"):
            commit = line[1:]
        elif line.endswith(".csv"):
            found[line] = entry_at(git, root, commit, line, reads)
    committed = set(git("ls-tree", "--name-only", "HEAD", "--", place).splitlines())
    here = {place + name: text for name, text in entries.held(root / file).items()}
    found |= {name: text for name, text in here.items() if name not in committed}
    return {
        Path(name).name: text
        for name, text in found.items()
        if text is not None and not git("log", "-1", "--full-history", "--format=%H", base, "--", name)
    }


def since(ran: datetime) -> str:
    """The option of `git log` that leaves out the commits from before a run of the time `ran`, none of which holds it.
    The clock of the run may be `CLOCKS` ahead of the one of the commit (`list_entries`)."""
    return f"--since={(ran - entries.CLOCKS).replace(microsecond=0).isoformat()}"


def fetch(git: Callable[..., str], blobs: Iterable[str]) -> None:
    """Fetch these blobs at once into a clone without the contents of its files, as `read_blobs` of the check of the
    runner raises does: git fetches each one it lacks on its own."""
    wanted = sorted(set(blobs))
    if wanted and git("config", "--default", "false", "--get", "remote.origin.promisor").strip() == "true":
        negotiation = ("-c", "fetch.negotiationAlgorithm=noop")
        git(*negotiation, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin", *wanted)


FIRST_FIELD = r'([0-9a-f]{8,}( [^,"]*)?|"[0-9a-f]{8,} ([^"]|"")*")'
"""The first field of a line of an entry, as an extended regular expression of git: its mark with the random characters
a new one has behind it, then the task that repairs the row or, quoted where it has a comma or a quote, its overrun
(`list_entries`)."""


def held_by(
    git: Callable[..., str], file: Path, form: Any, base: str, runs: Iterable[tuple[str, str]]
) -> set[tuple[str, str]]:
    """Those of the `runs`, each a name and a time, that the list `file` held at any time in the history of `base`, in
    the file or in an entry. No commit from before a run holds it (`since`), so only the later ones are read."""
    ran = {run: at for run in runs if (at := entries.moment(run[1])) is not None}
    if not ran:
        return set()
    places = (file.as_posix(), f"{entries.folder(file).as_posix()}/")
    every = ("--full-history", "-m", "--no-renames")
    changed = git("log", "--format=", "--raw", "--no-abbrev", *every, since(min(ran.values())), base, "--", *places)
    fetch(git, (blob for line in changed.splitlines() if line for blob in line.split()[2:4] if blob.strip("0")))
    found = set()
    for run, moment in ran.items():
        name, at = map(re.escape, run)
        lines = rf'^("?{name}"?,([^,]*,){{{form.time}}}{at}|{FIRST_FIELD},{at},(.*,)?"?{name}"?$)'
        search = (*every, "--text", since(moment), f"-G{lines}")
        if git("log", "-1", "--format=%H", *search, base, "--", *places):
            found.add(run)
    return found


def runs_in(
    form: Any, added: Mapping[str, str], of_base: Callable[[set[tuple[str, str]]], set[tuple[str, str]]]
) -> list[Any]:
    """The runs these entries bring, as pairs of name and values. A line that sets or takes back `ignored_until` repeats
    the run of its row, so it brings none that the base ever held (`of_base`), whatever the lists between say."""
    lines = [
        (name, values)
        for file, text in sorted(added.items())
        for name, values in entries.read(form, file, text).items()
        if entries.moment(values[form.time]) is not None and values[-1] != entries.GONE
    ]
    repeated = of_base({(name, values[form.time]) for name, values in lines if values[-1]})
    return [(name, values) for name, values in lines if not values[-1] or (name, values[form.time]) not in repeated]


def save(path: Path, rows: Sequence[Row], now: datetime | None = None) -> None:
    """Make `rows` the list at `path`: with an entry where the list has a folder for them, else in the file, which also
    takes all of them while it has no row."""
    base = file_rows(path)
    if base and entries.folder(path).is_dir():
        entries.write(form_of(base), path, values_of(base.values()), values_of(rows), now or datetime.now(UTC))
    else:
        store(path, rows)


def store_counts(path: Path, held: Mapping[str, Count], counts: Mapping[str, Count]) -> None:
    """Write `counts` into the file `COUNTS` beside the response-time file `path`, unless it holds them already."""
    if counts != held:
        put(path.with_name(COUNTS), counts_text(counts.values()))


def production_values(path: Path) -> dict[str, Row]:
    """The values of `PRODUCTION` beside the response-time file `path`, none when it is missing."""
    file = path.with_name(PRODUCTION)
    return read(file.read_text(encoding="utf-8")) if file.exists() else {}


def volume_values(path: Path) -> dict[str, Row]:
    """The values of `VOLUME_VALUES` beside the response-time file `path`, none when it is missing."""
    file = path.with_name(VOLUME_VALUES)
    return read(file.read_text(encoding="utf-8")) if file.exists() else {}


def slower(one: Mapping[str, Row], other: Mapping[str, Row]) -> dict[str, Row]:
    """Both sets of values, the slower one of an endpoint that has two."""
    both = dict(one)
    for name, row in other.items():
        if name not in both or float(row.duration_ms) > float(both[name].duration_ms):
            both[name] = row
    return both


def judge(path: Path, over: Collection[str]) -> list[str]:
    """Judge the values beside the response-time file `path` again by the maxima of its rows (module docstring); what
    left. ValueError for one of `over` without a value of production."""
    left = []
    with alone(path):
        rows = file_rows(path)
        for name, stays in ((PRODUCTION, frozenset(over)), (VOLUME_VALUES, frozenset())):
            file = path.with_name(name)
            held = read(file.read_text(encoding="utf-8")) if file.exists() else {}
            if missing := sorted(stays - held.keys()):
                raise ValueError(f"{name} has no value of {', '.join(missing)}")
            gone = {one for one, row in held.items() if one not in stays and within(limited(row, rows.get(one)))}
            if gone:
                kept = [row for one, row in held.items() if one not in gone]
                put(file, text_of(sorted(kept, key=order), header=OLDER[1]))
            left += [f"{name}: {one}: {held[one].duration_ms} ms is within its maximum" for one in sorted(gone)]
        counts = path.with_name(COUNTS)
        if counts.exists():
            put(counts, counts_text(counts_beside(path).values()))
    return left


def store_volume(path: Path, measured: Mapping[str, Row]) -> None:
    """Put the values over the maximum of a measuring run of the volume scenes into `VOLUME_VALUES` beside `path`, and
    take out those it measured within it, each only when its measurement replaces the held value as it would replace a
    row (`replaces`): an older one, or a faster one of the same time, leaves the value. Unchanged values write
    nothing."""
    held = volume_values(path)
    values = dict(held)
    for name, row in measured.items():
        if not replaces(row, held.get(name)):
            continue
        if within(row):
            values.pop(name, None)
        else:
            values[name] = row._replace(ignored_until="")
    if values != held:
        put(path.with_name(VOLUME_VALUES), text_of(sorted(values.values(), key=order), header=OLDER[1]))


def update(
    path: Path,
    lines: Iterable[str],
    routes: Iterable[str],
    *,
    keep: bool = False,
    volume: bool = False,
    now: datetime | None = None,
) -> tuple[int, int, int, list[str], list[str]]:
    """Merge the measurements of `routes` in the log `lines` (`fed`) into the file at `path` (created when missing) and
    its counts into `COUNTS` beside it; the counts of the rows replaced, the rows added and the `hub.request` lines
    skipped, the measured endpoints that are none of `routes`, and what to say of each of `routes` with a request over
    its maximum. With `keep` the values of production and of the volume scenes stay and are named (`production_kept`, at
    the time `now`), and so do the counts; a missing `PRODUCTION` is an error then, never no value. With `volume` (and
    `keep`) the lines are those of a measuring run of the volume scenes: only production's values stay, and
    `VOLUME_VALUES` takes the measured ones (`store_volume`). Without `volume` the same holds for each endpoint with a
    line of `VOLUME_MARK`, the output of such a run fed again, with or without `keep`."""
    marked: set[str] = set()

    def noted(log: Iterable[str]) -> Iterator[str]:
        for line in log:
            if VOLUME_LINE.search(line) and (row := measurement(line)) is not None:
                marked.add(row.endpoint)
            yield line

    found, counts, skipped = fed(noted(lines), file_rows(path))  # read before the lock: a log may last a day
    wanted = set(routes)
    scenes = set(found) if volume else marked
    measured = {name: row for name, row in found.items() if name in wanted and name in scenes}
    with alone(path):
        held, before = held_in(path), counts_beside(path)
        if keep:
            production = read(path.with_name(PRODUCTION).read_text(encoding="utf-8"))
            # a route measured at volume here is protected by production's value alone, as in the run itself
            volumes = {name: row for name, row in volume_values(path).items() if name not in scenes}
            protected = slower(production, volumes)
            for name in production_kept(held, found, protected, now or datetime.now(UTC)):
                tested = found.pop(name).duration_ms
                where = "production" if protected[name] is production.get(name) else "volume"
                print(f"{where} value kept: {name}: {held[name].duration_ms} ms, test VM {tested} ms")
        else:
            logs = {name: count for name, count in counts.items() if name in wanted and count.requests > 1}
        rows = merged(held, {name: row for name, row in found.items() if name in wanted})
        if not keep:
            store_counts(path, before, without_singles(counted(before, held, logs, found), rows))
        if measured:
            store_volume(path, measured)
        save(path, rows)
    added = sum(1 for row in rows if row.endpoint not in held)
    replaced = sum(1 for row in rows if row.endpoint in held and row != held[row.endpoint])
    over = []
    for row in rows:
        name = row.endpoint
        if name in found and counts[name].over:
            of = f"{counts[name].over} of {counts[name].requests} requests, the slowest {found[name].duration_ms} ms"
            stays = "" if bare(row) == bare(found[name]) else f"; not entered, its row of {row.duration_ms} ms stays"
            over.append(f"{row.maximum:g} ms: {name}: {of}{stays}")
    return replaced, added, skipped, sorted(found.keys() - wanted), over


def complete(path: Path, routes: Iterable[str]) -> tuple[list[str], list[str]]:
    """Give the file at `path` exactly one row for each of `routes`; the endpoints that got a row without a measurement
    and those whose row went, with their counts. Each of `routes` gets its row in the CSV file itself, where its maximum
    stands, also when only an entry has it so far."""
    wanted = set(routes)
    with alone(path):
        held, counts = held_in(path), counts_beside(path)
        store_counts(path, counts, {name: count for name, count in counts.items() if name in wanted})
        gone = sorted(held.keys() - wanted)
        missing = sorted(wanted - held.keys())
        kept = {name: row for name, row in held.items() if name in wanted}
        save(path, merged(kept, {name: Row(name) for name in missing}))
        base = file_rows(path)
        if fresh := wanted - base.keys():
            store(path, sorted((base | {name: Row(name) for name in fresh}).values(), key=order))
    return missing, gone


def resolve(path: Path, routes: Iterable[str]) -> None:
    """Resolve the conflict markers of a merge in the file at `path` and in `COUNTS` beside it (module docstring)."""
    wanted = set(routes)
    counts = path.with_name(COUNTS)
    with alone(path):
        text = path.read_text(encoding="utf-8")
        rows = resolved(text, wanted)
        if counts.exists():
            ours, _, theirs = (read(side) for side in sides(text))
            mine, _, base = sides(counts.read_text(encoding="utf-8"))
            both = without_singles(counted(read_counts(mine), ours, read_counts(base), theirs), rows)
            put(counts, counts_text(count for name, count in both.items() if name in wanted))
        store(path, rows)


def ignore(path: Path, endpoint: str, until: str, now: datetime | None = None) -> None:
    """Give the row of `endpoint` this `ignored_until`, empty to take it back; ValueError without such a row."""
    with alone(path):
        held = held_in(path)
        if endpoint not in held:
            raise ValueError(f"no row {endpoint}")
        save(path, list((held | {endpoint: held[endpoint]._replace(ignored_until=until)}).values()), now)


def table_text(rows: Mapping[str, Row]) -> str:
    """The text of `TABLE`: the maximum of each endpoint of `rows` that has another one than the default. Measured work
    is no request, so the hub needs none of its maxima."""
    lines = [
        f"        ({method!r}, {route!r}): {row.maximum!r},\n".replace("'", '"')
        for row in sorted(rows.values(), key=order)
        if row.maximum != DEFAULT_MAX_MS
        for method, _, route in [row.endpoint.partition(" ")]
        if method != WORK
    ]
    return (
        '"""The maximum response time in ms of each route that has another one than the default. Generated from\n'
        "`docs/platform/measurements/response-times.csv` by `python3 scripts/response_times.py --table`; never edited"
        ' by hand.\n"""\n\n'
        "from collections.abc import Mapping\nfrom types import MappingProxyType\n\n"
        "MAXIMA: Mapping[tuple[str, str], float] = MappingProxyType(\n    {\n" + "".join(lines) + "    }\n)\n"
        '"""By the method and the route template, as `agent_hub.http.timing` labels a request."""\n'
    )


def store_table(path: Path) -> None:
    """Write `TABLE` of the checkout whose list is the file at `path`; nothing for a file that is no list of one."""
    if path.resolve() == FILE:
        put(ROOT / TABLE, table_text(file_rows(path)))


def limit(path: Path, endpoint: str, ms: str, reason: str) -> None:
    """Give the row of `endpoint` in the file at `path` this maximum; ValueError without such a row, and for a maximum
    that would not pass (`maximum_problem`)."""
    with alone(path):
        rows = file_rows(path)
        if endpoint not in rows:
            raise ValueError(f"no row {endpoint}")
        row = rows[endpoint]._replace(max_ms=ms, max_reason=reason.strip())
        if problem := maximum_problem(row):
            raise ValueError(f"{endpoint}: {MAXIMUM_REASONS[problem][0]}")
        store(path, list((rows | {endpoint: row}).values()))


def give(path: Path, values: Sequence[str]) -> None:
    """Do what `--maximum` says: the endpoint, the ms and the reason, which may be missing up to the default."""
    if len(values) not in (2, 3):
        raise ValueError("--maximum takes the endpoint, the ms and, above the default, the reason")
    name, ms, reason = *values, *[""] * (3 - len(values))
    limit(path, name, ms, reason)
    print(f"{name}: at most {ms} ms")


def as_file(args: argparse.Namespace) -> None:
    """Do what the options about the file as a whole say (module docstring)."""
    if args.judge is not None:
        print("\n".join(judge(args.file, args.judge)))
        return
    with alone(args.file):
        rows = file_rows(args.file) if args.column else held_in(args.file)
        if args.new:
            rows = {name: Row(name) for name in rows} | file_rows(args.file)
        rows = {name: given(row) for name, row in rows.items()}
        if args.fold:
            before = {name: given(row) for name, row in read(args.fold.read_text(encoding="utf-8")).items()}
            rows = file_rows(args.file) | {name: row for name, row in rows.items() if row != before.get(name)}
        listed = sorted(rows.values(), key=order)
        if args.show:
            print(text_of(listed), end="")
        else:
            store(args.file, listed, every=args.column)


def main(argv: Sequence[str] | None = None, stdin: TextIO | None = None, now: datetime | None = None) -> int:
    """Merge the `hub.request` lines of standard input into the response-time file, or do what one of the options says
    (module docstring); 2 for a file of another shape, one that cannot be read or written, or a refused option."""
    parser = argparse.ArgumentParser(description="Merge the hub's request lines into the response-time file.")
    parser.add_argument("--file", type=Path, default=FILE, help="the response-time file (default: %(default)s)")
    parts = parser.add_mutually_exclusive_group()
    parts.add_argument("--routes", action="store_true", help="read no log; give every route of the hub its row")
    parts.add_argument("--ignore", nargs=2, metavar=("ENDPOINT", "TIME"), help="ignore this row until TIME (UTC)")
    parts.add_argument("--unignore", metavar="ENDPOINT", help="count the row of this endpoint again")
    parts.add_argument(
        "--maximum", nargs="+", metavar=("ENDPOINT", "MS"), help="give this endpoint the maximum MS, with its reason"
    )
    parts.add_argument("--table", action="store_true", help=f"write the hub's table of the maxima ({TABLE})")
    parts.add_argument("--judge", nargs="*", metavar="ENDPOINT", help="judge the kept values by the maxima again")
    parts.add_argument("--resolve", action="store_true", help="resolve the conflict markers of a merge in the file")
    parts.add_argument("--keep-production", action="store_true", help="merge lines of a test VM, keep production's")
    parts.add_argument("--column", action="store_true", help="give every row the column ignored_until")
    parts.add_argument("--show", action="store_true", help="print the list with its entries")
    parts.add_argument("--fold", type=Path, metavar="BEFORE", help="write the rows changed since into the file")
    parts.add_argument("--new", action="store_true", help="give the file a row for each one only its entries have")
    args = parser.parse_args(argv)
    try:
        if args.ignore or args.unignore:
            name, until = args.ignore or (args.unignore, "")
            if args.ignore:
                settable(until, now or datetime.now(UTC))
            ignore(args.file, name, until, now)
            print(f"{name}: ignored until {until}" if until else f"{name}: counts again")
            return 0
        if args.maximum:
            give(args.file, args.maximum)
        if args.maximum or args.table:
            store_table(args.file)
        elif whole := args.judge is not None or args.column or args.show or args.fold or args.new:
            as_file(args)
        if args.maximum or args.table or whole:
            return 0
        named = set(endpoints()) | set(work_of(args.file))
        if args.resolve:
            resolve(args.file, named)
            return 0
        if args.routes:
            missing, gone = complete(args.file, named)
            store_table(args.file)
            print(
                f"{args.file}: {len(missing)} rows without a measurement added, {len(gone)} rows removed",
                file=sys.stderr,
            )
            for name in gone:
                print(f"removed, no route of the hub: {name}", file=sys.stderr)
            return 0
        lines = stdin if stdin is not None else sys.stdin
        replaced, added, skipped, foreign, over = update(args.file, lines, named, keep=args.keep_production, now=now)
    except (OSError, ValueError) as error:
        print(f"{args.file}: {error}; nothing was written", file=sys.stderr)
        return 2
    print(f"{args.file}: {replaced} rows replaced, {added} added, {skipped} hub.request lines skipped", file=sys.stderr)
    for name in foreign:
        print(f"left out, no route of the hub: {name}", file=sys.stderr)
    for text in over:
        print(f"over {text}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
