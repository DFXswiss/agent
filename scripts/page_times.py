"""The list of the page times: the bounds of the held pages, judged by the measurement and not by a test (ADR-3753).

`docs/platform/measurements/page-times.csv` holds two rows for each page of `HELD` in `web/e2e/volume/page-budget.ts`
and each project of the volume gate (`PROJECTS`), in the form of the response-time file (`scripts/response_times.py`:
columns `endpoint,duration_ms,measured_at,ignored_until`, a blank line between two rows, `<name>,0,0,` for a row that
was never measured):

- `<project> <page> visit`: the in-app visit of the page, judged at 100 ms on the desktop and 400 ms on the phone
  (06-web.md section 12.2a, `PAGE_BUDGET_MS` times `PHONE_FACTOR`);
- `<project> <page> hub`: the slowest hub time of the requests the visit waited for, judged at 50 ms (`HUB_BUDGET_MS`).

The bounds are read from `page-budget.ts`, so they have one place. The times are those measured, never scaled by the
slowdown of the test device: the list judges each one at its bound as it stands, as the response times are judged.
The volume gate prints one line per visit of a held page (`pageTimeLine` of `page-budget.ts`):

    PAGE-TIME 2026-12-28T16:00:00.123Z volume route:/community visit=41 hub=9

The measurement of a single page is the one test of the volume gate that opens it, for both projects; its lines are
fed here and enter the rows of that page:

    cd web && npx playwright test --project=volume --project=volume-mobile e2e/volume/community.spec.ts \\
        -g 'route:/community$' | python3 ../scripts/page_times.py

A row gets the slowest value of the fed lines with the time of the newest one, when that is newer than its row (of the
same time, the slower one stays). `-` is no value: the content did not show, or no request named a hub time, which the
test itself fails. A hub time with `+` behind it (`hub=61+`, `INCOMPLETE`) is the slowest of a visit in which another
request named none: the true value is at least that. Over its bound it enters the row, since the overrun is known;
within it, it is no value, because an incomplete visit is no proof that the page keeps the bound, so it renews no row.
A line of a page or project without a row is left out and named on standard error, and so is every value over its
bound. A value within its bound takes the row's `ignored_until` back, a slower one leaves it.

    python3 scripts/page_times.py --pages
    python3 scripts/page_times.py --ignore "<row>" 2027-01-10T00:00:00Z
    python3 scripts/page_times.py --unignore "<row>"
    python3 -I scripts/page_times.py --check

`--pages` gives every held page and project exactly its two rows (a page that enters `HELD` gets them without a
measurement); `tests/platform/test_page_times.py` fails while the list and `HELD` differ. `--ignore` and `--unignore`
work as those of the response times, at most `IGNORE_DAYS` ahead. `--check` judges every row: it passes only when each
one that is not ignored was measured within `MAX_AGE_HOURS` and lies within its bound; it names every other row with its
value and bound. Exit code: 0 done or passed, 1 not passed, 2 for a file of another shape or a refused option; nothing
is written then. Standard library only.

    python3 scripts/page_times.py --touched

is the guard of the light check (`scripts/light_consistency.py`, `TOUCHED_GUARDS`): when the change touches the held
pages or the list (`TOUCHING`, against its merge base with `origin/develop`), it judges the list as `--check` does;
otherwise it passes. 2 without that history.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, TextIO

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "docs" / "platform" / "measurements" / "page-times.csv"
"""The list of the page times."""
BUDGET = ROOT / "web" / "e2e" / "volume" / "page-budget.ts"
"""The page budget of the volume gate: the held pages and the bounds."""
PROJECTS = ("volume", "volume-mobile")
"""The projects of the volume gate that measure the held pages; a name that ends in `-mobile` is the phone."""
KINDS = ("visit", "hub")
"""The two rows of a page and project: the in-app visit and the slowest hub time of its requests."""
MAX_AGE_HOURS = 72
"""How old a measurement may be, as for the response times (`scripts/response_times_check.py`)."""
LINE = re.compile(
    r"\bPAGE-TIME\s+(?P<at>\S+)\s+(?P<project>\S+)\s+(?P<page>\S+)\s+visit=(?P<visit>\S+)\s+hub=(?P<hub>\S+)\s*$"
)
"""A line of a visit (`pageTimeLine` of `page-budget.ts`)."""
INCOMPLETE = "+"
"""What follows a hub time from a visit in which another request named none: a lower bound of the true value."""
BASE_REF = "origin/develop"
"""What a change is compared with (`--touched`), as `scripts/inventory_additions.py` does."""
TOUCHING = ("web/e2e/volume/page-budget.ts", "docs/platform/measurements/page-times.csv")
"""The files whose change makes the guard judge the list: the held pages and their bounds, and the list itself."""
CONSTANT = r"export const {name} = (?P<value>[0-9]+);"
HELD_BLOCK = re.compile(r"export const HELD\b.*?\n\]\);", re.DOTALL)
HELD_ID = re.compile(r"^\s*\[?\s*'(?P<id>(?:route|tab):[^']+)'", re.MULTILINE)


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package, and `python3 -I` leaves it out of the path)."""
    spec = importlib.util.spec_from_file_location(f"page_times_{name}", Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


times = beside("response_times")
Row = times.Row
IGNORE_DAYS: int = times.IGNORE_DAYS


def constant(text: str, name: str) -> int:
    """The number of the constant `name` in the text of `page-budget.ts`; ValueError without it."""
    found = re.search(CONSTANT.format(name=name), text)
    if found is None:
        raise ValueError(f"{BUDGET.name} has no constant {name}")
    return int(found.group("value"))


def budget(text: str) -> tuple[list[str], dict[str, float]]:
    """The held pages of the text of `page-budget.ts` in their order, and the bound of each row kind and project:
    `visit <project>` and `hub`. ValueError when the text does not name them."""
    block = HELD_BLOCK.search(text)
    pages = [found.group("id") for found in HELD_ID.finditer(block.group(0))] if block else []
    if not pages:
        raise ValueError(f"{BUDGET.name} holds no page in HELD")
    page, hub, phone = (constant(text, name) for name in ("PAGE_BUDGET_MS", "HUB_BUDGET_MS", "PHONE_FACTOR"))
    bounds = {f"visit {project}": float(page * (phone if project.endswith("-mobile") else 1)) for project in PROJECTS}
    return pages, bounds | {"hub": float(hub)}


def names(pages: Iterable[str]) -> list[str]:
    """The rows of these pages: each project and kind."""
    return [f"{project} {page} {kind}" for page in pages for project in PROJECTS for kind in KINDS]


def bound_of(name: str, bounds: Mapping[str, float]) -> float:
    """The bound of the row `name` (`<project> <page> <kind>`)."""
    project, _, kind = name.split(" ")
    return bounds["hub"] if kind == "hub" else bounds[f"visit {project}"]


def order(row: Any) -> tuple[str, str, str]:
    """The order of the list: the page, then the project, then the kind."""
    project, page, kind = row.endpoint.split(" ")
    return page, project, kind


def value_of(text: str, name: str, bounds: Mapping[str, float]) -> str | None:
    """The value of the row `name` in a field of a line, None for none: `-`, a field that does not parse, and a lower
    bound (`INCOMPLETE`) within the row's bound, which proves nothing; one over it is a known overrun and counts."""
    value: str | None = times.duration(text.removesuffix(INCOMPLETE))
    if value is None or not text.endswith(INCOMPLETE):
        return value
    project, _, kind = name.split(" ")
    bound = bounds.get("hub" if kind == "hub" else f"visit {project}")
    # a project without a bound has no row: its line is left out and named all the same (`update`)
    return value if bound is None or float(value) > bound else None


def fed(lines: Iterable[str], bounds: Mapping[str, float]) -> tuple[dict[str, Any], int]:
    """What the lines say of every row: the slowest value with the time of the newest line that gives one
    (`value_of`, with the bounds of `budget`), and the count of lines `PAGE-TIME` that were skipped because a field
    does not parse."""
    found: dict[str, Any] = {}
    skipped = 0
    for line in lines:
        if "PAGE-TIME" not in line:
            continue
        match = LINE.search(line)
        moment = times.timestamp(match.group("at")) if match else None
        if match is None or moment is None:
            skipped += 1
            continue
        for kind in KINDS:
            name = f"{match.group('project')} {match.group('page')} {kind}"
            value = value_of(match.group(kind), name, bounds)
            if value is None:
                continue  # `-`, or a lower bound within the bound: the visit gives no value of this kind
            row = Row(name, "0.0" if value == times.NEVER else value, moment)
            held = found.get(name, row)
            last = row if times.newer(row, held) else held
            slowest = max(held, row, key=lambda one: float(one.duration_ms))
            found[name] = slowest._replace(measured_at=last.measured_at)
    return found, skipped


def within(row: Any, bounds: Mapping[str, float]) -> bool:
    """Whether the row holds a measurement within its bound."""
    return row.measured_at is not None and float(row.duration_ms) <= bound_of(row.endpoint, bounds)


def read(path: Path) -> dict[str, Any]:
    """The rows of the list at `path`, none when it is missing."""
    return dict(times.file_rows(path))


def store(path: Path, rows: Iterable[Any]) -> None:
    """Write the list at `path` with these rows, in its order."""
    times.store(path, sorted(rows, key=order), every=True)


def update(path: Path, lines: Iterable[str], text: str) -> tuple[list[str], list[str], list[str], int]:
    """Enter the fed `lines` into the list at `path`; the rows replaced, the lines of no row, what to say of each value
    over its bound, and the count of skipped lines."""
    pages, bounds = budget(text)
    wanted = set(names(pages))
    found, skipped = fed(lines, bounds)
    with times.alone(path):
        held = read(path)
        rows = dict(held)
        for name, row in found.items():
            before = rows.get(name)
            if name in wanted and times.replaces(row, before):
                until = "" if before is None or within(row, bounds) else before.ignored_until
                rows[name] = row._replace(ignored_until=until)
        store(path, rows.values())
    replaced = sorted(name for name, row in rows.items() if held.get(name) != row)
    over = [
        f"{name}: {row.duration_ms} ms > {bound_of(name, bounds):g} ms"
        for name, row in sorted(found.items())
        if name in wanted and not within(row, bounds)
    ]
    return replaced, sorted(found.keys() - wanted), over, skipped


def complete(path: Path, text: str) -> tuple[list[str], list[str]]:
    """Give the list exactly the rows of the held pages; the rows added and those removed."""
    wanted = names(budget(text)[0])
    with times.alone(path):
        held = read(path)
        store(path, [held.get(name, Row(name)) for name in wanted])
    return sorted(set(wanted) - held.keys()), sorted(held.keys() - set(wanted))


def ignore(path: Path, name: str, until: str) -> None:
    """Give the row `name` this `ignored_until`, empty to take it back; ValueError without such a row."""
    with times.alone(path):
        held = read(path)
        if name not in held:
            raise ValueError(f"no row {name}")
        held[name] = held[name]._replace(ignored_until=until)
        store(path, held.values())


def check(path: Path, text: str, now: datetime) -> tuple[bool, list[str]]:
    """The verdict on the list at `path` at `now` and a line for each row that does not pass or is ignored."""
    pages, bounds = budget(text)
    held = read(path)
    lines = [f"without row: {name}" for name in names(pages) if name not in held]
    passed = not lines
    for name in names(pages):
        row = held.get(name)
        if row is None:
            continue
        until, reason = times.ignored(row.ignored_until, now)
        if row.measured_at is None:
            verdict = "never measured"
        elif row.measured_at > now or now - row.measured_at > timedelta(hours=MAX_AGE_HOURS):
            verdict = f"measured {times.written(row.measured_at)}, not within the last {MAX_AGE_HOURS} hours"
        elif not within(row, bounds):
            verdict = f"{row.duration_ms} ms > {bound_of(name, bounds):g} ms"
        else:
            verdict = ""
        if reason:
            verdict = f"{verdict}; " if verdict else ""
            verdict += times.IGNORE_REASONS[reason][0]
            until = None
        if until is not None:
            lines.append(f"ignored until {times.written(until)}: {name}{f': {verdict}' if verdict else ''}")
        elif verdict:
            passed = False
            lines.append(f"{name}: {verdict}")
    return passed, lines


def touched(root: Path) -> list[str]:
    """The files of `TOUCHING` the checkout at `root` changed since its merge base with `BASE_REF`, also uncommitted
    ones; OSError without that history."""

    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise OSError(f"git {' '.join(args[:2])} failed: {done.stderr.strip()} (fetch {BASE_REF} first)")
        return done.stdout

    start = git("merge-base", BASE_REF, "HEAD").strip()
    return sorted(filter(None, git("diff", "--name-only", "--no-renames", start, "--", *TOUCHING).splitlines()))


def guard() -> int | None:
    """`--touched`: the exit code when the change leaves the list alone (0) or there is no history (2); None when the
    list is to be judged."""
    try:
        changed = touched(ROOT)
    except OSError as error:
        print(f"page times: not judged: {error}", file=sys.stderr)
        return 2
    if not changed:
        print("page times: the change touches no held page and not the list")
        return 0
    print(f"page times: the change touches {', '.join(changed)}")
    return None


def main(argv: Sequence[str] | None = None, stdin: TextIO | None = None, now: datetime | None = None) -> int:
    """Enter the lines `PAGE-TIME` of standard input, or do what one of the options says (module docstring)."""
    parser = argparse.ArgumentParser(description="The list of the page times of the held pages.")
    parser.add_argument("--file", type=Path, default=FILE, help="the list (default: %(default)s)")
    parser.add_argument("--budget", type=Path, default=BUDGET, help="the page budget (default: %(default)s)")
    parts = parser.add_mutually_exclusive_group()
    parts.add_argument("--pages", action="store_true", help="read no line; give every held page its rows")
    parts.add_argument("--ignore", nargs=2, metavar=("ROW", "TIME"), help="ignore this row until TIME (UTC)")
    parts.add_argument("--unignore", metavar="ROW", help="count this row again")
    parts.add_argument("--check", action="store_true", help="judge every row at its bound and its age")
    parts.add_argument("--touched", action="store_true", help="judge the list when the change touches it")
    args = parser.parse_args(argv)
    moment = now or datetime.now(UTC)
    if args.touched:
        judged = guard()
        if judged is not None:
            return judged
        args.check = True
    try:
        text = args.budget.read_text(encoding="utf-8")
        if args.ignore or args.unignore:
            name, until = args.ignore or (args.unignore, "")
            if args.ignore:
                times.settable(until, moment)
            ignore(args.file, name, until)
            print(f"{name}: ignored until {until}" if until else f"{name}: counts again")
            return 0
        if args.pages:
            added, gone = complete(args.file, text)
            print(f"{args.file}: {len(added)} rows without a measurement added, {len(gone)} removed", file=sys.stderr)
            for name in gone:
                print(f"removed, no held page: {name}", file=sys.stderr)
            return 0
        if args.check:
            passed, lines = check(args.file, text, moment)
            print("page times: passed" if passed else "page times: not passed")
            for line in lines:
                print(f"- {line}")
            return 0 if passed else 1
        replaced, foreign, over, skipped = update(args.file, stdin or sys.stdin, text)
    except (OSError, ValueError) as error:
        print(f"{args.file}: {error}; nothing was written", file=sys.stderr)
        return 2
    print(f"{args.file}: {len(replaced)} rows entered, {skipped} PAGE-TIME lines skipped", file=sys.stderr)
    for name in foreign:
        print(f"left out, no held page: {name}", file=sys.stderr)
    for line in over:
        print(f"over its bound: {line}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
