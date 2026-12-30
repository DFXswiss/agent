"""The text of the pull request of a measuring run (`agent_hub.measuring.text`) by the rules of CONTRIBUTING.md."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from agent_hub.automerge.rules.text import pull_request, repo_rule
from agent_hub.measuring import rules, text
from agent_hub.measuring.text import Facts, Row

ROOT = Path(__file__).resolve().parents[4]
HEAD = "0123456789abcdef0123456789abcdef01234567"
START, END = datetime(2026, 12, 27, 1, 0, tzinfo=UTC), datetime(2026, 12, 27, 5, 30, tzinfo=UTC)
NONE: Sequence[Row] = ()
EMPTY = Facts(HEAD, START, END, 0, NONE, 0, NONE, NONE, NONE, NONE, 0)
TITLE = text.title(HEAD, True, START)


def broken(body: str) -> list[str]:
    rule = repo_rule((ROOT / "CONTRIBUTING.md").read_text("utf-8"), "here")
    assert rule is not None
    return [one.text for one in pull_request(TITLE, body, rule, markdown_only=False, release=False)]


def test_the_title_names_the_measured_commit_and_the_night() -> None:
    assert text.title(HEAD, True, START) == "01234567 - Nightly measuring run of develop of 2026-12-27"
    assert text.title(HEAD, False, START) == "01234567 - Measuring run of develop of 2026-12-27"
    assert text.message(HEAD) == "Enter the results of the measuring run of 01234567."


def test_an_empty_and_a_full_text_follow_the_pull_request_rules() -> None:
    many = [Row(f"GET /v1/{number}", "620.0 ms") for number in range(3000)]
    full = Facts(HEAD, START, END, 5, many, 6, many, many, many, many, 9)
    for facts, newer in ((EMPTY, []), (full, [row.entry for row in many])):
        body = text.body(facts, newer)
        assert broken(body) == []
        assert len(body) < 65_536


def test_the_longest_names_fit_what_github_takes() -> None:
    wide = [Row("ü|`" * 340, "620.0 ms")] * 1000
    body = text.body(Facts(HEAD, START, END, 5, wide, 6, wide, wide, wide, wide, 9), [row.entry for row in wide])
    assert broken(body) == []
    assert len(body) < 65_536


def test_every_kind_of_row_is_counted_and_named_under_its_heading() -> None:
    facts = replace(
        EMPTY,
        green=3,
        red=[Row("hub/tasks")],
        fast=4,
        slow=[Row("GET /slow", "630.0 ms")],
        worse=[Row("hub/tasks"), Row("GET /slow", "630.0 ms")],
        unfinished=[Row("hub/pulls"), Row("hub/wide", text.WHY[rules.NO_DEVICE])],
        kept=[Row("GET /device", "production 664.0 ms, test VM 12.0 ms")],
        earlier=2,
    )
    body = text.body(facts, ["GET /newer"])
    headings = re.findall(r"^\*\*(.+)\*\*$", body, re.MULTILINE)
    assert headings == [
        "From good to bad: 2",
        "Red test runs: 1",
        "Over the maximum: 1",
        "Production value kept: 1",
        "Not finished: 2",
        "Newer on develop: 1",
    ]
    for line in (
        f"- Measured commit: {HEAD}",
        "- Start: 2026-12-27 01:00 UTC, end: 2026-12-27 05:30 UTC",
        "- Test runs: 3 green, 1 red",
        "- Endpoints and pages: 4 within their maximum, 1 over it",
        "- Not finished: 2",
        "| Row | Why |",
        "| `hub/pulls` |  |",
        "| `hub/wide` | no device had room within 12 hours |",
        "| `GET /device` | production 664.0 ms, test VM 12.0 ms |",
        "| `GET /slow` | 630.0 ms |",
        "| `GET /newer` |",
    ):
        assert line in body.split("\n")


def test_a_name_never_leaves_its_cell() -> None:
    body = text.body(replace(EMPTY, red=[Row("a|b`c\n</details>")]), [])
    assert "| `a/b'c </details>` |" in body.split("\n")
    assert broken(body) == []
