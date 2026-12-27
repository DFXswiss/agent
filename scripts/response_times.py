"""Merge the hub's request lines into the response-time file: the newest measurement of every endpoint.

`docs/platform/measurements/response-times.csv` holds one row per endpoint of the hub, with the duration of its newest
measurement in ms, the time of that measurement and until when the row is ignored (columns
`endpoint,duration_ms,measured_at,ignored_until`, rows sorted by path, then method, and one blank line between two
rows, so git merges changes of two neighbouring rows without a conflict; a file without these lines is read as well and
stays without them, and a row without the last column is read as one that is not ignored). An endpoint that was never
measured has the row
`<endpoint>,0,0,`: `0` in both columns says that there is no measurement, never that the endpoint took 0 ms. The hub
writes one line `hub.request` per request (`agent_hub.http.timing`):

    hub.request method=GET route=/v1/tasks/{task} kind=plain status=200 ms=12.3 budget=ok statements=2 db_ms=1.0

The line itself names no time, so the time of a measurement is the timestamp in front of it, as the container log
writes it with `docker logs --timestamps` (`2026-12-24T08:58:05.531234567Z INFO:     hub.request ...`); an offset
other than `Z` is turned into UTC. The person or session that operates the hub feeds the lines after each release:

    docker logs --timestamps <hub container> 2>&1 | python3 scripts/response_times.py

Every `hub.request` line counts, never only the slow ones. An endpoint (`<method> <route>`) whose newest line is newer
than its row gets that line's duration and time; an endpoint without a newer line keeps its row; a measured route the
file does not hold yet is added. What is no route of the hub, such as `(unmatched)` for the requests no route serves,
gets no row and is named on standard error. A line never replaces a newer or equally old row (a row with a time in the
future, from a wrong clock, counts as older), so feeding the same log twice, or an older one, changes nothing. Lines
that are no `hub.request` line are ignored; a `hub.request` line without a timestamp in front or with a field that
does not parse is skipped and counted on standard error. Standard library only.

    python3 scripts/response_times.py --routes

reads no log. It gives every route of the hub exactly one row: a route the file does not hold yet gets `0,0`, and a row
of no route goes, named on standard error. The routes are those of the hub call inventory
(`docs/platform/hub-call-inventory/routes/`). A pull request that adds or removes a route runs it; the light test
`tests/platform/test_response_times.py` fails while a route has no row or a row has no route.
`scripts/response_times_check.py` judges the values.

    python3 scripts/response_times.py --ignore "<endpoint>" 2027-01-10T00:00:00Z
    python3 scripts/response_times.py --unignore "<endpoint>"

set and take back `ignored_until`. Until that time the row holds nothing back, whatever it says; it lies at most
`IGNORE_DAYS` days ahead at every moment a check reads it (`ignored`). When it may be used says
`images/harness/RULES.md`, "What a pull request tests and measures". A measurement of at most `BOUND_MS` that is entered
takes the time back by itself, a slower one leaves it. Nothing here changes a duration or its time.

A file whose header has no `ignored_until` yet keeps that form: only a row that is ignored gets the column, so a change
of one row changes no other line. `--column` gives the header and every row the column.

    python3 scripts/response_times.py --keep-production

merges lines of a test VM for endpoints no change touches, as the measuring run of develop does (ADR-2852). A test's
database is smaller than production's, so a value of a test VM says nothing against a slow one of production:
`production-values.csv` beside the file holds the values over `BOUND_MS` measured in production, and a row of one of
them stays as it is, also its `ignored_until`, unless the test VM was slower than production. The row stays kept after
such a slower value too, until a value within the bound is entered without this option. Standard output names each kept
row with both values.

    python3 scripts/response_times.py --resolve

resolves the conflict markers a merge left in the file: each endpoint gets its newer measurement of the two sides, and
`ignored_until` as `kept_until` says.
`scripts/last_test_results.py` uses the functions about `ignored_until` and the markers for the list of the test runs.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import importlib.util
import io
import math
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, TextIO

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "docs" / "platform" / "measurements" / "response-times.csv"
"""The response-time file of the repository."""
PRODUCTION = "production-values.csv"
"""The file beside it with production's values over the bound, in the same form without the last column."""
ROUTES = Path("docs", "platform", "hub-call-inventory", "routes")
"""The route files of the hub call inventory, below the root of a checkout: one per route and method of the hub."""
NEVER = "0"
"""Both values of an endpoint that was never measured; the hub writes a measured duration with a decimal (`0.0`)."""
HEADER = ("endpoint", "duration_ms", "measured_at", "ignored_until")
"""Its columns; a file or a row from before the last one is read as well."""
BOUND_MS = 100.0
"""The bound of every hub call (rule E-87, ADR-1191)."""
IGNORE_DAYS = 30
"""How far ahead an `ignored_until` of one of the two lists may lie. The one place of this number."""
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
REQUEST = re.compile(r"\bhub\.request\s")
"""Any `hub.request` line, also one that `LINE` does not take (it is counted as skipped)."""
FRACTION = re.compile(r"\.(\d+)")
"""The fraction of a second of a timestamp, which `datetime` takes with at most six digits."""


