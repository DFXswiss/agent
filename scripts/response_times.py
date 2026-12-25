"""Merge the hub's request lines into the response-time file: the newest measurement of every endpoint.

`docs/platform/measurements/response-times.csv` holds one row per endpoint of the hub, with the duration of its newest
measurement in ms and the time of that measurement (columns `endpoint,duration_ms,measured_at`, rows sorted by path,
then method, and one blank line between two rows, so git merges changes of two neighbouring rows without a conflict; a
file without these lines is read as well and stays without them). An endpoint that was never measured has the row
`<endpoint>,0,0`: `0` in both columns says that there is no measurement, never that the endpoint took 0 ms. The hub
writes one line `hub.request` per request (`agent_hub.http.timing`):

    hub.request method=GET route=/v1/tasks/{task} kind=plain status=200 ms=12.3 budget=ok statements=2 db_ms=1.0

The line itself names no time, so the time of a measurement is the timestamp in front of it, as the container log
writes it with `docker logs --timestamps` (`2026-12-24T08:58:05.531234567Z INFO:     hub.request ...`); an offset
other than `Z` is turned into UTC. The person or session that operates the hub feeds the lines after each release:

    docker logs --timestamps <hub container> 2>&1 | python3 scripts/response_times.py

Every `hub.request` line counts, never only the slow ones. An endpoint (`<method> <route>`) whose newest line is newer
than its row gets that line's duration and time; an endpoint without a newer line keeps its row; a measured route the
file does not hold yet is added. What is no route of the hub, such as `(unmatched)` for the requests no route serves,
gets no row and is named on standard error. A line never replaces a newer or equally old row, so feeding the same log
twice, or an older one, changes nothing. Only a row whose time lies in the future (the clock of a machine was wrong)
gives way to any line whose time does not. Lines that are no `hub.request` line are ignored; a `hub.request` line
without a timestamp in front or with a field that does not parse is skipped and counted on standard error. Standard
library only.

    python3 scripts/response_times.py --routes

reads no log. It gives every route of the hub exactly one row: a route the file does not hold yet gets `0,0`, and a row
of no route goes, named on standard error. The routes are those of the hub call inventory
(`docs/platform/hub-call-inventory/routes/`). A pull request that adds or removes a route runs it; the light test
`tests/platform/test_response_times.py` fails while a route has no row or a row has no route.
`scripts/response_times_check.py` judges the values.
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
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import NamedTuple, TextIO

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "docs" / "platform" / "measurements" / "response-times.csv"
"""The response-time file of the repository."""
ROUTES = Path("docs", "platform", "hub-call-inventory", "routes")
"""The route files of the hub call inventory, below the root of a checkout: one per route and method of the hub."""
NEVER = "0"
"""Both values of an endpoint that was never measured; the hub writes a measured duration with a decimal (`0.0`)."""
HEADER = ("endpoint", "duration_ms", "measured_at")
"""Its columns, exactly these three."""
LINE = re.compile(
    r"^(?P<at>\S+)\s.*?\bhub\.request\s+method=(?P<method>\S+)\s+route=(?P<route>\S+)\s.*?\bms=(?P<ms>\S+)"
)
"""A timestamped `hub.request` line: its timestamp, method, route and duration in ms."""
REQUEST = re.compile(r"\bhub\.request\s")
"""Any `hub.request` line, also one that `LINE` does not take (it is counted as skipped)."""
FRACTION = re.compile(r"\.(\d+)")
"""The fraction of a second of a timestamp, which `datetime` takes with at most six digits."""


class Row(NamedTuple):
    """One row: the endpoint, the duration of its newest measurement in ms as written and the time of that measurement
    (UTC); an endpoint that was never measured has the duration `NEVER` and no time."""

    endpoint: str
    duration_ms: str = NEVER
    measured_at: datetime | None = None


def newer(row: Row, held: Row | None) -> bool:
    """Whether the measurement `row` replaces the row `held`: only when it is newer, nothing was measured yet, or the
    time of `held` alone lies in the future, which no measurement has."""
    if held is None or held.measured_at is None:
        return True
    if row.measured_at is None:
        return False
    return row.measured_at > held.measured_at or row.measured_at <= datetime.now(UTC) < held.measured_at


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
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None:
        return {}
    if tuple(header) != HEADER:
        raise ValueError(f"the header is {','.join(header)!r}, not {','.join(HEADER)!r}")
    rows: dict[str, Row] = {}
    for number, fields in enumerate(reader, start=2):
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
    if len(fields) != len(HEADER):
        return None
    endpoint, ms, at = fields
    if NEVER in (ms, at):
        return Row(endpoint) if ms == at else None
    moment = timestamp(at)
    return None if moment is None or duration(ms) is None else Row(endpoint, ms, moment)


def merged(held: Mapping[str, Row], found: Mapping[str, Row]) -> list[Row]:
    """The rows of the file after the newer measurements of `found`, sorted by path, then method."""
    rows = dict(held)
    for endpoint, row in found.items():
        if newer(row, rows.get(endpoint)):
            rows[endpoint] = row
    return sorted(rows.values(), key=order)


def order(row: Row) -> tuple[str, str]:
    """The order of the file: the path (the route), then the method."""
    method, _, path = row.endpoint.partition(" ")
    return path, method


def apart(text: str) -> bool:
    """Whether the file has a blank line between its rows. One of fewer than two rows does not show it and gets them."""
    return "\n\n" in text or len(text.splitlines()) < 3


def text_of(rows: Sequence[Row], blank: bool = True) -> str:
    """The file's text of `rows`, with a blank line between two of them unless `blank` is false."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    for number, row in enumerate(rows):
        if number and blank:
            out.write("\n")
        writer.writerow((row.endpoint, row.duration_ms, written(row.measured_at) if row.measured_at else NEVER))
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


