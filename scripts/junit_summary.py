"""The failed tests of a JUnit XML report of pytest as Markdown, for the job summary of a GitHub Actions run (ADR-552).

The logs of this public repository's runs need a sign-in; the job summary does not. `python3 scripts/junit_summary.py
<report.xml>` prints one line per failed or erroring test with the first line of its message, at most `LIMIT` lines,
and says so when the report is missing (the run ended before pytest wrote it). Standard library only: the step runs
before or without the project's environment.
"""

from __future__ import annotations

# CI start rule live check: this comment starts platform-static and is reverted in the next commit.

import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

LIMIT = 50
"""Failed tests listed; the rest are counted."""
MESSAGE = 200
"""Characters of the first line of a failure's message."""


def failures(report: Path) -> list[tuple[str, str]]:
    """`(test, first line of the message)` of every failed or erroring test case of `report`, in report order."""
    found: list[tuple[str, str]] = []
    for case in ET.parse(report).getroot().iter("testcase"):
        problem = next((child for child in case if child.tag in ("failure", "error")), None)
        if problem is None:
            continue
        name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        text = (problem.get("message") or problem.text or "").strip() or problem.tag
        found.append((name, text.splitlines()[0][:MESSAGE]))
    return found


def summary(report: Path) -> str:
    """The Markdown of the job summary for `report`."""
    if not report.is_file():
        return f"No test report `{report.name}`: the run ended before pytest wrote it.\n"
    found = failures(report)
    if not found:
        return f"No failed test in `{report.name}`; the step failed for another reason.\n"
    lines = [f"### {len(found)} failed in `{report.name}`", ""]
    lines += [f"- `{name}`: {text}" for name, text in found[:LIMIT]]
    if len(found) > LIMIT:
        lines.append(f"- and {len(found) - LIMIT} more")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    for name in args:
        sys.stdout.write(summary(Path(name)))
    return 0 if args else 2


if __name__ == "__main__":
    raise SystemExit(main())