class Row(NamedTuple):
    """One row: the endpoint, the duration of its newest measurement in ms as written, the time of that measurement
    (UTC) and its `ignored_until` as written; an endpoint that was never measured has the duration `NEVER` and no
    time."""

    endpoint: str
    duration_ms: str = NEVER
    measured_at: datetime | None = None
    ignored_until: str = ""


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


def bare(row: Any) -> Any:
    """A row of either list without its `ignored_until`, to compare the runs or measurements alone."""
    return row._replace(ignored_until="")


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


def newer(row: Row, held: Row | None) -> bool:
    """Whether the measurement `row` replaces the row `held`: only when it is newer, or nothing was measured yet. A time
    in the future comes from a wrong clock, so it counts as older than every other time."""
    if held is None or held.measured_at is None:
        return True
    if row.measured_at is None:
        return False
    now = datetime.now(UTC)
    return (row.measured_at <= now, row.measured_at) > (held.measured_at <= now, held.measured_at)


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
    """The measurement of a timestamped `hub.request` line, else None."""
    found = LINE.match(line)
    if found is None:
        return None
    moment, ms = timestamp(found.group("at")), duration(found.group("ms"))
    if moment is None or ms is None:
        return None
    # `NEVER` is no duration in the file, so a whole `0` gets the decimal the hub writes
    return Row(f"{found.group('method')} {found.group('route')}", "0.0" if ms == NEVER else ms, moment)


def newest(lines: Iterable[str]) -> tuple[dict[str, Row], int]:
    """The newest measurement of every endpoint in `lines` and the count of `hub.request` lines that were skipped. Of
    two measurements of the same time the first one stays."""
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


def read(text: str) -> dict[str, Row]:
    """The rows of the file's text, by endpoint, with or without blank lines between them; ValueError for a file of
    another shape."""
    try:
        lines = list(csv.reader(io.StringIO(text)))
    except csv.Error as error:  # no ValueError by itself, for example a field over the reader's limit
        raise ValueError(f"no readable CSV: {error}") from error
    if not lines:
        return {}
    header = lines[0]
    if tuple(header) not in (HEADER, HEADER[:-1]):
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
    if len(fields) not in (len(HEADER), len(HEADER) - 1):
        return None
    endpoint, ms, at, until = *fields, *[""] * (len(HEADER) - len(fields))
    if NEVER in (ms, at):
        return Row(endpoint, ignored_until=until) if ms == at else None
    moment = timestamp(at)
    return None if moment is None or duration(ms) is None else Row(endpoint, ms, moment, until)


