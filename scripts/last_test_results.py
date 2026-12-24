"""The last result of every test, one row per test, in `docs/platform/test-results.csv`.

    python3 scripts/last_test_results.py --cores <n> <report>...
    python3 scripts/last_test_results.py --prune <list>...

A `<report>` is what a runner wrote about its tests; the format is read from the content:

- pytest: `--junitxml=<file>`
- Vitest: `--reporter=junit --outputFile.junit=<file>`
- Playwright: `--reporter=json` with `PLAYWRIGHT_JSON_OUTPUT_FILE=<file>`
- Go: `go test -json ./... > <file>`
- a file of this script's own format

A `<list>` names tests that need not have run: `pytest --collect-only -q`, `vitest list --json=<file>`,
`playwright test --list --reporter=json` or `go test -json -list . ./...`, each written to a file. It adds an empty row
for a test the file does not hold yet. `--prune` also drops every row that no given file names, so it is for a call with
the lists of all suites.

A row holds the test's full name, the start of its last run in UTC, its seconds, the cores of the machine (`--cores`)
and `pass` or `fail`. The newer run replaces the row. A test that skipped itself has no result, and one that never ran
has nothing but its name: no value is guessed.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs" / "platform" / "test-results.csv"
HEADER = ("test", "last_run", "duration_seconds", "cpu_cores", "result")
PYTEST_ROOTS = ("", "tests/platform/")
"""Where the paths of a pytest report start: the repository (legacy suite) or the rootdir of the platform suite."""
GO_TEST = re.compile(r"(?:Test|Fuzz|Example)\w*")


class Run(NamedTuple):
    """The last run of a test; every field is empty for a test that never ran."""

    last_run: str = ""
    seconds: str = ""
    cores: str = ""
    result: str = ""


Results = dict[str, Run]


class ReportError(ValueError):
    """A file that is no report this script knows, or that names a test it cannot place in the repository."""


def utc(value: str) -> str:
    """An ISO 8601 time as UTC to the second; a time without an offset is UTC (the test machines run in UTC)."""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ran(start: str, seconds: float, cores: str, result: str) -> Run:
    if not cores:
        raise ReportError("--cores is missing: the report holds tests that ran")
    return Run(utc(start), f"{seconds:.3f}", cores, result)


def numbered(found: Iterable[tuple[str, Run]]) -> Results:
    """Vitest and Playwright allow two tests of one name in a file: the second is `<name> #2`, in the file's order."""
    results: Results = {}
    for name, run in found:
        unique, count = name, 1
        while unique in results:
            count += 1
            unique = f"{name} #{count}"
        results[unique] = run
    return results


def pytest_file(path: str, root: Path) -> str:
    """The test file `path` of a pytest name, relative to the repository."""
    for start in PYTEST_ROOTS:
        if (root / start / path).is_file():
            return start + path
    raise ReportError(f"{path}: no such test file in the repository")


def pytest_name(classname: str, name: str, root: Path) -> str:
    """The node ID of a JUnit test case of pytest, whose `classname` is the dotted path of the file and its classes."""
    parts = classname.split(".")
    for count in range(len(parts), 0, -1):
        try:
            file = pytest_file("/".join(parts[:count]) + ".py", root)
        except ReportError:
            continue
        return "::".join([file, *parts[count:], name])
    raise ReportError(f"{classname}: no such test file in the repository")


def junit(text: str, cores: str, root: Path) -> Results:
    """pytest and Vitest: a Vitest test case has its file below `web/` as `classname`."""
    from_pytest: Results = {}
    from_vitest: list[tuple[str, Run]] = []
    for suite in ET.fromstring(text).iter("testsuite"):
        for case in suite.findall("testcase"):
            bad = case.find("failure") is not None or case.find("error") is not None
            result = "fail" if bad else "" if case.find("skipped") is not None else "pass"
            run = ran(suite.get("timestamp", ""), float(case.get("time", "0")), cores, result)
            classname, name = case.get("classname", ""), case.get("name", "")
            if (root / "web" / classname).is_file():
                from_vitest.append((f"web/{classname} > {name}", run))
            elif classname:
                test = pytest_name(classname, name, root)
                # a failed test with an error in its teardown has two test cases
                if test not in from_pytest or result == "fail":
                    from_pytest[test] = run
            else:
                raise ReportError(f"{name}: not collected, so the report names no test")
    return from_pytest | numbered(from_vitest)


