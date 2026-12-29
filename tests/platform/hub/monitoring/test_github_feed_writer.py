"""U-HUB-webhooks: the feed `hub.github_delivery` has one writer, `agent_hub.webhooks.store.RECORD`, which moves its
hook's kept figures (`hub.github_hook_delivered`: deliveries and newest delivery, read by the operator's list,
V-PR2114 of `docs/platform/hub-call-inventory/V-PR2114.md`) in the same statement. A second statement that inserts into
the feed would leave those figures behind for good, so it fails here until it moves them in its own statement as well.

A net, not a proof: it reads the string constants of each statement of every module of `agent_hub` (an assignment, a
return or an expression, with its f-strings and concatenations) and finds `INSERT INTO hub.github_delivery` of exactly
that table, not of `github_delivery_raw`, `github_delivery_count` or another table whose name begins alike.

The feed's read, `GET /v1/device/github-events`, answers in one statement of its own, with the answer develop's five
statements gave (`test_the_feed_answers_in_one_statement`, on two pages of the feed and one read per position). Its
response time at production's volume is measured by `test_github_events_feed_timing.py`, whose scene and reads it
uses."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.webhooks import store
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_github_events_feed_timing import feed_scene, reads

ROOT = Path(__file__).resolve().parents[4] / "src" / "agent_hub"
WRITER = "webhooks/store.py:RECORD"
"""The feed's one writer: the module and the name of the statement's constant."""
FEED_INSERT = re.compile(r"\bINSERT\s+INTO\s+hub\.github_delivery\b", re.IGNORECASE)
"""An insert into the feed itself: `\\b` after the name rules out `github_delivery_raw` and its kin."""


def _own_parts(node: ast.stmt) -> list[ast.AST]:
    """The expressions of a statement itself, without the statements of its body."""
    parts: list[ast.AST] = []
    for _, value in ast.iter_fields(node):
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, ast.AST) and not isinstance(item, ast.stmt):
                parts.append(item)
    return parts


def _strings(node: ast.stmt) -> str:
    return " ".join(
        item.value
        for part in _own_parts(node)
        for item in ast.walk(part)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    )


def _label(module: str, node: ast.stmt) -> str:
    """`module:NAME` for an assignment to one name, else `module:line`."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return f"{module}:{node.targets[0].id}"
    return f"{module}:{node.lineno}"


def feed_writers(root: Path = ROOT) -> list[str]:
    """Every statement below `root` whose strings insert into `hub.github_delivery`, as `_label` names it."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        module = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.stmt) and FEED_INSERT.search(_strings(node)):
                found.append(_label(module, node))
    return sorted(set(found))


def test_the_feed_has_one_writer_which_moves_the_kept_figures() -> None:
    assert feed_writers() == [WRITER], (
        "hub.github_delivery has one writer, store.RECORD, which moves its hook's kept figures"
        " (hub.github_hook_delivered) in the same statement; a second writer must move them in its own statement as"
        " well, and then be named here"
    )


def test_the_scan_finds_every_insert_into_the_feed_and_no_other_table(tmp_path: Path) -> None:
    (tmp_path / "late.py").write_text(
        'A = "INSERT INTO hub.github_delivery (seq, delivery_id) VALUES (%s, %s)"\n'
        'B = "INSERT INTO hub.github_delivery_raw (seq) VALUES (%s)"\n'
        'C = "insert into  hub.github_delivery(seq) SELECT 1"\n'
        'D = "INSERT INTO hub.github_delivery_count (day) VALUES (%s)"\n'
        "def f(c):\n"
        '    return c.execute(f"INSERT INTO hub.github_delivery (seq) VALUES ({1})")\n'
        "def g(c):\n"
        '    with c.execute("WITH x AS (SELECT 1) INSERT INTO hub.github_delivery SELECT * FROM x"):\n'
        '        c.execute("INSERT INTO hub.github_delivery_relay (id) VALUES (1)")\n',
        encoding="utf-8",
    )
    assert feed_writers(tmp_path) == ["late.py:6", "late.py:8", "late.py:A", "late.py:C"]


def test_the_feed_answers_in_one_statement(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    newest = feed_scene(watch, owner, 2 * store.FEED_LIMIT)
    reads(watch, monkeypatch, newest, rounds=1, warm=1, calls=1)