def merged(held: Mapping[str, Row], found: Mapping[str, Row]) -> list[Row]:
    """The rows of the file after the newer measurements of `found`, sorted by path, then method. One within the bound
    takes the `ignored_until` of its row back, a slower one keeps it."""
    rows = dict(held)
    for endpoint, row in found.items():
        before = rows.get(endpoint)
        if newer(row, before):
            until = "" if before is None or within(row) else before.ignored_until
            rows[endpoint] = row._replace(ignored_until=until)
    return sorted(rows.values(), key=order)


def production_kept(held: Mapping[str, Row], found: Mapping[str, Row], production: Mapping[str, Row]) -> list[str]:
    """The endpoints of `found` whose row holds a value of production over the bound that a test VM cannot replace: the
    row is still that value, or a slower one of a test VM that is ignored since, and the new one is no slower than
    production was."""
    kept = []
    for endpoint in sorted(found.keys() & held.keys() & production.keys()):
        row, real = held[endpoint], production[endpoint]
        slow = row.measured_at is not None and not within(row)
        same = row.measured_at == real.measured_at or bool(row.ignored_until)
        if slow and same and float(found[endpoint].duration_ms) <= float(real.duration_ms):
            kept.append(endpoint)
    return kept


def within(row: Row) -> bool:
    """Whether the row holds a measurement within the bound."""
    return row.measured_at is not None and float(row.duration_ms) <= BOUND_MS


def resolved(text: str, routes: Iterable[str]) -> list[Row]:
    """The rows of a file with the conflict markers of a merge, one for each of `routes`: the newer measurement of the
    two sides (module docstring)."""
    mine, old, base = (read(side) for side in sides(text))
    rows = []
    for name in routes:
        ours, theirs = mine.get(name), base.get(name)
        if ours is None or theirs is None:
            rows.append(ours or theirs or Row(name))
            continue
        won = ours if newer(ours, theirs) else theirs
        until = kept_until(ours, old.get(name, Row(name)), theirs, won, within(won))
        rows.append(won._replace(ignored_until=until))
    return sorted(rows, key=order)


def order(row: Row) -> tuple[str, str]:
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


def text_of(rows: Sequence[Row], blank: bool = True, every: bool = True) -> str:
    """The file's text of `rows`, with a blank line between two of them unless `blank` is false, and with the last
    column in the header and in every row unless `every` is false: then only in a row that is ignored."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER if every else HEADER[:-1])
    for number, row in enumerate(rows):
        if number and blank:
            out.write("\n")
        at = written(row.measured_at) if row.measured_at else NEVER
        writer.writerow(line_of((row.endpoint, row.duration_ms, at, row.ignored_until), every))
    return out.getvalue()


def held_in(path: Path) -> dict[str, Row]:
    """The rows of the file at `path`, none when it is missing."""
    return read(path.read_text(encoding="utf-8")) if path.exists() else {}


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


def store(path: Path, rows: Sequence[Row], every: bool = False) -> None:
    """Write the file at `path` (created when missing) in one replace, in the form it has (`apart`, `full`); with
    `every` each row gets the last column."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    with scratch(".response-times-", path.parent) as directory:
        temporary = Path(directory, path.name)
        temporary.write_text(text_of(rows, apart(text), every or full(text)), encoding="utf-8")
        os.replace(temporary, path)


def update(
    path: Path, lines: Iterable[str], routes: Iterable[str], *, keep: bool = False
) -> tuple[int, int, int, list[str]]:
    """Merge the measurements of `routes` in `lines` into the file at `path` (created when missing) and write it in one
    replace; the counts of the rows replaced, the rows added and the `hub.request` lines skipped, and the measured
    endpoints that are none of `routes`. With `keep` the values of production stay and are named (`production_kept`);
    a missing `PRODUCTION` is an error then, never no value."""
    found, skipped = newest(lines)
    wanted = set(routes)
    with alone(path):
        held = held_in(path)
        if keep:
            production = read(path.with_name(PRODUCTION).read_text(encoding="utf-8"))
            for name in production_kept(held, found, production):
                tested = found.pop(name).duration_ms
                print(f"production value kept: {name}: {held[name].duration_ms} ms, test VM {tested} ms")
        rows = merged(held, {name: row for name, row in found.items() if name in wanted})
        store(path, rows)
    added = sum(1 for row in rows if row.endpoint not in held)
    replaced = sum(1 for row in rows if row.endpoint in held and row != held[row.endpoint])
    return replaced, added, skipped, sorted(found.keys() - wanted)


