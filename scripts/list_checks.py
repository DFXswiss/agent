"""The two list checks of the release gate, early: on a pull request into develop and on develop itself.

    python3 -I scripts/list_checks.py --hold all|own [--ahead <minutes>] [--base <commit>] [--rows] [--json <file>]

The release `staging` -> `main` needs a fresh row of every heavy test run and of every endpoint (ADR-2559). This script
judges the files of its own checkout by the same code (`scripts/heavy_results_check.py`,
`scripts/response_times_check.py`) and says the same message, so a row that would hold the release shows long before it.
It starts no test and measures nothing. The part `platform tests` of `platform-pr-check.yml` runs it.

`--hold` says what fails the call:

- `all`: every reason. So develop judges itself, and with it the release `develop` -> `staging`.
- `own`: only what the change since `--base` (`origin/develop`, or `origin/base` in a clone of the platform's bundle)
  brings, by the row at the commit the branch left it at:
  - a run or endpoint without a row, a row without a run, a test in no run and a definition or file that cannot be read:
    these come from a change alone, never from time;
  - a row the branch changed that does not pass, such as a red run it entered. A branch that changes nothing but the
    lists enters what a run gave and did not cause it, so a red run holds it as little as an old one;
  - a row that is too old, when the base has no row of that name or one that still passes now: time alone would have
    made the row of the base old as well.
  Every other reason is named and holds nothing: the row was old or red without the change.

`--ahead` (with `all`) judges a list that holds nothing now once more at that many minutes from now. The check of a
merge result asks so (ADR-1660 section 4): develop judges the same content some time later, and a row that gets too old
in between has to show before the merge.

`scripts/response_times_touched.py` judges beside it that the change renewed the endpoints it touches.

`--rows` (with `own`, on the branch of a pull request) judges the rows of the heavy runs apart, as the check
`heavy test rows` (ADR-3478): a heavy run starts only after fully green light checks, so no light check may ask for its
row. It asks for a renewed row that passed or is ignored of every run the change touches (`scripts/due_tests.py check`)
and of every run the change brings, and it has a result only once each of them has its row:

- `open`: a run has no such row yet (missing, old or not renewed), so it is due or still runs. This is no state of a
  commit status: nobody posts one then, neither red nor pending (ADR-3478, amendment of 2026-12-28 on open runs). The
  annotation alone says so, and the hub holds the pull request by it;
- `failure`: every run has its row, and one failed and is not ignored, or a row or its `ignored_until` is not valid;
- `success`: every run has its row, and each passed or is ignored.

It is written to `--json` as an entry of its own and holds the pull request by that alone: it never fails this call,
unless it could not be judged. The report names every such run in full, which a commit status cuts, the open ones apart
from those that failed, and apart from both the rows whose `ignored_until` may not stand there: those need an edit and
no run.

The report names the rows that pass today and are over 72 hours old within the next 24 hours, so that they are renewed
before they hold a release. They fail nothing.

Output: the reports in Markdown. `--json` writes one entry per list, and with `--rows` one for that check: the context,
the state and the description of its commit status (none for the state `open`), the level of its annotation and the text
about the rows that end soon. Exit code: 0 nothing holds, 1 a list holds, 2 a list or the rows could not be judged.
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
ROWS = "heavy test rows"
"""The context of the check of the rows of the heavy runs (`--rows`), which is no light check."""
OPEN = "open"
"""The state of that check while a run has no row yet: the step of the light workflow posts no commit status for it."""
APART = f"Judged by `{ROWS}`. "
"""What the description of the list starts with when only that check holds the pull request."""
BY_ROW = {"failed", "too_old", "never_ran", "not_measured", "future", "unreadable", *times.times.IGNORE_REASONS}
"""The reasons a row itself gives; every other one comes from a change of the source or of the list's names alone."""
FINAL = frozenset(BY_ROW - {"too_old", "never_ran", "not_measured"})
"""Those that say that a run failed or that its row is not valid; the others, and `no_row`, say that a run is due."""
ONLY_A_RUN = frozenset({*BY_ROW, "no_row"})
"""The reasons of the list of the heavy runs that `--rows` judges apart: they are about a row, which a run gives."""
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
    routes = times.times.listed(root)
    production, volume = times.times.production_values(file), times.times.volume_values(file)
    counts = times.times.counts_beside(file)
    verdict = times.judge(rows, routes, now, counts, production=production, volume=volume)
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
    production = text_at(root, commit, file.with_name(times.times.PRODUCTION))
    return dict(times.times.with_entries(times.times.read(text_at(root, commit, file)), texts, production))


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


