"""The text of the pull request of a measuring run (ADR-2852), from a template: nobody and no model writes a word of it.

It follows the pull request rules of the repositories: the two summaries, `## Production impact` and `## Depends on`
stay visible, everything else is in `<details>`. It names rows and values of the repository's own lists alone, never a
device, a host, a person or a task.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from agent_hub.measuring import rules

MAX_ROWS = 50
"""The most rows of one table; the number of the others stands below it. GitHub takes a text of 65,536 characters."""
MAX_NAME = 160
WHY = {
    rules.NO_DEVICE: f"no device had room within {rules.NO_ROOM // timedelta(hours=1)} hours",
    rules.TOO_LATE: f"not measured within {rules.MEASURED_WITHIN // timedelta(hours=1)} hours after the start",
}
"""What the text says of a row whose VM the hub no longer waited for, by the reason of the job that measures it."""
WHY_ENTER = {
    **WHY,
    rules.TOO_LATE: f"not entered within {rules.ENTERED_WITHIN // timedelta(hours=1)} hours after the start",
}
"""The same for a row that was measured, by the reason of the job that enters it."""
UNREADABLE = "a line of develop with this name in it, or the header of its list, cannot be read and needs repair"
"""What the text says of a row such a line or header holds back (`agent_hub.measuring.rows`)."""
GONE = "the row is no longer in the list on develop"
"""What the text says of a row that left its list while the run went on (`agent_hub.measuring.rows`)."""
MOVED = "the lists of develop changed since the hub read them, so its ignore may have ended: the next run enters it"
"""What the text says of a row whose new line has an ignore the hub cannot hold against develop's files of now."""


@dataclass(frozen=True)
class Row:
    """A row of the run. `value` is what the text shows of it: the duration of an endpoint, why the hub ended the wait
    for its VM (`WHY`, `WHY_ENTER`) or entered no line (`UNREADABLE`, `GONE`, `MOVED`), else nothing."""

    entry: str
    value: str = ""


@dataclass(frozen=True)
class Facts:
    head: str
    started_at: datetime
    ended_at: datetime
    green: int
    red: Sequence[Row]
    fast: int
    slow: Sequence[Row]
    worse: Sequence[Row]
    """In order before this run, and not any more."""
    unfinished: Sequence[Row]
    kept: Sequence[Row]
    """Over its maximum in production or in the volume scenes and not slower in the test VM: the slow value stays. The
    hub does not know which of the two it is, so the text names neither."""
    earlier: int
    """The rows of earlier runs of the same pull request that this run did not renew."""


def title(head: str, night: bool, day: datetime) -> str:
    kind = "Nightly measuring run" if night else "Measuring run"
    return f"{head[:8]} - {kind} of develop of {day:%Y-%m-%d}"


def message(head: str) -> str:
    return f"Enter the results of the measuring run of {head[:8]}."


def _name(entry: str) -> str:
    """A name as code in a cell: no character of it ends the cell, the code or the line."""
    short = entry if len(entry) <= MAX_NAME else entry[: MAX_NAME - 1] + "…"
    return "`" + " ".join(short.replace("`", "'").replace("|", "/").split()) + "`"


def _table(heading: str, why: str, rows: Sequence[Row], column: str = "Measured") -> Iterable[str]:
    if not rows:
        return
    yield f"\n**{heading}: {len(rows)}**\n\n{why}\n"
    valued = any(row.value for row in rows)
    yield f"| Row | {column} |\n| --- | --- |" if valued else "| Row |\n| --- |"
    for row in rows[:MAX_ROWS]:
        yield f"| {_name(row.entry)} | {row.value} |" if valued else f"| {_name(row.entry)} |"
    if len(rows) > MAX_ROWS:
        yield f"\nand {len(rows) - MAX_ROWS} more."


def body(facts: Facts, newer: Sequence[str]) -> str:
    """The text; `newer` are the rows renewed on develop while the run went on."""
    tests, endpoints = facts.green + len(facts.red), facts.fast + len(facts.slow)
    red, slow, unfinished = len(facts.red), len(facts.slow), len(facts.unfinished)
    parts = [
        "EN:",
        f"The platform ran {tests} heavy test runs and measured {endpoints} endpoints or pages of develop"
        " and enters the results.",
        f"{red} test runs are red, {slow} values are over their maximum and {unfinished} rows were not finished.",
        "",
        "DE:",
        f"Die Plattform hat {tests} schwere Testläufe von develop ausgeführt und {endpoints} Endpunkte oder Seiten"
        " gemessen und trägt die Ergebnisse ein.",
        f"{red} Testläufe sind rot, {slow} Werte liegen über ihrem Höchstwert und {unfinished} Zeilen wurden nicht"
        " fertig.",
        "",
        "## Production impact",
        "",
        "- Running processes: none, only lists of results change.",
        "- Customers and partners: none, no code and no page changes.",
        "- Data changes: none, no stored data is touched.",
        "- Deploy concerns: none, nothing of it is deployed.",
        "- Who has to act after the merge: nobody, a red row is repaired in a pull request of its own.",
        "",
        "## Depends on",
        "",
        "- Companion PRs: none, the run needs no other change.",
        "- PRs touching the same files or functions: each one that renews a row; a newer row of develop stays.",
        "- Merge order: none, it can be merged at any time.",
        "",
        "<details>",
        "<summary>Details</summary>",
        "",
        f"- Measured commit: {facts.head}",
        f"- Start: {facts.started_at:%Y-%m-%d %H:%M} UTC, end: {facts.ended_at:%Y-%m-%d %H:%M} UTC",
        f"- Test runs: {facts.green} green, {red} red",
        f"- Endpoints and pages: {facts.fast} within their maximum, {slow} over it",
        f"- Not finished: {unfinished}",
        f"- Rows of earlier runs in this pull request that this run did not renew: {facts.earlier}",
        *_table("From good to bad", "In order before this run, and not any more.", facts.worse),
        *_table("Red test runs", "Entered as red; the run repairs and repeats nothing.", facts.red),
        *_table("Over the maximum", "Entered as measured.", facts.slow),
        *_table(
            "Slow value kept",
            "The list holds a value over the maximum of production or of the volume scenes, or a row nobody measured"
            " takes one of production back, and the test VM was not slower: the value and its ignore stay.",
            facts.kept,
        ),
        *_table(
            "Not finished",
            "The platform gave no result or could not enter it: this run changes nothing of the row.",
            facts.unfinished,
            "Why",
        ),
        *_table(
            "Newer on develop",
            "Renewed on develop while the run went on: the row of develop stays.",
            [Row(entry) for entry in newer],
        ),
        "",
        "</details>",
    ]
    return "\n".join(parts) + "\n"