def playwright(report: Mapping[str, Any], cores: str) -> Results:
    def walk(suite: Mapping[str, Any], titles: tuple[str, ...]) -> Iterator[tuple[str, Run]]:
        for spec in suite.get("specs", ()):
            for test in spec["tests"]:
                name = " > ".join((f"web/e2e/{spec['file']} [{test['projectName']}]", *titles, spec["title"]))
                attempts = test.get("results") or ()
                if not attempts:
                    yield name, Run()
                    continue
                last = attempts[-1]
                result = {"expected": "pass", "unexpected": "fail", "flaky": "fail"}.get(test["status"], "")
                if last["status"] == "interrupted":
                    result = ""
                yield name, ran(last["startTime"], last["duration"] / 1000, cores, result)
        for child in suite.get("suites", ()):
            yield from walk(child, (*titles, child["title"]))

    # the suite of a file has the file as its title, which the name holds already
    return numbered(entry for file in report["suites"] for entry in walk(file, ()))


def vitest_list(tests: Sequence[Mapping[str, Any]], root: Path) -> Results:
    web = root / "web"
    return numbered((f"web/{Path(test['file']).relative_to(web).as_posix()} > {test['name']}", Run()) for test in tests)


def go(lines: Iterable[str], cores: str, root: Path) -> Results:
    module = (root / "launcher" / "go.mod").read_text(encoding="utf-8").split(maxsplit=2)[1]
    results: Results = {}
    started: dict[str, str] = {}
    for line in lines:
        event = json.loads(line)
        package = "launcher" + event.get("Package", "").removeprefix(module)
        test, action = event.get("Test"), event["Action"]
        if test is None:
            listed = event.get("Output", "").strip()
            if action == "output" and GO_TEST.fullmatch(listed):
                results.setdefault(f"{package}::{listed}", Run())
        elif action == "run":
            started[f"{package}::{test}"] = event["Time"]
        elif action in ("pass", "fail", "skip"):
            name = f"{package}::{test}"
            result = "" if action == "skip" else action
            results[name] = ran(started[name], event["Elapsed"], cores, result)
    return results


def table(text: str) -> Results:
    rows = csv.reader(io.StringIO(text))
    if tuple(next(rows, ())) != HEADER:
        raise ReportError(f"the first line is not {','.join(HEADER)}")
    return {name: Run(*values) for name, *values in rows}


def read(text: str, cores: str = "", root: Path = ROOT) -> Results:
    """The tests of one report or list; the content tells the format."""
    if text.startswith(",".join(HEADER)):
        return table(text)
    if text.lstrip().startswith("<"):
        return junit(text, cores, root)
    if text.lstrip().startswith("["):
        return vitest_list(json.loads(text), root)
    if text.startswith("{"):
        first = text.splitlines()[0]
        if '"Action"' in first:
            return go(text.splitlines(), cores, root)
        return playwright(json.loads(text), cores)
    results: Results = {}
    for line in text.splitlines():
        file, colons, rest = line.partition("::")
        # the message of a file that failed to collect names it within a sentence
        if colons and file.endswith(".py") and " " not in file:
            results[f"{pytest_file(file, root)}::{rest}"] = Run()
    if not results:
        raise ReportError("no report or list of tests this script knows")
    return results


def merged(results: Results, reports: Iterable[Results], prune: bool = False) -> Results:
    """`results` with every report: a run replaces an older one. `prune` drops the tests no report names; a subtest of
    Go (`TestA/case`), which no list shows, stays with its test."""
    found = dict(results)
    named: set[str] = set()
    for report in reports:
        named |= report.keys()
        for name, run in report.items():
            if name not in found or run.last_run >= (found[name].last_run or "0"):
                found[name] = run
    if prune:
        found = {name: run for name, run in found.items() if name in named or _go_parent(name) in named}
    return found


def _go_parent(name: str) -> str:
    package, colons, test = name.partition("::")
    return f"{package}{colons}{test.split('/', 1)[0]}" if package.startswith("launcher") else name


def text_of(results: Results) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows((name, *results[name]) for name in sorted(results))
    return out.getvalue()


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="Merge test reports into the file with the last result of every test.")
    parser.add_argument("--cores", default="", help="the CPU cores of the machine the reports come from")
    parser.add_argument("--prune", action="store_true", help="drop the tests that no given file names")
    parser.add_argument("--file", type=Path, default=RESULTS, help="the file to update")
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args(argv)
    reports = []
    for path in args.reports:
        try:
            reports.append(read(path.read_text(encoding="utf-8"), args.cores, root))
        except ReportError as error:
            print(f"{path}: {error}", file=sys.stderr)
            return 1
    old = table(args.file.read_text(encoding="utf-8")) if args.file.exists() else {}
    args.file.write_text(text_of(merged(old, reports, args.prune)), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