def store(path: Path, rows: Sequence[Row]) -> None:
    """Write the file at `path` (created when missing) in one replace, in the form it has (`apart`)."""
    blank = not path.exists() or apart(path.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix=".response-times-", dir=path.parent) as directory:
        temporary = Path(directory, path.name)
        temporary.write_text(text_of(rows, blank), encoding="utf-8")
        os.replace(temporary, path)


def update(path: Path, lines: Iterable[str], routes: Iterable[str]) -> tuple[int, int, int, list[str]]:
    """Merge the measurements of `routes` in `lines` into the file at `path` (created when missing) and write it in one
    replace; the counts of the rows replaced, the rows added and the `hub.request` lines skipped, and the measured
    endpoints that are none of `routes`."""
    found, skipped = newest(lines)
    wanted = set(routes)
    with alone(path):
        held = held_in(path)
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


def main(argv: Sequence[str] | None = None, stdin: TextIO | None = None) -> int:
    """Merge the `hub.request` lines of standard input into the response-time file, or give every route its row
    (`--routes`); 2 for a file of another shape or one that cannot be read or written."""
    parser = argparse.ArgumentParser(description="Merge the hub's request lines into the response-time file.")
    parser.add_argument("--file", type=Path, default=FILE, help="the response-time file (default: %(default)s)")
    parser.add_argument("--routes", action="store_true", help="read no log; give every route of the hub its row")
    args = parser.parse_args(argv)
    try:
        if args.routes:
            missing, gone = complete(args.file, endpoints())
            print(
                f"{args.file}: {len(missing)} rows without a measurement added, {len(gone)} rows removed",
                file=sys.stderr,
            )
            for name in gone:
                print(f"removed, no route of the hub: {name}", file=sys.stderr)
            return 0
        replaced, added, skipped, foreign = update(args.file, stdin if stdin is not None else sys.stdin, endpoints())
    except (OSError, ValueError) as error:
        print(f"{args.file}: {error}; nothing was written", file=sys.stderr)
        return 2
    print(f"{args.file}: {replaced} rows replaced, {added} added, {skipped} hub.request lines skipped", file=sys.stderr)
    for name in foreign:
        print(f"left out, no route of the hub: {name}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