def own(judged: Judged, before: Mapping[str, Any], entered_only: bool) -> list[tuple[str, str]]:
    """The reasons the change itself brings, each with its name (module docstring); `before` has the rows of the
    base."""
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
                found.append((reason, name))
    return found


Read = Callable[[Path, datetime], Judged]
Before = Callable[[Path, str], dict[str, Any]]
LISTS: tuple[tuple[str, Read, Before], ...] = ((HEAVY, of_heavy, heavy_before), (TIMES, of_times, times_before))


def entry(context: str, state: str, description: str, level: str, soon: str = "") -> dict[str, str]:
    return {"context": context, "state": state, "description": description[:MESSAGE], "level": level, "soon": soon}


def result(
    judged: Judged, root: Path, base: str | None, before: Before, apart: frozenset[str] = frozenset()
) -> tuple[dict[str, str], str, list[tuple[str, str]]]:
    """The entry of a list for `--json`, its report and what holds for a reason of `apart` alone, each reason with its
    name, which holds nothing here. Without a `base` every reason holds."""
    reasons = [(reason, name) for reason, found in judged.problems.items() for name in found]
    held = reasons
    if reasons and base is not None:
        start, files = due.changed(root, base)
        held = own(judged, before(root, start), lists_only(files))
    names = [name for reason, name in held if reason not in apart]
    left = [(reason, name) for reason, name in held if reason in apart]
    report = judged.report
    if base is not None and reasons:
        report += f"\n## {len(names)} of this change\n\nOnly these hold this pull request.\n\n"
        report += "".join(f"- `{name}`\n" for name in names)
    soon = ""
    if judged.soon:
        hours = f"{SOON.total_seconds() / 3600:.0f} hours"
        title = f"{len(judged.soon)} pass today and are too old within the next {hours}"
        report += f"\n## {title}\n\n" + "".join(f"- `{name}`\n" for name in judged.soon)
        more = f" and {len(judged.soon) - NAMED} more (job summary)" if len(judged.soon) > NAMED else ""
        soon = f"{title}: {', '.join(judged.soon[:NAMED])}{more}"
    if names:
        return entry(judged.context, "failure", judged.message, "error", soon), report, left
    if reasons:
        begins = APART if left else OTHERS
        return entry(judged.context, "success", begins + judged.message, "warning", soon), report, left
    return entry(judged.context, "success", judged.message, "notice", soon), report, left


def later(read: Read, before: Before, root: Path, now: datetime, minutes: int) -> tuple[dict[str, str], str] | None:
    """The entry and the report of a list that holds the release `minutes` after `now` (`--ahead`), None when it holds
    nothing then either."""
    found, report, _left = result(read(root, now + timedelta(minutes=minutes)), root, None, before)
    if found["state"] == "success":
        return None
    words = f"Within {minutes} minutes"
    return {**found, "description": f"{words}: {found['description']}"[:MESSAGE]}, f"{words}:\n\n{report}"


