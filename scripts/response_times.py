"""Merge the hub's request lines into the response-time file: the newest measurement of every endpoint.

`docs/platform/measurements/response-times.csv` holds one row per endpoint the production hub measured, with the
duration of its newest measurement in ms and the time of that measurement (columns `endpoint,duration_ms,measured_at`,
rows sorted by path, then method). The hub writes one line `hub.request` per request (`agent_hub.http.timing`):

    hub.request method=GET route=/v1/tasks/{task} kind=plain status=200 ms=12.3 budget=ok statements=2 db_ms=1.0

The line itself names no time, so the time of a measurement is the timestamp in front of it, as the container log
writes it with `docker logs --timestamps` (`2026-12-24T08:58:05.531234567Z INFO:     hub.request ...`); an offset
other than `Z` is turned into UTC. The person or session that operates the hub feeds the lines after each release:

    docker logs --timestamps <hub container> 2>&1 | python3 scripts/response_times.py

Every `hub.request` line counts, never only the slow ones. An endpoint (`<method> <route>`) whose newest line is newer
than its row gets that line's duration and time; an endpoint without a newer line keeps its row; an endpoint the file
does not hold yet is added. A line never replaces a newer or equally old row, so feeding the same log twice, or an
older one, changes nothing. Lines that are no `hub.request` line are ignored; a `hub.request` line without a timestamp
in front or with a field that does not parse is skipped and counted on standard error. Standard library only.
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple, TextIO

FILE = Path(__file__).resolve().parents[1] / "docs" / "platform" / "measurements" / "response-times.csv"
"""The response-time file of the repository."""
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
    """One measurement: the endpoint, its duration in ms as written and the time of the measurement (UTC)."""

    endpoint: str
    duration_ms: str
    measured_at: datetime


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
    # the file keeps milliseconds, so times compare at milliseconds: an older line of the same millisecond never wins
    return moment.astimezone(UTC).replace(microsecond=moment.microsecond // 1000 * 1000)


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
    return Row(f"{found.group('method')} {found.group('route')}", ms, moment)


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
        held = found.get(row.endpoint)
        if held is None or row.measured_at > held.measured_at:
            found[row.endpoint] = row
    return found, skipped


def read(text: str) -> dict[str, Row]:
    """The rows of the file's text, by endpoint; ValueError for a file of another shape."""
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None:
        return {}
    if tuple(header) != HEADER:
        raise ValueError(f"the header is {','.join(header)!r}, not {','.join(HEADER)!r}")
    rows: dict[str, Row] = {}
    for number, fields in enumerate(reader, start=2):
        moment = timestamp(fields[2]) if len(fields) == len(HEADER) else None
        if moment is None or duration(fields[1]) is None or fields[0] in rows:
            raise ValueError(f"line {number} is no row of its own of {','.join(HEADER)}")
        rows[fields[0]] = Row(fields[0], fields[1], moment)
    return rows


def merged(held: Mapping[str, Row], found: Mapping[str, Row]) -> list[Row]:
    """The rows of the file after the newer measurements of `found`, sorted by path, then method."""
    rows = dict(held)
    for endpoint, row in found.items():
        before = rows.get(endpoint)
        if before is None or row.measured_at > before.measured_at:
            rows[endpoint] = row
    return sorted(rows.values(), key=order)


def order(row: Row) -> tuple[str, str]:
    """The order of the file: the path (the route), then the method."""
    method, _, path = row.endpoint.partition(" ")
    return path, method


def text_of(rows: Sequence[Row]) -> str:
    """The file's text of `rows`."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows((row.endpoint, row.duration_ms, written(row.measured_at)) for row in rows)
    return out.getvalue()


def update(path: Path, lines: Iterable[str]) -> tuple[int, int, int]:
    """Merge `lines` into the file at `path` (created when missing) and write it in one replace; the counts of the
    rows replaced, the rows added and the `hub.request` lines skipped."""
    held = read(path.read_text(encoding="utf-8")) if path.exists() else {}
    found, skipped = newest(lines)
    rows = merged(held, found)
    added = sum(1 for row in rows if row.endpoint not in held)
    replaced = sum(1 for row in rows if row.endpoint in held and row != held[row.endpoint])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text_of(rows), encoding="utf-8")
    os.replace(temporary, path)
    return replaced, added, skipped


def main(argv: Sequence[str] | None = None, stdin: TextIO | None = None) -> int:
    """Merge the `hub.request` lines of standard input into the response-time file; 2 for a file of another shape."""
    parser = argparse.ArgumentParser(description="Merge the hub's request lines into the response-time file.")
    parser.add_argument("--file", type=Path, default=FILE, help="the response-time file (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        replaced, added, skipped = update(args.file, stdin if stdin is not None else sys.stdin)
    except ValueError as error:
        print(f"{args.file}: {error}; nothing was written", file=sys.stderr)
        return 2
    print(f"{args.file}: {replaced} rows replaced, {added} added, {skipped} hub.request lines skipped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
