"""The list of the page times: the maximum of each held page, judged by the measurement and not by a test (ADR-3753).

`docs/platform/measurements/page-times.csv` holds one row for each page of `HELD` in `web/e2e/volume/page-budget.ts`
and each project of the volume gate (`PROJECTS`), `<project> <page> visit`: the in-app visit of the page (06-web.md
section 12.2a). It has the form of the response-time file (`scripts/response_times.py`: columns
`endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason`, a blank line between two rows, `0,0` for a row that
was never measured).

**The maximum** (owner's rule of 2026-12-30): every single visit stays within `max_ms` of its own row. The default is
`DEFAULT_MAX_MS` of `scripts/list_entries.py`; more needs a `max_reason`, less needs none. The maximum of a page on the
phone is never below the one of the same page on the desktop and never below `PHONE_FLOOR_MS`. It stands in the list
alone, which the volume gate reads too (`web/e2e/volume/maximum.ts`), and no measurement changes it, only

    python3 scripts/page_times.py --maximum "<row>" <ms> "<reason>"

A request the visit waits for has no row here: it holds the maximum of its endpoint, which the list of the response
times judges.

The times are those measured, never scaled by the slowdown of the test device: the list judges each one as it stands,
as the response times are judged. The volume gate prints one line per visit of a held page (`pageTimeLine` of
`page-budget.ts`):

    PAGE-TIME 2026-12-28T16:00:00.123Z volume route:/community visit=41

The measurement of a single page is the one test of the volume gate that opens it, for both projects; its lines are
fed here and enter the rows of that page:

    cd web && npx playwright test --project=volume --project=volume-mobile e2e/volume/community.spec.ts \\
        -g 'route:/community$' | python3 ../scripts/page_times.py

A row gets the slowest value of the fed lines with the time of the newest one, when that is newer than its row (of the
same time, the slower one stays). `-` is no value: the content did not show, which the test itself fails. A line of a
page or project without a row is left out and named on standard error, and so is every value over its maximum. A value
within its maximum takes the row's `ignored_until` back, a slower one leaves it.

    python3 scripts/page_times.py --pages
    python3 scripts/page_times.py --ignore "<row>" 2027-01-10T00:00:00Z
    python3 scripts/page_times.py --unignore "<row>"
    python3 -I scripts/page_times.py --check

`--pages` gives every held page exactly its row of each project (a page that enters `HELD` gets them with the default
and without a measurement); `tests/platform/test_page_times.py` fails while the list and `HELD` differ. `--ignore` and
`--unignore` work as those of the response times, at most `IGNORE_DAYS` ahead. `--check` judges every row: it passes
only when each one has a maximum that passes (`maximum_problem`), ignored or not and also a row of no held page, and
each one of a held page that is not ignored was measured within `MAX_AGE_HOURS` and lies within its maximum; it names
every other row with what is wrong. Exit code: 0
done or passed, 1 not passed, 2 for a file of another shape or a refused option; nothing is written then. Standard
library only.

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
"""The page budget of the volume gate: the held pages."""
PHONE = "-mobile"
"""How the name of a project of the phone ends."""
PROJECTS = ("volume", f"volume{PHONE}")
"""The projects of the volume gate that measure the held pages: the desktop and the phone."""
KIND = "visit"
"""What a row measures: the in-app visit."""
PHONE_FLOOR_MS = 400.0
"""The least maximum in ms of a page on the phone, whose CPU is throttled on purpose. The one place of this number."""
MAX_AGE_HOURS = 72
"""How old a measurement may be, as for the response times (`scripts/response_times_check.py`)."""
LINE = re.compile(r"\bPAGE-TIME\s+(?P<at>\S+)\s+(?P<project>\S+)\s+(?P<page>\S+)\s+visit=(?P<visit>\S+)\s*$")
"""A line of a visit (`pageTimeLine` of `page-budget.ts`)."""
BASE_REF = "origin/develop"
"""What a change is compared with (`--touched`), as `scripts/inventory_additions.py` does."""
TOUCHING = ("web/e2e/volume/page-budget.ts", "docs/platform/measurements/page-times.csv")
"""The files whose change makes the guard judge the list: the held pages, and the list itself with the maxima."""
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


def held_pages(text: str) -> list[str]:
    """The held pages of the text of `page-budget.ts` in their order; ValueError when it names none."""
    block = HELD_BLOCK.search(text)
    pages = [found.group("id") for found in HELD_ID.finditer(block.group(0))] if block else []
    if not pages:
        raise ValueError(f"{BUDGET.name} holds no page in HELD")
    return pages


def names(pages: Iterable[str]) -> list[str]:
    """The rows of these pages, one of each project."""
    return [f"{project} {page} {KIND}" for page in pages for project in PROJECTS]


def order(row: Any) -> tuple[str, str, str]:
    """The order of the list: the page, then the project."""
    project, page, kind = row.endpoint.split(" ")
    return page, project, kind


def floor(name: str, held: Mapping[str, Any]) -> float:
    """The least maximum in ms the row `name` may have beside the rows `held`: on the phone the one of the same page on
    the desktop, at least `PHONE_FLOOR_MS`; none on the desktop."""
    project, _, rest = name.partition(" ")
    if not project.endswith(PHONE):
        return 0.0
    desktop = held.get(f"{project.removesuffix(PHONE)} {rest}")
    return PHONE_FLOOR_MS if desktop is None else max(PHONE_FLOOR_MS, float(desktop.maximum))


def maximum_problem(name: str, held: Mapping[str, Any]) -> str:
    """Why the maximum of the row `name` of `held` does not pass, empty when it does: every row has one, one above the
    default says why, and one of the phone is not below its `floor`."""
    row = held[name]
    if problem := times.maximum_problem(row):
        return str(times.MAXIMUM_REASONS[problem][0])
    least = floor(name, held)
    return f"maximum of {row.maximum:g} ms, the phone needs at least {least:g} ms" if row.maximum < least else ""


def fed(lines: Iterable[str]) -> tuple[dict[str, Any], int]:
    """What the lines say of every row: the slowest value with the time of the newest line that gives one, and the
    count of lines `PAGE-TIME` that were skipped because a field does not parse."""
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
        value = times.duration(match.group("visit"))
        if value is None:
            continue  # `-`: the content did not show, so the visit gives no value
        name = f"{match.group('project')} {match.group('page')} {KIND}"
        row = Row(name, "0.0" if value == times.NEVER else value, moment)
        held = found.get(name, row)
        last = row if times.newer(row, held) else held
        slowest = max(held, row, key=lambda one: float(one.duration_ms))
        found[name] = slowest._replace(measured_at=last.measured_at)
    return found, skipped


def read(path: Path) -> dict[str, Any]:
    """The rows of the list at `path`, none when it is missing."""
    return dict(times.file_rows(path))


def store(path: Path, rows: Iterable[Any]) -> None:
    """Write the list at `path` with these rows, in its order."""
    times.store(path, sorted(rows, key=order), every=True)


def update(path: Path, lines: Iterable[str], text: str) -> tuple[list[str], list[str], list[str], int]:
    """Enter the fed `lines` into the list at `path`; the rows replaced, the lines of no row, what to say of each value
    over its maximum, and the count of skipped lines. A row keeps its maximum."""
    wanted = set(names(held_pages(text)))
    found, skipped = fed(lines)
    with times.alone(path):
        held = read(path)
        rows = dict(held)
        for name in found.keys() & wanted:
            before = held.get(name)
            row = found[name] = times.limited(found[name], before)
            if times.replaces(row, before):
                until = "" if before is None or times.within(row) else before.ignored_until
                rows[name] = row._replace(ignored_until=until)
        store(path, rows.values())
    replaced = sorted(name for name, row in rows.items() if held.get(name) != row)
    over = [
        f"{name}: {row.duration_ms} ms > {row.maximum:g} ms"
        for name, row in sorted(found.items())
        if name in wanted and not times.within(row)
    ]
    return replaced, sorted(found.keys() - wanted), over, skipped


def complete(path: Path, text: str) -> tuple[list[str], list[str]]:
    """Give the list exactly the rows of the held pages; the rows added and those removed."""
    wanted = names(held_pages(text))
    with times.alone(path):
        held = read(path)
        store(path, [held.get(name, Row(name)) for name in wanted])
    return sorted(set(wanted) - held.keys()), sorted(held.keys() - set(wanted))


def fill(path: Path, text: str) -> None:
    """Do what `--pages` says (`complete`) and name what changed."""
    added, gone = complete(path, text)
    print(f"{path}: {len(added)} rows without a measurement added, {len(gone)} removed", file=sys.stderr)
    for name in gone:
        print(f"removed, no held page: {name}", file=sys.stderr)


def ignore(path: Path, name: str, until: str) -> None:
    """Give the row `name` this `ignored_until`, empty to take it back; ValueError without such a row."""
    with times.alone(path):
        held = read(path)
        if name not in held:
            raise ValueError(f"no row {name}")
        held[name] = held[name]._replace(ignored_until=until)
        store(path, held.values())


def limit(path: Path, name: str, ms: str, reason: str) -> None:
    """Give the row `name` this maximum; ValueError without such a row, and for a maximum that would not pass, neither
    its own nor the one of the same page on the phone (`maximum_problem`)."""
    with times.alone(path):
        held = read(path)
        if name not in held:
            raise ValueError(f"no row {name}")
        held[name] = held[name]._replace(max_ms=ms, max_reason=reason.strip())
        project, _, rest = name.partition(" ")
        for one in (name, f"{project}{PHONE} {rest}"):
            if one in held and (problem := maximum_problem(one, held)):
                raise ValueError(f"{one}: {problem}")
        store(path, held.values())


def give(path: Path, values: Sequence[str]) -> None:
    """Do what `--maximum` says: the row, the ms and the reason, which may be missing up to the default."""
    if len(values) not in (2, 3):
        raise ValueError("--maximum takes the row, the ms and, above the default, the reason")
    name, ms, reason = *values, *[""] * (3 - len(values))
    limit(path, name, ms, reason)
    print(f"{name}: at most {ms} ms")


def check(path: Path, text: str, now: datetime) -> tuple[bool, list[str]]:
    """The verdict on the list at `path` at `now` and a line for each row that does not pass or is ignored."""
    wanted = names(held_pages(text))
    held = read(path)
    lines = [f"without row: {name}" for name in wanted if name not in held]
    passed = not lines
    # the maximum of every row the list holds, whichever of them is due: a row of no held page is one as well
    for name in (*(name for name in wanted if name in held), *sorted(held.keys() - set(wanted))):
        if problem := maximum_problem(name, held):
            passed = False
            lines.append(f"{name}: {problem}")
    for name in wanted:
        row = held.get(name)
        if row is None:
            continue
        until, reason = times.ignored(row.ignored_until, now)
        if row.measured_at is None:
            verdict = "never measured"
        elif row.measured_at > now or now - row.measured_at > timedelta(hours=MAX_AGE_HOURS):
            verdict = f"measured {times.written(row.measured_at)}, not within the last {MAX_AGE_HOURS} hours"
        elif not times.within(row):
            verdict = f"{row.duration_ms} ms > {row.maximum:g} ms"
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
    parts.add_argument(
        "--maximum", nargs="+", metavar=("ROW", "MS"), help="give this row the maximum MS, with its reason"
    )
    parts.add_argument("--check", action="store_true", help="judge every row at its maximum and its age")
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
        if args.maximum:
            give(args.file, args.maximum)
        elif args.pages:
            fill(args.file, text)
        if args.maximum or args.pages:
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
        print(f"over its maximum: {line}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
