"""Judges the list of test results: every row is green and not older than 72 hours, or validly ignored.

    python3 scripts/results_check.py <list> <now>

The list is `test,last_run,result,ignored_until`, times in UTC. Exit code 0: nothing holds; 1: a row holds, one line
each; 2: the list is out of its form.
"""

from __future__ import annotations

import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path

FIELDS = ["test", "last_run", "result", "ignored_until"]
MAX_AGE = timedelta(hours=72)


class BadList(Exception):
    """The list is out of its form."""


def rows(text: str) -> list[dict[str, str]]:
    lines = [line for line in text.splitlines() if line.strip()]
    found = list(csv.reader(lines))
    if not found or found[0] != FIELDS:
        raise BadList("the head is not " + ",".join(FIELDS))
    for number, row in enumerate(found[1:], 1):
        if len(row) != len(FIELDS):
            raise BadList(f"row {number} has {len(row)} fields")
    return [dict(zip(FIELDS, row, strict=True)) for row in found[1:]]


def holding(row: dict[str, str], now: datetime) -> str | None:
    """Why the row holds the release; None when it does not."""
    if row["ignored_until"] and datetime.fromisoformat(row["ignored_until"]) > now:
        return None
    if not row["last_run"]:
        return "never ran"
    if row["result"] != "passed":
        return "red"
    return "older than 72 hours" if now - datetime.fromisoformat(row["last_run"]) > MAX_AGE else None


def judge(text: str, now: datetime) -> tuple[int, list[str]]:
    """The exit code and the lines for the reader; the last line counts the rows."""
    try:
        found = rows(text)
    except BadList as error:
        return 2, [f"not judged: {error}"]
    held = [(row["test"], why) for row in found if (why := holding(row, now)) is not None]
    lines = [f"{test}: {why}" for test, why in held]
    return (1 if held else 0), [*lines, f"{len(found)} rows, {len(held)} hold the release"]


if __name__ == "__main__":
    code, output = judge(Path(sys.argv[1]).read_text(encoding="utf-8"), datetime.fromisoformat(sys.argv[2]))
    print("\n".join(output))
    raise SystemExit(code)
