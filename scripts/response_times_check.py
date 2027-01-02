"""The response-time check: was every route of the hub measured within the last 72 hours?

    python3 -I scripts/response_times_check.py [--root <checkout> | --commit <sha>] [--json <file>]

It reads a checkout and measures nothing: `docs/platform/measurements/response-times.csv` with its entries
(`scripts/list_entries.py`) and the counts beside it, and the routes of the hub (the route files of the hub call
inventory, `scripts/response_times.py`). `--root` names another checkout to judge than the one this script lies in,
`--commit` a commit of the repository `--url`, whose files it fetches; the files are read as data and none of their code
runs. The release gate (`platform-release-gate.yml`) runs it on the head of `staging` -> `main`; the light check of a
pull request into `develop` and of `develop` itself judges the same rows earlier (`platform-pr-check`).

A route here is also a piece of measured work that `measured-work.csv` beside the file names (`WORK <name>`,
`scripts/response_times.py`): its row is judged like a route's.

It passes only when every route has a row whose measurement has a time that is not in the future and at most
`MAX_AGE_HOURS` old. `0,0` is no measurement and never a fast one. Anything it cannot read does not pass (`REASONS`).
There is no margin: the verdict holds for the moment of the run and names no time until which it does.

A row whose `ignored_until` lies ahead, by at most 30 days, holds nothing back, whatever its measurement says
(`scripts/response_times.py`, `ignored`). The first line has the count of these rows, and the report names each one with
its result and its end. A time further ahead or one that cannot be read does not pass.

Every row says the maximum of its endpoint (`max_ms`), and one above the default why (`max_reason`): a row without a
maximum, or without the reason it needs, does not pass, ignored or not. That holds for every row of the file, also one
without a route, which no measurement is due for, and for every line that is no row of its own (`Unread`): a line of
another form and each line of an endpoint that stands twice are judged by the fields that say their maximum.

A duration over the maximum of its own row does not decide this check, but every report names each one with its count. A
row holds the slowest request of its last fed log. Every endpoint with a request over its maximum in the last log of
more than one request fed for it (`request-counts.csv` beside the file, when it is there) is named with its counts as
well, also when a later single measurement was within it. So is every endpoint that was over its maximum in production
(`production-values.csv` beside the file) or in the volume scenes (`volume-values.csv`), whatever its row holds: a
faster value of a test VM proves nothing about them, also one that is over the maximum itself. The first line counts
both beside the rows over their maximum. A row without a route decides nothing either, but for its maximum, and is
named as well; `tests/platform/test_response_times.py` refuses it.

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
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, NamedTuple

SCHEMA = "response-times-check/v1"
REPOSITORY = "https://github.com/DFXswiss/agent.git"
COMMIT = re.compile(r"[0-9a-f]{40}")
GIT_SECONDS = 20
"""How long all calls of Git for one commit may take together: the release gate waits for them."""
MESSAGE = 140
"""The longest description GitHub takes for a commit status."""
MAX_AGE_HOURS = 72
"""How old a measurement may be. The one place of this number for the response times."""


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

MEASURE = 'measure each one alone: `python scripts/measure_response_time.py "<endpoint>"`'
REASONS = {
    "no_row": ("without row", "run `scripts/response_times.py --routes`, then measure the route"),
    "not_measured": ("not measured", MEASURE),
    "too_old": ("too old", MEASURE),
    "future": ("in future", f"the clock of the measuring machine was wrong: {MEASURE}"),
    "unreadable": ("unreadable", "restore the row as `scripts/response_times.py` wrote it"),
    **times.IGNORE_REASONS,
    **times.MAXIMUM_REASONS,
}
"""Why a route does not pass, in the order of the message: the words of the message and what to do."""


class Verdict(NamedTuple):
    now: datetime
    routes: int
    problems: dict[str, list[str]]
    """The routes of each reason of `REASONS` that holds, sorted; for a maximum the rows without a route after them."""
    oldest: datetime | None
    """The time of the oldest measurement of a route, None when no route has a readable one."""
    over: dict[str, str]
    """The routes whose measurement is over the maximum of their row, with both."""
    others: list[str]
    """The rows without a route."""
    ignored: dict[str, tuple[str, datetime]]
    """The ignored routes, each with its result and the time it counts again."""
    logs: Mapping[str, Any] = MappingProxyType({})
    """The counts of the routes whose last fed log of more than one request had one over their maximum."""
    production: Mapping[str, Any] = MappingProxyType({})
    """The values of `production-values.csv` of the routes, whatever their own row holds."""
    volume: Mapping[str, Any] = MappingProxyType({})
    """Those of `volume-values.csv`, which the volume scenes measured, in the same way."""

    @property
    def passed(self) -> bool:
        return not self.problems


class Unread(NamedTuple):
    """What the lines of an endpoint still say when they are no row of its own: a line of another form, or one of
    several lines of the same endpoint."""

    unfit: tuple[str, ...]
    """The reasons of `times.MAXIMUM_REASONS` the maximum fields of these lines do not pass for, each once."""


MAXIMUM_FIELDS = tuple(times.HEADER.index(name) for name in ("max_ms", "max_reason"))
"""Where a line of the file says its maximum and the reason of it."""


def unread(lines: Sequence[Sequence[str]]) -> Unread:
    """The lines of one endpoint that are no row of its own, judged by the fields that say their maximum: a line too
    short to have one says none."""
    found: set[str] = set()
    for fields in lines:
        maximum, reason = (fields[place] if place < len(fields) else "" for place in MAXIMUM_FIELDS)
        found.add(times.maximum_problem(times.Row(fields[0], max_ms=maximum, max_reason=reason)))
    return Unread(tuple(reason for reason in times.MAXIMUM_REASONS if reason in found))


def rows_of(text: str) -> dict[str, Any]:
    """The rows of the file by endpoint, `Unread` for a row that has another form or stands twice, which still says how
    its maximum fields are; blank lines between them count as nothing. ValueError when the header is another one."""
    reader = csv.reader(io.StringIO(text), strict=True)
    if tuple(next(reader, ())) not in (times.HEADER, *times.OLDER):
        raise ValueError(f"the header of the response-time file is not {','.join(times.HEADER)}")
    lines: dict[str, list[list[str]]] = {}
    for fields in filter(None, reader):
        lines.setdefault(fields[0], []).append(fields)
    rows: dict[str, Any] = {}
    for name, found in lines.items():
        row = times.row_of(found[0]) if len(found) == 1 else None
        rows[name] = unread(found) if row is None else row
    return rows


def reason_of(row: Any, now: datetime) -> str | None:
    """Why the row of a route does not pass, None when it does."""
    if row is None or isinstance(row, Unread):
        return "unreadable"
    if row.measured_at is None:
        return "not_measured"
    if row.measured_at > now:
        return "future"
    return "too_old" if now - row.measured_at > timedelta(hours=MAX_AGE_HOURS) else None


def judge(
    rows: Mapping[str, Any],
    routes: Iterable[str],
    now: datetime,
    counts: Mapping[str, Any] = MappingProxyType({}),
    *,
    production: Mapping[str, Any] = MappingProxyType({}),
    volume: Mapping[str, Any] = MappingProxyType({}),
) -> Verdict:
    """The verdict over the rows of the file, at the time `now`; the `counts` of the fed logs and the values of
    `production` and of the volume scenes only name. A row that is None or `Unread` is unreadable; only `Unread` says
    how its maximum fields are, so `rows_of` gives no other."""
    unfit = {name: row.unfit for name, row in rows.items() if isinstance(row, Unread)}
    rows = {name: None if name in unfit else row for name, row in rows.items()}
    problems: dict[str, list[str]] = {reason: [] for reason in REASONS}
    measured: list[datetime] = []
    over: dict[str, str] = {}
    ignored: dict[str, tuple[str, datetime]] = {}
    wanted = sorted(set(routes), key=lambda name: name.partition(" ")[::-1])
    for name in wanted:
        reason = reason_of(rows[name], now) if name in rows else "no_row"
        row: Any = rows.get(name)
        until, wrong = times.ignored(row.ignored_until, now) if row is not None else (None, "")
        if wrong:
            problems[wrong].append(name)
        if until:
            ignored[name] = (REASONS[reason][0] if reason else f"{row.duration_ms} ms", until)
        elif reason:
            problems[reason].append(name)
        if row is not None and row.measured_at is not None:
            measured.append(row.measured_at)
            if not times.within(row):
                over[name] = f"{row.duration_ms} ms, maximum {row.maximum:g} ms"
    others = sorted(rows.keys() - set(wanted))
    # the maximum of every row the file holds, whichever of them is due and whatever else is wrong with it: a row
    # without a route is one as well, and so is a line that is no row of its own
    for name in (*wanted, *others):
        held = rows.get(name)
        for fault in unfit.get(name, () if held is None else (times.maximum_problem(held),)):
            if fault:
                problems[fault].append(name)
    return Verdict(
        now=now,
        routes=len(wanted),
        problems={reason: names for reason, names in problems.items() if names},
        oldest=min(measured, default=None),
        over=over,
        others=others,
        ignored=ignored,
        logs={name: counts[name] for name in wanted if name in counts and counts[name].over},
        production={name: production[name] for name in wanted if name in production},
        volume={name: volume[name] for name in wanted if name in volume},
    )


def message(verdict: Verdict) -> str:
    """The verdict in one line of at most `MESSAGE` characters: the counts, how many measurements are over their
    maximum, how many routes have a value over it of production and of the volume scenes, when any has, and, while the
    check does not pass, the oldest measurement. The line is cut at its end, here and behind the words the check of both
    lists puts before it, so while the check does not pass the overruns stand before the reasons."""
    kept = ((verdict.production, "in production"), (verdict.volume, "at volume"))
    named = [f"{len(values)} {where}" for values, where in kept if values]
    over = ", ".join([f"{len(verdict.over)} over maximum", *named])
    oldest = f"oldest {verdict.oldest:%Y-%m-%dT%H:%MZ}" if verdict.oldest else "no measurement"
    ignored = f"{len(verdict.ignored)} ignored"
    if verdict.passed:
        count = f"{verdict.routes - len(verdict.ignored)} of" if verdict.ignored else "All"
        return f"{count} {verdict.routes} routes measured within {MAX_AGE_HOURS} h, {ignored}; {over}"
    counts = ", ".join(f"{len(names)} {REASONS[reason][0]}" for reason, names in verdict.problems.items())
    return f"Response times: {over}; {ignored}, {counts}; {oldest}"[:MESSAGE]


def summary(verdict: Verdict) -> str:
    """The verdict for a person, in Markdown: what is wrong, every route it concerns, and what to do."""
    lines = [
        f"# Response-time check: {'passed' if verdict.passed else 'not passed'}",
        "",
        f"Judged at {times.written(verdict.now)}: each of the {verdict.routes} routes of the hub needs a measurement "
        f"that is at most {MAX_AGE_HOURS} hours old.",
        f"Every row of the list, with or without a route, needs a maximum, and one over {times.DEFAULT_TEXT} ms its "
        "reason.",
    ]
    if verdict.oldest:
        lines.append(f"The oldest measurement is of {times.written(verdict.oldest)}.")
    for reason, names in verdict.problems.items():
        words, remedy = REASONS[reason]
        lines += ["", f"## {len(names)} {words}", "", f"What to do: {remedy}.", ""]
        lines += [f"- `{name}`" for name in names]
    lines += ["", f"## {len(verdict.ignored)} ignored", ""]
    lines += [
        f"- `{name}`: {result}, ignored until {until:{times.UNTIL}}"
        for name, (result, until) in verdict.ignored.items()
    ]
    lines += ["", f"## {len(verdict.over)} over their maximum", "", "They do not decide this check.", ""]
    lines += [f"- `{name}`: {said}" for name, said in verdict.over.items()]
    if verdict.logs:
        words = "with requests over their maximum in their last fed log of more than one request"
        lines += ["", f"## {len(verdict.logs)} {words}", "", "They do not decide this check.", ""]
        lines += [
            f"- `{name}`: {count.over} of {count.requests} requests, the newest of {times.written(count.measured_at)}"
            for name, count in verdict.logs.items()
        ]
    for where, values in (("in production", verdict.production), ("in the volume scenes", verdict.volume)):
        if values:
            words = f"over their maximum {where}, whatever the row holds"
            lines += ["", f"## {len(values)} {words}", "", "They do not decide this check.", ""]
            lines += [
                f"- `{name}`: {row.duration_ms} ms {where}, measured {times.written(row.measured_at)}"
                for name, row in values.items()
            ]
    if verdict.others:
        words = "No measurement is due for them: only their maximum decides this check."
        lines += ["", f"## {len(verdict.others)} rows without a route", "", words, ""]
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
        "reasons": verdict.problems,
        "over_budget": verdict.over,
        "logs_over_budget": {
            name: {"requests": count.requests, "over": count.over, "measured_at": times.written(count.measured_at)}
            for name, count in verdict.logs.items()
        },
        "production_over_budget": {
            name: {"duration_ms": row.duration_ms, "measured_at": times.written(row.measured_at)}
            for name, row in verdict.production.items()
        },
        "volume_over_budget": {
            name: {"duration_ms": row.duration_ms, "measured_at": times.written(row.measured_at)}
            for name, row in verdict.volume.items()
        },
        "rows_without_route": verdict.others,
        "ignored": {
            name: {"result": result, "until": f"{until:{times.UNTIL}}"}
            for name, (result, until) in verdict.ignored.items()
        },
    }


def fetched(commit: str, url: str, into: Path) -> Path:
    """The file, its entries, the counts and the values of production and of the volume scenes beside it and the routes
    of the commit `commit` of the repository `url`, in the empty directory `into`."""
    if not COMMIT.fullmatch(commit):
        raise ValueError("the commit is no full lower-case SHA")

    end = time.monotonic() + GIT_SECONDS

    def git(*args: str) -> None:
        command = ["git", "-C", str(into), *args]
        quiet = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        subprocess.run(command, check=True, capture_output=True, timeout=max(end - time.monotonic(), 0.1), env=quiet)

    file = times.FILE.relative_to(times.ROOT)
    names = (file.name, times.COUNTS, times.WORK_FILE, times.PRODUCTION, times.VOLUME_VALUES)
    files = [f"/{file.with_name(name).as_posix()}" for name in names]
    files.append(f"/{times.entries.folder(file).as_posix()}/")
    try:
        git("init", "--quiet")
        git("config", "core.symlinks", "false")
        git("remote", "add", "origin", url)
        git("fetch", "--quiet", "--depth=1", "--no-tags", "--filter=blob:none", "origin", commit)
        git("sparse-checkout", "set", "--no-cone", f"/{times.ROUTES.as_posix()}/", *files)
        git("checkout", "--quiet", "FETCH_HEAD")
    except subprocess.SubprocessError as error:
        raise ValueError(f"commit {commit[:8]} could not be fetched ({type(error).__name__})") from error
    return into


def write(path: Path, data: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Check that every route was measured within {MAX_AGE_HOURS} hours.")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--root", type=Path, default=times.ROOT, help="the checkout to judge (default: %(default)s)")
    where.add_argument("--commit", help="judge the files of this commit (full SHA) instead of a checkout")
    parser.add_argument("--url", default=REPOSITORY, help="the repository that holds the commit")
    parser.add_argument("--json", type=Path, help="write the verdict for programs to this file")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as empty:
        return run(args, Path(empty), now)


def run(args: argparse.Namespace, empty: Path, now: datetime | None) -> int:
    """The check itself. `empty` takes the files of `--commit`."""
    try:
        root = args.root if args.commit is None else fetched(args.commit, args.url, empty)
        file = root / times.FILE.relative_to(times.ROOT)
        rows, counts = rows_of(times.list_text(file)), times.counts_beside(file)
        production, volume = times.production_values(file), times.volume_values(file)
        moment = now or datetime.now(UTC)
        verdict = judge(rows, times.listed(root), moment, counts, production=production, volume=volume)
        if args.json:
            write(args.json, document(verdict))
    except (OSError, ValueError, csv.Error) as error:
        # the directory of a commit is a random name that says nothing
        line = f"Not judged: {error}".replace(f"{empty}/", "").replace("\n", " ")[:MESSAGE]
        print(line)
        if args.json:
            with contextlib.suppress(OSError):  # the file that cannot be written may be this one
                write(args.json, {"schema": SCHEMA, "verdict": "error", "message": line})
        return 2
    print(message(verdict), summary(verdict), sep="\n\n", end="")
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    sys.exit(main())
