"""The response-time check: was every route of the hub measured within the last 72 hours?

    python3 -I scripts/response_times_check.py [--root <checkout>] [--json <file>]

It reads two things of a checkout and measures nothing: `docs/platform/measurements/response-times.csv` and the routes
of the hub (the route files of the hub call inventory, `scripts/response_times.py`). `--root` names another checkout to
judge than the one this script lies in; its files are read as data and none of its code runs. No workflow requires the
check yet.

It passes only when every route has a row whose measurement has a time that is not in the future and at most
`MAX_AGE_HOURS` old. `0,0` is no measurement and never a fast one. Anything it cannot read does not pass (`REASONS`).
There is no margin: `valid_until` is the time at which the oldest measurement of a passed check gets older than that,
and whoever uses the verdict later compares that time with the clock.

A duration over `BUDGET_MS` (rule E-87) does not decide this check, but every report names each one with its count. A
row without a route decides nothing either and is named as well; `tests/platform/test_response_times.py` refuses it.

Output: the first line is a message of at most 140 characters, for a commit status; then a summary in Markdown. `--json`
writes the verdict for programs, with every route of each reason: those are the measurements that are due. Exit code: 0
passed, 1 not passed, 2 not judged, because the file or the routes cannot be opened or have another form.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import importlib.util
import io
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

SCHEMA = "response-times-check/v1"
MESSAGE = 140
"""The longest description GitHub takes for a commit status."""
MAX_AGE_HOURS = 72
"""How old a measurement may be. The one place of this number for the response times."""
BUDGET_MS = 100.0
"""The bound of every hub call (rule E-87, ADR-1191). It is reported here, not judged."""

MEASURE = 'measure each one alone: `python scripts/measure_response_time.py "<endpoint>"`'
REASONS = {
    "no_row": ("without row", "run `scripts/response_times.py --routes`, then measure the route"),
    "not_measured": ("not measured", MEASURE),
    "too_old": ("too old", MEASURE),
    "future": ("in future", f"the clock of the measuring machine was wrong: {MEASURE}"),
    "unreadable": ("unreadable", "restore the row as `scripts/response_times.py` wrote it"),
}
"""Why a route does not pass, in the order of the message: the words of the message and what to do."""


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package, and `python3 -I` leaves it out of the path)."""
    spec = importlib.util.spec_from_file_location(
        f"response_times_check_{name}", Path(__file__).with_name(f"{name}.py")
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


times = beside("response_times")


class Verdict(NamedTuple):
    now: datetime
    routes: int
    problems: dict[str, list[str]]
    """The routes of each reason of `REASONS` that holds, sorted."""
    oldest: datetime | None
    """The time of the oldest measurement of a route, None when no route has a readable one."""
    over: dict[str, str]
    """The routes whose measurement is over `BUDGET_MS`, with it."""
    others: list[str]
    """The rows without a route."""

    @property
    def passed(self) -> bool:
        return not self.problems

    @property
    def valid_until(self) -> datetime | None:
        """Until when a passed check holds."""
        return self.oldest + timedelta(hours=MAX_AGE_HOURS) if self.passed and self.oldest else None


def rows_of(text: str) -> dict[str, Any]:
    """The rows of the file by endpoint, None for a row that has another form or stands twice; ValueError when the
    header is another one or a line is empty."""
    reader = csv.reader(io.StringIO(text), strict=True)
    if tuple(next(reader, ())) != times.HEADER:
        raise ValueError(f"the header of the response-time file is not {','.join(times.HEADER)}")
    rows: dict[str, Any] = {}
    for number, fields in enumerate(reader, start=2):
        if not fields:
            raise ValueError(f"line {number} of the response-time file is empty")
        rows[fields[0]] = None if fields[0] in rows else times.row_of(fields)
    return rows


def reason_of(row: Any, now: datetime) -> str | None:
    """Why the row of a route does not pass, None when it does."""
    if row is None:
        return "unreadable"
    if row.measured_at is None:
        return "not_measured"
    if row.measured_at > now:
        return "future"
    return "too_old" if now - row.measured_at > timedelta(hours=MAX_AGE_HOURS) else None


def judge(rows: Mapping[str, Any], routes: Iterable[str], now: datetime) -> Verdict:
    """The verdict over the rows of the file, at the time `now`."""
    problems: dict[str, list[str]] = {reason: [] for reason in REASONS}
    measured: list[datetime] = []
    over: dict[str, str] = {}
    wanted = sorted(set(routes), key=lambda name: name.partition(" ")[::-1])
    for name in wanted:
        reason = reason_of(rows[name], now) if name in rows else "no_row"
        if reason:
            problems[reason].append(name)
        row = rows.get(name)
        if row is not None and row.measured_at is not None:
            measured.append(row.measured_at)
            if float(row.duration_ms) > BUDGET_MS:
                over[name] = row.duration_ms
    return Verdict(
        now=now,
        routes=len(wanted),
        problems={reason: names for reason, names in problems.items() if names},
        oldest=min(measured, default=None),
        over=over,
        others=sorted(rows.keys() - set(wanted)),
    )


def message(verdict: Verdict) -> str:
    """The verdict in one line of at most `MESSAGE` characters: the counts, the oldest measurement, until when a passed
    check holds and how many measurements are over the bound."""
    over = f"{len(verdict.over)} over {BUDGET_MS:.0f} ms"
    oldest = f"oldest {verdict.oldest:%Y-%m-%dT%H:%MZ}" if verdict.oldest else "no measurement"
    if verdict.valid_until:
        text = f"All {verdict.routes} routes measured within {MAX_AGE_HOURS} h; {oldest}"
        return f"{text}, valid until {verdict.valid_until:%Y-%m-%dT%H:%MZ}; {over}"
    counts = ", ".join(f"{len(names)} {REASONS[reason][0]}" for reason, names in verdict.problems.items())
    return f"Response times: {counts}; {oldest}; {over}"[:MESSAGE]


def summary(verdict: Verdict) -> str:
    """The verdict for a person, in Markdown: what is wrong, every route it concerns, and what to do."""
    lines = [
        f"# Response-time check: {'passed' if verdict.passed else 'not passed'}",
        "",
        f"Judged at {times.written(verdict.now)}: each of the {verdict.routes} routes of the hub needs a measurement "
        f"that is at most {MAX_AGE_HOURS} hours old.",
    ]
    if verdict.oldest:
        lines.append(f"The oldest measurement is of {times.written(verdict.oldest)}.")
    if verdict.valid_until:
        lines.append(f"The verdict is valid until {times.written(verdict.valid_until)}.")
    for reason, names in verdict.problems.items():
        words, remedy = REASONS[reason]
        lines += ["", f"## {len(names)} {words}", "", f"What to do: {remedy}.", ""]
        lines += [f"- `{name}`" for name in names]
    lines += ["", f"## {len(verdict.over)} over {BUDGET_MS:.0f} ms", "", "They do not decide this check.", ""]
    lines += [f"- `{name}`: {ms} ms" for name, ms in verdict.over.items()]
    if verdict.others:
        lines += ["", f"## {len(verdict.others)} rows without a route", "", "They do not decide this check.", ""]
        lines += [f"- `{name}`" for name in verdict.others]
    return "\n".join(lines).rstrip("\n") + "\n"


def document(verdict: Verdict) -> dict[str, Any]:
    """The verdict for a program."""
    return {
        "schema": SCHEMA,
        "verdict": "passed" if verdict.passed else "failed",
        "message": message(verdict),
        "now": times.written(verdict.now),
        "max_age_hours": MAX_AGE_HOURS,
        "routes": verdict.routes,
        "oldest": times.written(verdict.oldest) if verdict.oldest else None,
        "valid_until": times.written(verdict.valid_until) if verdict.valid_until else None,
        "reasons": verdict.problems,
        "over_budget": verdict.over,
        "rows_without_route": verdict.others,
    }


def write(path: Path, data: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Check that every route was measured within {MAX_AGE_HOURS} hours.")
    parser.add_argument("--root", type=Path, default=times.ROOT, help="the checkout to judge (default: %(default)s)")
    parser.add_argument("--json", type=Path, help="write the verdict for programs to this file")
    args = parser.parse_args(argv)
    try:
        text = (args.root / times.FILE.relative_to(times.ROOT)).read_text(encoding="utf-8")
        verdict = judge(rows_of(text), times.endpoints(args.root), now or datetime.now(UTC))
        if args.json:
            write(args.json, document(verdict))
    except (OSError, ValueError, csv.Error) as error:
        line = f"Not judged: {error}".replace("\n", " ")[:MESSAGE]
        print(line)
        if args.json:
            with contextlib.suppress(OSError):  # the file that cannot be written may be this one
                write(args.json, {"schema": SCHEMA, "verdict": "error", "message": line, "valid_until": None})
        return 2
    print(message(verdict), summary(verdict), sep="\n\n", end="")
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    sys.exit(main())