def complete(path: Path, routes: Iterable[str]) -> tuple[list[str], list[str]]:
    """Give the file at `path` exactly one row for each of `routes`; the endpoints that got a row without a measurement
    and those whose row went."""
    wanted = set(routes)
    with alone(path):
        held = held_in(path)
        gone = sorted(held.keys() - wanted)
        missing = sorted(wanted - held.keys())
        kept = {name: row for name, row in held.items() if name in wanted}
        store(path, merged(kept, {name: Row(name) for name in missing}))
    return missing, gone


def ignore(path: Path, endpoint: str, until: str) -> None:
    """Give the row of `endpoint` this `ignored_until`, empty to take it back; ValueError without such a row."""
    with alone(path):
        held = held_in(path)
        if endpoint not in held:
            raise ValueError(f"no row {endpoint}")
        store(path, list((held | {endpoint: held[endpoint]._replace(ignored_until=until)}).values()))


def main(argv: Sequence[str] | None = None, stdin: TextIO | None = None, now: datetime | None = None) -> int:
    """Merge the `hub.request` lines of standard input into the response-time file, or do what one of the options says
    (module docstring); 2 for a file of another shape, one that cannot be read or written, or a refused option."""
    parser = argparse.ArgumentParser(description="Merge the hub's request lines into the response-time file.")
    parser.add_argument("--file", type=Path, default=FILE, help="the response-time file (default: %(default)s)")
    parts = parser.add_mutually_exclusive_group()
    parts.add_argument("--routes", action="store_true", help="read no log; give every route of the hub its row")
    parts.add_argument("--ignore", nargs=2, metavar=("ENDPOINT", "TIME"), help="ignore this row until TIME (UTC)")
    parts.add_argument("--unignore", metavar="ENDPOINT", help="count the row of this endpoint again")
    parts.add_argument("--resolve", action="store_true", help="resolve the conflict markers of a merge in the file")
    parts.add_argument("--keep-production", action="store_true", help="merge lines of a test VM, keep production's")
    parts.add_argument("--column", action="store_true", help="give every row the column ignored_until")
    args = parser.parse_args(argv)
    try:
        if args.ignore or args.unignore:
            name, until = args.ignore or (args.unignore, "")
            if args.ignore:
                settable(until, now or datetime.now(UTC))
            ignore(args.file, name, until)
            print(f"{name}: ignored until {until}" if until else f"{name}: counts again")
            return 0
        if args.column:
            with alone(args.file):
                store(args.file, list(held_in(args.file).values()), every=True)
            return 0
        if args.resolve:
            with alone(args.file):
                store(args.file, resolved(args.file.read_text(encoding="utf-8"), endpoints()))
            return 0
        if args.routes:
            missing, gone = complete(args.file, endpoints())
            print(
                f"{args.file}: {len(missing)} rows without a measurement added, {len(gone)} rows removed",
                file=sys.stderr,
            )
            for name in gone:
                print(f"removed, no route of the hub: {name}", file=sys.stderr)
            return 0
        lines = stdin if stdin is not None else sys.stdin
        replaced, added, skipped, foreign = update(args.file, lines, endpoints(), keep=args.keep_production)
    except (OSError, ValueError) as error:
        print(f"{args.file}: {error}; nothing was written", file=sys.stderr)
        return 2
    print(f"{args.file}: {replaced} rows replaced, {added} added, {skipped} hub.request lines skipped", file=sys.stderr)
    for name in foreign:
        print(f"left out, no route of the hub: {name}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
