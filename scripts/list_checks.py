"""The two list checks of the release gate, early: on a pull request into develop and on develop itself.

    python3 -I scripts/list_checks.py --hold all|own [--base <commit>] [--json <file>]

The release `staging` -> `main` needs a fresh row of every heavy test run and of every endpoint (ADR-2559). This script
judges the files of its own checkout by the same code (`scripts/heavy_results_check.py`,
`scripts/response_times_check.py`) and says the same message, so a row that would hold the release shows long before it.
It starts no test and measures nothing. The part `platform tests` of `platform-pr-check.yml` runs it.

`--hold` says what fails the call:

- `all`: every reason. So develop judges itself, and with it the release `develop` -> `staging`.
- `own`: only what the change since `--base` (`origin/develop`) brings, by the row at the commit the branch left it at:
  - a run or endpoint without a row, a row without a run, a test in no run and a definition or file that cannot be read:
    these come from a change alone, never from time;
  - a row the branch changed that does not pass, such as a red run it entered. A branch that changes nothing but the
    lists enters what a run gave and did not cause it, so a red run holds it as little as an old one;
  - a row that is too old, when the base has no row of that name or one that still passes now: time alone would have
    made the row of the base old as well.
  Every other reason is named and holds nothing: the row was old or red without the change.

`scripts/due_tests.py check` and `scripts/response_times_touched.py` judge beside it that the change renewed what it
touches.

The report names the rows that pass today and are over 72 hours old within the next 24 hours, so that they are renewed
before they hold a release. They fail nothing.

Output: the reports in Markdown. `--json` writes one entry per list: the context, the state and the description of its
commit status, the level of its annotation and the text about the rows that end soon. Exit code: 0 nothing holds, 1 a
list holds, 2 a list could not be judged.
"""

from __future__ import annotations

import argparse
import csv
import functools
import importlib.util
import json
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
SOON = timedelta(hours=24)
"""How far ahead a row that gets too old is named."""
NAMED = 20
"""How many of these rows the annotation names; the report names all."""
OTHERS = "Not of this change. "
"""What the description starts with when the reasons hold the release but not this pull request."""


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package, and `python3 -I` leaves it out of the path)."""
    spec = importlib.util.spec_from_file_location(f"list_checks_{name}", Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


due = beside("due_tests")
heavy = due.check
times = due.times
HEAVY = "heavy results check"
TIMES = "response times check"
"""The contexts of the two commit statuses."""
BY_ROW = {"failed", "too_old", "never_ran", "not_measured", "future", "unreadable", *times.times.IGNORE_REASONS}
"""The reasons a row itself gives; every other one comes from a change of the source or of the list's names alone."""
MESSAGE: int = heavy.MESSAGE


class Judged(NamedTuple):
    """What one list says at a moment."""

    context: str
    message: str
    report: str
    problems: Mapping[str, Sequence[str]]
    rows: Mapping[str, Any]
    soon: Sequence[str]
    """The rows that pass now and are too old within `SOON`."""
    passes: Callable[[Any], bool]
    """Whether a row of this list, such as one of the base, holds nothing at the same moment."""


def holds_nothing(row: Any, reason: str | None, now: datetime) -> bool:
    """Whether a row passes or is ignored at `now`; both lists read `ignored_until` the same way, and a value that is
    never valid holds the release whatever the row's result says."""
    until, wrong = times.times.ignored(row.ignored_until, now) if row is not None else (None, "")
    return until is not None or (reason is None and not wrong)


def of_heavy(root: Path, now: datetime) -> Judged:
    rows, definition, inventory = heavy.read(root)
    verdict = heavy.judge(rows, definition, inventory, now)
    age = timedelta(hours=definition.max_age_hours)
    soon = [
        run.name
        for run in definition.runs
        if run.name in rows
        and run.name not in verdict.ignored
        and heavy.reason_of(rows[run.name], now, age) is None
        and heavy.reason_of(rows[run.name], now + SOON, age) == "too_old"
    ]
    report = heavy.summary(verdict, definition, inventory)

    def passes(row: Any) -> bool:
        return holds_nothing(row, heavy.reason_of(row, now, age), now)

    return Judged(HEAVY, heavy.message(verdict), report, verdict.problems, rows, soon, passes)


def of_times(root: Path, now: datetime) -> Judged:
    file = root / times.times.FILE.relative_to(times.times.ROOT)
    rows = times.rows_of(times.times.list_text(file))
    routes = times.times.endpoints(root)
    verdict = times.judge(rows, routes, now, times.times.counts_beside(file))
    soon = [
        name
        for name in sorted(routes & rows.keys(), key=lambda name: name.partition(" ")[::-1])
        if name not in verdict.ignored
        and times.reason_of(rows[name], now) is None
        and times.reason_of(rows[name], now + SOON) == "too_old"
    ]

    def passes(row: Any) -> bool:
        return holds_nothing(row, times.reason_of(row, now), now)

    return Judged(TIMES, times.message(verdict), times.summary(verdict), verdict.problems, rows, soon, passes)