def of_rows(root: Path, base: str, now: datetime, brought: Sequence[tuple[str, str]]) -> tuple[dict[str, str], str]:
    """The entry and the report of the check `ROWS`; `brought`: the runs whose missing or red row the change itself
    brings, each with its reason as the list of the heavy runs says it. While one run has no row yet the state is
    `OPEN`, whatever the others say (module docstring); that entry becomes no commit status, so it names its runs in
    full."""
    text, lacking, failed, wrong = due.touched_text(root, base, now)
    held = list(
        dict.fromkeys([*lacking, *(name for reason, name in brought if name not in wrong or reason not in FINAL)])
    )
    bad = {*failed, *(name for reason, name in brought if reason in FINAL)}
    red, still = [name for name in held if name in bad], [name for name in held if name not in bad]
    edits = {name: why for name, why in wrong.items() if name not in held}
    report = f"# {ROWS}\n\n{text}\n"
    if edits:
        report += f"\n## {len(edits)} with an `ignored_until` that may not stand there\n\nNo run is asked for these:"
        report += " correct the entry of each or take its time back, and commit that.\n\n"
        report += "".join(f"- `{name}`: {why}\n" for name, why in edits.items())
    if red:
        report += (
            f"\n## {len(red)} failed and not ignored\n\nRepair the cause of each; the new head starts again with its"
        )
        report += " Review 1.\n\n" + "".join(f"- `{name}`\n" for name in red)
    if still:
        report += (
            f"\n## {len(still)} still open\n\nThey have no renewed row, so the check has no result yet. Once every"
        )
        report += " light check of this head is green, start each of these runs and commit its row.\n\n"
        report += "".join(f"- `{name}`\n" for name in still)
    kinds = (
        (still, "heavy runs still open (due or running)"),
        (red, "heavy runs failed and not ignored"),
        (list(edits), "entries to correct"),
    )
    found = [f"{len(names)} {what}: {', '.join(names)}" for names, what in kinds if names]
    if still:
        return {**entry(ROWS, OPEN, "", "warning"), "description": "; ".join(found)}, report
    if found:
        return entry(ROWS, "failure", "; ".join(found), "error"), report
    return entry(ROWS, "success", text.partition("\n")[0], "notice"), report


UNJUDGED = (OSError, ValueError, TypeError, csv.Error, subprocess.SubprocessError)


def unjudged(context: str, error: Exception) -> tuple[dict[str, str], str]:
    """The entry and the report of a check that could not be judged."""
    why = f"{error} {getattr(error, 'stderr', None) or ''}".replace("\n", " ").strip()
    return entry(context, "error", f"Not judged: {why}", "error"), f"# {context}: not judged\n\n{why}\n"


def main(argv: Sequence[str] | None = None, root: Path = ROOT, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description="Judge the two lists of the release gate before the release.")
    parser.add_argument("--hold", choices=("all", "own"), required=True, help="which reasons fail the call")
    parser.add_argument("--base", help=f"what `own` compares with, else {due.BASE}, or {due.BUNDLE_BASE} without it")
    parser.add_argument("--rows", action="store_true", help=f"with `own`: judge the heavy rows apart, as `{ROWS}`")
    parser.add_argument("--ahead", type=int, default=0, metavar="MINUTES", help="with `all`: judge that much later too")
    parser.add_argument("--json", type=Path, help="write the commit statuses to this file")
    args = parser.parse_args(argv)
    if args.rows and args.hold != "own":
        parser.error("--rows needs --hold own")
    if args.ahead and (args.hold != "all" or args.ahead < 0):
        parser.error("--ahead needs --hold all and a number of minutes above 0")
    now = now or datetime.now(UTC).replace(microsecond=0)
    compared = due.base_of(root, args.base)
    base = compared if args.hold == "own" else None
    entries = []
    brought: list[tuple[str, str]] = []
    for context, read, before in LISTS:
        apart = ONLY_A_RUN if args.rows and context == HEAVY else frozenset()
        try:
            found, report, left = result(read(root, now), root, base, before, apart)
            brought += left
            if args.ahead and found["state"] == "success":
                found, report = later(read, before, root, now, args.ahead) or (found, report)
        except UNJUDGED as error:
            found, report = unjudged(context, error)
        entries.append(found)
        print(report)
    states = {found["state"] for found in entries}
    if args.rows:
        try:
            found, report = of_rows(root, compared, now, brought)
        except UNJUDGED as error:
            found, report = unjudged(ROWS, error)
            states.add("error")
        entries.append(found)
        print(report)
    if args.json:
        args.json.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 2 if "error" in states else int("failure" in states)


if __name__ == "__main__":
    sys.exit(main())