def heavy_before(root: Path, commit: str) -> dict[str, Any]:
    """The rows of the list of the heavy test runs at `commit`, with its entries."""
    results = heavy.results
    file = results.RESULTS.relative_to(results.ROOT)
    text = text_at(root, commit, file)
    ask = functools.partial(due.git, root)
    texts = results.times.entries_at(ask, root, file, commit, results.with_entries)
    return dict(results.with_entries(results.table(text) if text else {}, texts))


def times_before(root: Path, commit: str) -> dict[str, Any]:
    """The rows of the list of the response times at `commit`, with its entries."""
    file = times.times.FILE.relative_to(times.times.ROOT)
    ask = functools.partial(due.git, root)
    texts = times.times.entries_at(ask, root, file, commit, times.times.with_entries)
    return dict(times.times.with_entries(times.times.read(text_at(root, commit, file)), texts))


def text_at(root: Path, commit: str, file: Path) -> str:
    """The text of `file` at `commit`, empty when it was not there."""
    name = file.as_posix()
    there = due.git(root, "ls-tree", "--name-only", commit, "--", name)
    return str(due.git(root, "show", f"{commit}:{name}")) if there else ""


def lists_only(files: Sequence[str]) -> bool:
    """Whether a change of these files changes nothing but the two lists, their entries and the files beside them."""
    tests = heavy.results.RESULTS.relative_to(heavy.results.ROOT)
    measured = times.times.FILE.relative_to(times.times.ROOT).parent
    folders = (f"{heavy.results.entries.folder(tests).as_posix()}/", f"{measured.as_posix()}/")
    return all(file == tests.as_posix() or file.startswith(folders) for file in files)


def own(judged: Judged, before: Mapping[str, Any], entered_only: bool) -> list[str]:
    """The names whose reason the change itself brings (module docstring); `before` has the rows of the base."""
    found = []
    for reason, names in judged.problems.items():
        for name in names:
            if reason not in BY_ROW:
                holds = True
            elif reason == "too_old":
                holds = name not in before or judged.passes(before[name])
            else:
                changed = name not in before or judged.rows[name] != before[name]
                holds = changed and not (reason == "failed" and entered_only)
            if holds:
                found.append(name)
    return found


Read = Callable[[Path, datetime], Judged]
Before = Callable[[Path, str], dict[str, Any]]
LISTS: tuple[tuple[str, Read, Before], ...] = ((HEAVY, of_heavy, heavy_before), (TIMES, of_times, times_before))


def entry(context: str, state: str, description: str, level: str, soon: str = "") -> dict[str, str]:
    return {"context": context, "state": state, "description": description[:MESSAGE], "level": level, "soon": soon}


def result(judged: Judged, root: Path, base: str | None, before: Before) -> tuple[dict[str, str], str]:
    """The entry of a list for `--json` and its report. Without a `base` every reason holds."""
    names = [name for found in judged.problems.values() for name in found]
    held = names
    if names and base is not None:
        start, files = due.changed(root, base)
        held = own(judged, before(root, start), lists_only(files))
    report = judged.report
    if base is not None and names:
        report += f"\n## {len(held)} of this change\n\nOnly these hold this pull request.\n\n"
        report += "".join(f"- `{name}`\n" for name in held)
    soon = ""
    if judged.soon:
        hours = f"{SOON.total_seconds() / 3600:.0f} hours"
        title = f"{len(judged.soon)} pass today and are too old within the next {hours}"
        report += f"\n## {title}\n\n" + "".join(f"- `{name}`\n" for name in judged.soon)
        more = f" and {len(judged.soon) - NAMED} more (job summary)" if len(judged.soon) > NAMED else ""
        soon = f"{title}: {', '.join(judged.soon[:NAMED])}{more}"
    if held:
        return entry(judged.context, "failure", judged.message, "error", soon), report
    if names:
        return entry(judged.context, "success", OTHERS + judged.message, "warning", soon), report
    return entry(judged.context, "success", judged.message, "notice", soon), report


def main(argv: Sequence[str] | None = None, root: Path = ROOT, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description="Judge the two lists of the release gate before the release.")
    parser.add_argument("--hold", choices=("all", "own"), required=True, help="which reasons fail the call")
    parser.add_argument("--base", default=due.BASE, help="what `own` compares with (default: %(default)s)")
    parser.add_argument("--json", type=Path, help="write the commit statuses to this file")
    args = parser.parse_args(argv)
    now = now or datetime.now(UTC).replace(microsecond=0)
    base = args.base if args.hold == "own" else None
    entries = []
    for context, read, before in LISTS:
        try:
            found, report = result(read(root, now), root, base, before)
        except (OSError, ValueError, TypeError, csv.Error, subprocess.SubprocessError) as error:
            why = f"{error} {getattr(error, 'stderr', None) or ''}".replace("\n", " ").strip()
            found = entry(context, "error", f"Not judged: {why}", "error")
            report = f"# {context}: not judged\n\n{why}\n"
        entries.append(found)
        print(report)
    if args.json:
        args.json.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    states = {found["state"] for found in entries}
    return 2 if "error" in states else int("failure" in states)


if __name__ == "__main__":
    sys.exit(main())
