"""The row lock of a task and a session (`agent_hub.sessions.taskstate.ROW_LOCK`, the deadlocks of 2026-12-17): every
writer locks these rows `FOR NO KEY UPDATE`, never `FOR UPDATE`, so an insert that names the row - whose foreign key
holds it `FOR KEY SHARE` until its commit and which then waits for the global audit lock - never waits for a writer
that holds the audit lock, and that writer never waits for it. The one exception is a write of a task's `rank`, a key:
a board move and `PUT /v1/tasks/{task}/fields` with `rank` take `FOR UPDATE` of the moved task and of a spread's
neighbours (`KEY_WRITES`, `taskstate.KEY_LOCK`), as their update would anyway - without waiting, under the audit lock.

The order of the audit lock and the task rows (`taskstate`, module docstring; the deadlocks of 2026-12-22 to
2026-12-24): the audit lock first, then the rows, so no writer waits for the audit lock while it holds a task's row -
on a real PostgreSQL with the production cycle, and in the source for every lock and every plain update of a task's or
a session's row (`LockOrder`, `AFTER_AUDIT_LOCK`).

The rule twice: in the source (no other statement of the hub takes `FOR UPDATE` of `hub.task` or `hub.session`), and
on a real PostgreSQL (a writer's lock and the updates the writers make leave a foreign key's share free, and still
exclude the next writer; no writer but those of `rank` updates a column a foreign key could reference). The source
cannot show an update that upgrades a held lock by changing a key: `boards/test_lock_order.py` races the single move."""

from __future__ import annotations

import ast
import functools
import io
import re
import time
import tokenize
import traceback
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditHeld, try_audit_lock
from agent_hub.sessions import taskstate
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops

SOURCE = Path(__file__).resolve().parents[4] / "src" / "agent_hub"
GUARDED = frozenset({"task", "session", "device"})
"""The tables whose rows no statement locks `FOR UPDATE`: an insert that names such a row holds its `FOR KEY SHARE` and
then waits for the audit lock, so a writer that took `FOR UPDATE` before the audit lock closed a cycle with it (a
device's row: `platform.pause.DEVICE_ROW_LOCK`, Review 2 of #2562, finding 3)."""
EXEMPT: frozenset[str] = frozenset()
"""Files the scan leaves out: none (each deliberate lock is one entry of `KEY_WRITES`)."""
KEY_WRITES: dict[tuple[str, str], str] = {
    ("sessions/taskstate.py", 'KEY_LOCK = "FOR UPDATE"'): (
        "the lock of a write of a task's `rank` (`PUT /v1/tasks/{task}/fields`, `lock_task(..., key=True)`; a move of"
        " many and a spread's neighbours, `boards/ranks.py`), taken first because the update takes it anyway, after the"
        " audit lock and without waiting (`taskstate.KEY_ROWS`, boards/test_lock_order.py)"
    ),
}
"""The `FOR UPDATE` of a task the hub takes on purpose, each with why: a writer that changes a key (`rank`). Its uses
name `taskstate.KEY_ROWS`, after the audit lock (`LockOrder`)."""
_SUFFIX = 'suffix = " FOR UPDATE" if lock else ""'
SEEN: dict[tuple[str, str], str] = {
    ("auth/passkeys_manage.py", _SUFFIX): "passkey",
    # ADR-1433: a person's merge order, read again locked before it ends (`read` is a local statement)
    (
        "automerge/orders.py",
        'row = cast(tuple[Any, ...], connection.execute(f"{read} FOR UPDATE", (order_id, wg)).fetchone())'
        "  # never deleted",
    ): "auto_merge_order",
    # PULLS-LINK-STATES: the rows of links (`linkstates._LOCK`, its table named at run time): `pr_link`, then
    # `pr_link_pull` and `pr_link_watch` (`linkstates._still_ended`), never a task's or a session's
    ("contexts/linkstates.py", "' ORDER BY x.wg_id, x.epoch, x.tag COLLATE \"C\" FOR UPDATE OF x SKIP LOCKED'"): (
        "pr_link"
    ),
    # ADR-849: a deploy target's row lock for the appends of its mailbox (`load(..., lock=True)`)
    ("deploy/targets.py", _SUFFIX): "deploy_target",
    # ADR-1660: a live merge manager, read again locked before it ends (`found` is a local statement)
    ("merging/managers.py", 'row = connection.execute(found + " FOR UPDATE", (manager_id, org)).fetchone()'): (
        "merge_manager"
    ),
    ("boards/store.py", 'held = _row(connection, board, " FOR UPDATE")'): "board",
    ("boards/store.py", 'stored = {row[0]: row for row in _columns(connection, board, " FOR UPDATE")}'): "board_column",
    # ADR-418: the organization's KAS login and `kas` record (`orgkas.stored(..., lock=True)`); `_STORED`, a constant
    # of its module, reads `hub.credential` alone
    ("credentials/orgkas.py", _SUFFIX): "credential",
    ("credentials/records.py", _SUFFIX): "credential",
    (
        "macbooking/store.py",
        'return _booking(connection.execute(query + (" FOR UPDATE" if lock else ""), (wg_id,)).fetchone())',
    ): "mac_booking",
    ("model_credentials/store.py", _SUFFIX): "central_credential",
    ("orgs/logs.py", 'suffix = " FOR UPDATE" if lock else " FOR SHARE" if share else ""'): "org",
    # ADR-096 section 5: the organizations a step of `support.tell_people` tells together (`org_rows`)
    ("orgs/logs.py", 'suffix = " FOR UPDATE SKIP LOCKED" if lock_free else ""'): "org",
    ("requests/store.py", _SUFFIX): "device_request",
    ("vault/store.py", _SUFFIX): "vault_item",
    (
        "workflows/store.py",
        'stored_statuses = {row[0]: row for row in _statuses(connection, workflow, " FOR UPDATE")}',
    ): "workflow_status",
    (
        "workflows/store.py",
        'stored_transitions = {row[0]: row for row in _transitions(connection, workflow, " FOR UPDATE")}',
    ): "workflow_transition",
    ("workflows/store.py", 'before = topic_workflow(connection, org, topic, " FOR UPDATE")'): "topic_workflow",
    ("workitems/store.py", 'rows = _topic_rows(connection, org, topic, " FOR UPDATE")'): "topic_type",
    ("workplan/store.py", 'held = find(connection, sprint, " FOR UPDATE")'): "sprint",
    ("workplan/store.py", 'held = of_org(connection, org, sprint, " FOR UPDATE")'): "sprint",
    ("workplan/store.py", 'target = find(connection, to, " FOR UPDATE")'): "sprint",
}
"""Lock clauses whose table the scan cannot see in their statement - a lock passed to a helper or put after a table
named at run time - each with the table the helper reads; any other clause without a table fails the scan, so a new
form is looked at once."""
STRENGTHS: dict[tuple[str, str], str] = {
    ("contexts/watch.py", 'f"SELECT 1 FROM hub.task WHERE id = %s FOR {strength} SKIP LOCKED", (task_id,)'): (
        "`NO KEY UPDATE` or `KEY SHARE` by the flag `write` (`test_the_watch_tries_only_the_weak_locks`)"
    ),
    ("stream/presence.py", 'row = connection.execute(f"{_DEVICE} FOR {lock} OF d", (device_id,)).fetchone()'): (
        "a row of `hub.device` (`OF d`)"
    ),
}
"""Lock clauses whose strength is given at run time (`FOR {...}`), each with why it is never `FOR UPDATE` of a task or a
session; any other such clause fails the scan."""
_STRENGTH = re.compile(r"\bFOR \{\w+\}")
_LOCK = re.compile(r"\bFOR UPDATE\b")
_OF = re.compile(r"(?:\s|\x01|FOR|NO|KEY|UPDATE|SHARE)*\bOF\b((?:\s*\w+)?(?:\s*,\s*\w*)*)")
"""The `OF` list of a lock clause, from the clause on (`\\x01`: `GAP`)."""
_TABLE = re.compile(r"\bhub\.(\w+)(?:\s+(?:AS\s+)?([a-z_]\w*))?")
"""A table and its alias: the hub writes the words of SQL in capitals and an alias in small letters."""
_CODE = re.compile(r"^\s*(?:f?[\"']|\+ |[A-Za-z_]\w* \+ f?\"|.*\bexecute\(|.*= f?\"|.*\(f?\")")
"""A line that continues an SQL text upwards (a string literal, a concatenation, also one that starts with a constant
as in `_KEPT + "..."`, the call that starts it)."""


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


GAP = "\1"
"""What stands in an SQL text where the source does not show it: a local name, an imported constant, a call."""
_PLACE = re.compile(r"(?<!')\{\w*\}(?!')")
"""A place `str.format` fills (`{}`, `{table}`), not the empty JSON `'{}'`."""
_FILLED = re.compile(r"((?<!DISTINCT )\b(?:FROM|JOIN|OF)\s+\(?\s*|\bhub\.)%s")
"""A name the `%` operator fills: a value of a statement (`%s`) never stands there."""
_HERE = "\2"
"""The place of the lock clause while its statement is read."""


def _text(node: ast.AST, constants: dict[str, str]) -> str | None:
    """The SQL text of a constant's value: a string, an f-string, a sum, a constant; `GAP` for a part the module does
    not show, None for a value without any text."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _PLACE.sub(GAP, node.value)
    if isinstance(node, ast.JoinedStr):
        parts = [_text(part, constants) for part in node.values]
        return "".join(GAP if part is None else part for part in parts)
    if isinstance(node, ast.FormattedValue):
        return _text(node.value, constants)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left, constants), _text(node.right, constants)
        if left is None and right is None:
            return None
        return (GAP if left is None else left) + (GAP if right is None else right)
    return constants.get(node.id) if isinstance(node, ast.Name) else None


def _module(source: str) -> tuple[dict[str, str], set[int]]:
    """The module's string constants by name (their SQL text) and the lines of its docstrings (prose, never SQL)."""
    tree = ast.parse(source)
    constants: dict[str, str] = {}
    for statement in tree.body:
        target = statement.targets[0] if isinstance(statement, ast.Assign) and len(statement.targets) == 1 else None
        if isinstance(statement, ast.AnnAssign):
            target = statement.target
        value = getattr(statement, "value", None)
        if isinstance(target, ast.Name) and value is not None and (text := _text(value, constants)) is not None:
            constants[target.id] = text
    prose: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            prose.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return constants, prose


def _brace(code: str, at: int) -> int:
    """The end of the braces that open at `at` in a string literal, or -1 when they do not close."""
    depth, quote = 0, ""
    for place in range(at, len(code)):
        char = code[place]
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char in "{}":
            depth += 1 if char == "{" else -1
            if depth == 0:
                return place
    return -1


def _literal(code: str, at: int, quote: str, constants: dict[str, str], *, plain: bool) -> tuple[str, int]:
    """The SQL text of the string literal whose content starts at `at`, and the place after its closing quote. In a
    `plain` one, no f-string, `{name}` is filled by `str.format` and never names a constant of the module."""
    found: list[str] = []
    while at < len(code) and not code.startswith(quote, at):
        if code[at] == "\\":
            found.append(" ")
            at += 2
        elif code.startswith(("{{", "}}"), at):
            found.append(code[at])
            at += 2
        elif code[at] == "{" and (end := _brace(code, at)) > 0:
            filled = plain and (code[at + 1].isidentifier() or _PLACE.match(code, at))
            found.append(GAP if filled else _sql(code[at + 1 : end], constants))
            at = end + 1
        else:
            found.append(code[at])
            at += 1
    return "".join(found), at + len(quote)


def _sql(code: str, constants: dict[str, str]) -> str:
    """The SQL text of lines of Python: their string literals and the module constants they name, each in its place,
    and `GAP` for every other name. Python's own parentheses and comments are left out."""
    found: list[str] = []
    at, plain = 0, True
    while at < len(code):
        char = code[at]
        word = re.compile(r"[A-Za-z_]\w*").match(code, at)
        if char == "#":
            at = code.find("\n", at) if "\n" in code[at:] else len(code)
        elif char in "\"'":
            quote = char * 3 if code.startswith(char * 3, at) else char
            text, at = _literal(code, at + len(quote), quote, constants, plain=plain)
            found.append(text)
            plain = True
        elif word:
            at = word.end()
            if word[0].lower() in ("f", "r", "fr", "rf") and code.startswith(('"', "'"), at):
                plain = "f" not in word[0].lower()
            else:
                found.append(constants.get(word[0], GAP))
        else:
            found.append(char if char == _HERE else "" if char in "+(\t " else " ")
            at += 1
    return "".join(found)


@functools.cache
def _opened(source: str) -> dict[int, int]:
    """The lines (from 0) that start inside a string literal of several lines, each with the line that opens it."""
    opened: dict[int, int] = {}
    starts: list[int] = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind = tokenize.tok_name[token.type]
        first, last = token.start[0] - 1, token.end[0] - 1
        if kind == "FSTRING_START":
            starts.append(first)
        elif kind == "FSTRING_END":
            first = starts.pop()
        if kind in ("STRING", "FSTRING_END"):
            opened |= dict.fromkeys(range(first + 1, last + 1), first)
    return opened


def _statement(lines: list[str], index: int, column: int, constants: dict[str, str]) -> tuple[str, str]:
    """The SQL text before a lock clause and from it on: the lines from the one that starts the statement, or opens the
    string literal the clause stands in, to the clause's line, and ten more, for an `OF` list may go on there."""
    start = _opened("\n".join(lines)).get(index, index)
    while start > 0 and index - start < 15 and _CODE.match(lines[start - 1]) and "execute(" not in lines[start]:
        start -= 1
    line = lines[index][:column] + _HERE + lines[index][column:]
    code = "\n".join([*lines[start:index], line, *lines[index + 1 : index + 11]])
    before, _here, after = _FILLED.sub(rf"\1{GAP}", _sql(code, constants)).partition(_HERE)
    return before, after


_GROUP = re.compile(r"\([^()]*\)")
_CLAUSE = re.compile(
    r"(?<!DISTINCT )\b(SELECT|FROM|JOIN|WHERE|GROUP|ORDER|HAVING|WINDOW|LIMIT|OFFSET|SET|VALUES|RETURNING)\b"
)
"""The words that start a clause of a statement; `IS DISTINCT FROM` starts none."""
_DERIVED = re.compile(r"\0(\d+)\0(?:\s*(?:AS\s+)?([a-z_]\w*))?")
"""A derived table `_locked` has read, by its number, and its alias."""
UNKNOWN = "?"
"""The table of a lock clause the scan cannot resolve (no table before it, or an `OF` name it does not find)."""
HIDDEN = "(?)"
"""The table of a lock clause that names one the source does not show: a derived table of a local text, an `OF` whose
name is given at run time. Both scans fail for it."""


def _in_from(before: str) -> bool:
    """Whether a parenthesis after the text `before` stands in the list of a `FROM`: after `FROM`, `JOIN`, `LATERAL` or
    a comma of that list. A clause the text does not show counts as `FROM`, so no lock is missed; a join word from a
    local variable is not seen."""
    text = " ".join(before.split())
    while (shorter := _GROUP.sub("", text)) != text:
        text = shorter
    clauses = list(_CLAUSE.finditer(text))
    clause, rest = (clauses[-1][1], text[clauses[-1].end() :]) if clauses else ("FROM", text)
    rest = rest.strip().removesuffix("LATERAL").rstrip()
    return clause in ("FROM", "JOIN") and (not rest or rest.endswith(","))


def _behind(inner: str, derived: list[set[str]]) -> set[str]:
    """The tables behind a derived table, read from the text in its parentheses, and `HIDDEN` when a part of it is not
    shown: that part may name one more."""
    if inner.strip().startswith("VALUES"):
        return set()
    tables = set[str]().union(*_sources(inner, derived).values())
    hidden = GAP in inner or (not tables and re.search(r"\bFROM\b", inner))
    return tables | {HIDDEN} if hidden else tables


def _sources(text: str, derived: list[set[str]]) -> dict[str, set[str]]:
    """The tables behind each name of one level of a statement: its tables, their aliases and its derived tables. A name
    that stands there twice has the tables of both."""
    names: dict[str, set[str]] = {}
    for table, alias in _TABLE.findall(text):
        names.setdefault(table, set()).add(table)
        if alias:
            names.setdefault(alias, set()).add(table)
    for number, alias in _DERIVED.findall(text):
        names.setdefault(alias or number, set()).update(derived[int(number)])
    return names


def _locked(before: str, after: str) -> set[str]:
    """The tables a lock clause locks, read from the SQL text before it and from it on (`_statement`): those of its `OF`
    list, else every table there; `UNKNOWN` or `HIDDEN` for what it cannot resolve. `FOR UPDATE` locks the rows of the
    statement's own `FROM`, also those of a derived table there (`FROM (SELECT ...) t`, at any depth). Every other
    closed parenthesis is left out (`EXISTS (SELECT ...)`, `= (SELECT ...)`, a scalar one, a `WITH`). A view counts as
    its own name: the hub has none on a table of `GUARDED` (`test_no_view_hides_a_guarded_table`)."""
    levels, kept = [""], [False]
    derived: list[set[str]] = []
    for part in re.split(r"([()])", before):
        if part == "(":
            nested = kept[-1] and not levels[-1].strip()  # `FROM ((SELECT ...) t JOIN ...)`
            kept.append(nested or _in_from(levels[-1]))
            levels.append("")
        elif part == ")" and len(levels) > 1:
            inner = levels.pop()
            levels[-1] += " "
            if kept.pop():
                derived.append(_behind(inner, derived))
                levels[-1] += f"\0{len(derived) - 1}\0 "
        else:
            levels[-1] += part
    scopes = [_sources(level, derived) for level in reversed(levels)]  # the lock's own level first
    of = _OF.match(after)
    if of is None:
        return set[str]().union(*(tables for names in scopes for tables in names.values())) or {UNKNOWN}
    locked: set[str] = set()
    for name in (name.strip() for name in of[1].split(",")):
        nearest = next((names[name] for names in scopes if name in names), None)
        locked |= (nearest or {UNKNOWN}) if name else {HIDDEN}
    return locked


def offenders(
    root: Path = SOURCE, exempt: frozenset[str] = EXEMPT, keys: dict[tuple[str, str], str] | None = None
) -> list[str]:
    """Every `file:line` of the hub's code (but `exempt`) whose statement locks a row of `GUARDED` `FOR UPDATE`, or
    whose locked table the scan cannot tell (not listed in `SEEN`). Every code line counts, not docstrings and
    comments; module constants a statement names are read as their SQL (`_TASK + " FOR UPDATE"`).

    Both scans read source text and are no parser of SQL. They pass silently: a join word or a table given at run time
    beside a known table in the statement's own `FROM`, without `OF`; a name the `%` operator fills anywhere but after
    `FROM`, `JOIN`, `OF` or `hub.`; a part given at run time right behind an `OF` list (`OF c{more}`); and a `FOR
    UPDATE` split over two literals or lines."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        name = path.relative_to(root).as_posix()
        if name in exempt:
            continue
        source = path.read_text(encoding="utf-8")
        if "FOR UPDATE" not in source:
            continue
        constants, prose = _module(source)
        lines = source.splitlines()
        for index, line in enumerate(lines):
            stripped = line.strip()
            if index + 1 in prose or stripped.startswith("#"):
                continue
            code = line.split("  # ")[0]
            if (name, stripped) in (KEY_WRITES if keys is None else keys):
                continue
            if _STRENGTH.search(code) and (name, stripped) not in STRENGTHS:
                found.append(f"{name}:{index + 1}")
            for clause in _LOCK.finditer(code):
                tables = _locked(*_statement(lines, index, clause.start(), constants))
                if (name, stripped) in SEEN:
                    tables = {SEEN[(name, stripped)]}
                if tables & (GUARDED | {UNKNOWN, HIDDEN}):
                    found.append(f"{name}:{index + 1}")
    return found


def test_no_statement_locks_a_task_or_a_session_for_update() -> None:
    from agent_hub.platform.pause import DEVICE_ROW_LOCK  # noqa: PLC0415

    assert taskstate.ROW_LOCK == "FOR NO KEY UPDATE"
    assert taskstate.KEY_LOCK == "FOR UPDATE"
    assert DEVICE_ROW_LOCK == "FOR NO KEY UPDATE"
    assert offenders() == []
    seen = offenders(keys={})  # the scan sees every deliberate lock of `KEY_WRITES`, one per entry
    assert len(seen) == len(KEY_WRITES)
    assert {entry.split(":")[0] for entry in seen} == {name for name, _line in KEY_WRITES}


def test_no_view_hides_a_guarded_table() -> None:
    """The scans read a view as its own name, so none may read a table of `GUARDED`: the hub's only one reads the counts
    of the audit log. A new one is looked at here."""
    migrations = "\n".join(path.read_text(encoding="utf-8") for path in sorted((SOURCE / "db").rglob("*.sql")))
    views = re.findall(r"^\s*CREATE\s+(?:[A-Z]+\s+){0,3}VIEW\s+(?:IF NOT EXISTS\s+)?(\S+)", migrations, re.I | re.M)
    assert views == ["hub.audit_count"]


def test_the_scan_finds_the_locks_it_guards_against(tmp_path: Path) -> None:
    """The scan itself: it names a `FOR UPDATE` of a task or a session in each form the hub writes, and none of the
    weaker locks or of another table."""
    (tmp_path / "bad.py").write_text(
        '_TASK = "SELECT id, state FROM hub.task WHERE id = %s"\n'
        "def a(c):\n"
        '    c.execute("SELECT id FROM hub.task WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (x,))\n'
        "    c.execute(\n"
        '        "SELECT s.id FROM hub.session s JOIN hub.task t ON t.id = s.task_id"\n'
        '        " WHERE s.id = %s FOR UPDATE OF s SKIP LOCKED",\n'
        "    )\n"
        '    c.execute("SELECT 1 FROM hub.dfx_key_cost c JOIN hub.session s ON s.id = c.session_id FOR UPDATE")\n'
        '    task = c.execute(_TASK + " FOR UPDATE SKIP LOCKED", (x,)).fetchone()\n'
        '    rows = helper(c, x, " FOR UPDATE")\n'
        '    c.execute(f"SELECT 1 FROM {table} q WHERE q.id = %s FOR UPDATE OF q", (x,))\n'
        '    c.execute(f"SELECT 1 FROM hub.task WHERE id = %s FOR {mode} SKIP LOCKED", (x,))\n'
        '    read = "SELECT 1 FROM hub.merge_freeze WHERE org_id = %s"\n'
        '    c.execute(f"{read} FOR UPDATE", (x,))\n'
        '    c.execute(f"{_TASK} FOR UPDATE", (x,))\n'
        "_OPEN = (\n"
        "    _TASK + \" AND state = 'open'\"\n"
        '    " FOR UPDATE"\n'
        ")\n"
        '_BASE = "SELECT 1 FROM hub.credential c"\n'
        "_DERIVED = (\n"
        '    _BASE + " CROSS JOIN (SELECT id"\n'
        '    " FROM hub.task) t FOR UPDATE"\n'
        ")\n"
        "def d(c):\n"
        '    c.execute("SELECT 1 FROM hub.credential c CROSS JOIN (SELECT id"\n'
        '              " FROM hub.task) t FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c, LATERAL (SELECT id FROM hub.task) t FOR UPDATE OF t")\n'
        '    c.execute("SELECT 1 FROM (SELECT x.id FROM (SELECT id FROM hub.session) x) s FOR UPDATE")\n'
        '    c.execute(_BASE + ", (SELECT id FROM hub.task) t FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM (hub.credential c JOIN hub.task t ON t.id = c.task_id) FOR UPDATE")\n'
        '    c.execute(f"SELECT 1 FROM hub.credential c JOIN (SELECT id FROM {table}) t ON true FOR UPDATE OF t")\n'
        '    c.execute(f"SELECT 1 FROM {_LIST} WHERE c.id = %s FOR UPDATE", (x,))\n'
        '_LIST = "hub.credential c, (SELECT id FROM hub.task) t"\n'
        '_OPENED = "SELECT 1 FROM ((SELECT id"\n'
        "def f(c, inner):\n"
        '    c.execute(_OPENED + " FROM hub.task) t JOIN hub.credential c ON true) FOR UPDATE")\n'
        '    c.execute(f"SELECT 1 FROM hub.credential c JOIN ({inner}) t ON true FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN (" + inner + ") t ON true FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN"  # the tasks\n'
        '              " (SELECT id FROM hub.task) t ON true FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR UPDATE OF"\n'
        '              " t", (x,))\n'
        "    c.execute(f\"SELECT 1 FROM hub.task WHERE id = %s{' FOR UPDATE' if x else ''}\", (x,))\n"
        '    c.execute(f"SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR UPDATE OF {x}")\n'
        "_NAMED = (\n"
        '    "SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR UPDATE OF t"\n'
        ")\n"
        '"""The rows of an `OF` list whose constant has a docstring."""\n'
        "def h(c, kind):\n"
        '    c.execute("SELECT 1 FROM (SELECT id FROM hub.credential) t WHERE EXISTS (SELECT 1 FROM hub.task t"\n'
        '              " WHERE t.id = %s FOR UPDATE OF t)", (x,))\n'
        '    c.execute(f"SELECT 1 FROM hub.org o JOIN (SELECT c.id FROM hub.credential c, {kind} k) t"\n'
        '              " ON true FOR UPDATE OF t")\n'
        '    c.execute(f"SELECT 1 FROM hub.org o JOIN (SELECT c.id FROM hub.credential c JOIN hub.{kind} k"\n'
        '              " ON true) t ON true FOR UPDATE")\n'
        "def j(c, kind):\n"
        '    c.execute("""\n'
        "        SELECT t.id\n"
        "          FROM hub.task t JOIN hub.org o ON o.id = t.org_id\n"
        "         WHERE t.id = %s FOR UPDATE OF t\n"
        '    """, (x,))\n'
        '    c.execute(f"""SELECT 1 FROM hub.task\n'
        '        WHERE id = %s FOR UPDATE SKIP LOCKED""", (x,))\n'
        '    c.execute("SELECT 1 FROM (SELECT id FROM hub.credential) held WHERE EXISTS (SELECT 1 FROM hub.task held"\n'
        '              " WHERE held.id = %s FOR UPDATE OF held)", (x,))\n'
        '    c.execute("SELECT 1 FROM hub.org o JOIN (SELECT c.id FROM hub.credential c JOIN %s k ON true) t"\n'
        '              " ON true FOR UPDATE OF t" % kind)\n'
        '    c.execute("SELECT 1 FROM hub.org o JOIN ({}) t ON true FOR UPDATE".format(kind))\n'
        '    c.execute("SELECT 1 FROM hub.org o JOIN hub.task t ON true FOR UPDATE OF"\n'
        "              # why\n"
        "              # the task\n"
        '              " t", (x,))\n'
        '    c.execute("SELECT 1 FROM hub.org o JOIN ({_KNOWN}) t ON true FOR UPDATE".format(_KNOWN=kind))\n'
        '_KNOWN = "SELECT id FROM hub.credential"\n',
        encoding="utf-8",
    )
    (tmp_path / "good.py").write_text(
        '_LINK = "SELECT 1 FROM hub.pr_link WHERE tag = %s"\n'
        '_FREEZE = f"SELECT {_COLUMNS} FROM hub.merge_freeze WHERE org_id = %s"\n'
        "def b(c):\n"
        '    c.execute("SELECT id FROM hub.task WHERE id = %s FOR NO KEY UPDATE", (x,))\n'
        '    c.execute("SELECT 1 FROM hub.agent a JOIN hub.session s ON s.id = a.session_id FOR UPDATE OF a")\n'
        '    c.execute("SELECT 1 FROM hub.pr_link WHERE tag = %s FOR UPDATE", (x,))\n'
        '    c.execute(_LINK + " FOR UPDATE", (x,))\n'
        '    c.execute(f"{_FREEZE} FOR UPDATE", (x,))\n'
        '    c.execute("SELECT w.id FROM hub.monitor_wake w WHERE EXISTS (SELECT 1 FROM hub.session s"\n'
        '              " WHERE s.id = w.session_id AND s.state = ANY(%s)) FOR UPDATE", (x,))\n'
        '    c.execute("SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE", (x,))\n'
        '    """A docstring that says the rows are held FOR UPDATE of hub.task."""\n'
        "    # a comment that says hub.task is held FOR UPDATE\n"
        "_LINK_OF_A_TASK = (\n"
        '    _LINK + " AND task_id = (SELECT t.id FROM hub.task t WHERE t.number = 1)"\n'
        '    " FOR UPDATE"\n'
        ")\n"
        "def e(c):\n"
        '    c.execute("SELECT 1 FROM hub.credential c JOIN (SELECT id FROM hub.task) t ON true FOR UPDATE OF c")\n'
        '    c.execute("SELECT c.id, (SELECT count(*) FROM hub.task) FROM hub.credential c"\n'
        '              " ORDER BY c.id, (SELECT max(t.id) FROM hub.task t) FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c"\n'
        '              " WHERE c.id IS DISTINCT FROM (SELECT t.id FROM hub.task t LIMIT 1) FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN (SELECT l.id FROM hub.pr_link l"\n'
        '              " WHERE EXISTS (SELECT 1 FROM hub.task t WHERE t.id = l.task_id)) l ON true FOR UPDATE")\n'
        '    c.execute("WITH open AS (SELECT id FROM hub.task) SELECT 1 FROM hub.credential c, open FOR UPDATE")\n'
        '    c.execute(f"SELECT {_SCALAR} FROM hub.credential c WHERE c.id = %s FOR UPDATE", (x,))\n'
        '_SCALAR = "c.id, (SELECT t.id FROM hub.task t WHERE t.id = c.task_id)"\n'
        '_HALF = "SELECT 1 FROM hub.credential c WHERE c.id IN (SELECT id"\n'
        "def g(c, inner):\n"
        '    c.execute(_HALF + " FROM hub.task) FOR UPDATE")\n'
        '    c.execute(f"SELECT 1 FROM hub.credential c WHERE c.id IN ({inner}) FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN"  # not hub.task\n'
        '              " (SELECT id FROM hub.pr_link) l ON true FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR UPDATE OF"\n'
        '              " c", (x,))\n'
        "    c.execute(f\"SELECT 1 FROM hub.credential WHERE id = %s{' FOR UPDATE' if x else ''}\", (x,))\n"
        "def i(c, kind):\n"
        '    c.execute("SELECT 1 FROM (SELECT id FROM hub.task) t WHERE EXISTS (SELECT 1 FROM hub.credential t"\n'
        '              " WHERE t.id = %s FOR UPDATE OF t)", (x,))\n'
        '    c.execute(f"SELECT 1 FROM hub.org o JOIN (SELECT c.id FROM hub.credential c WHERE EXISTS"\n'
        '              f" (SELECT 1 FROM {kind})) t ON true FOR UPDATE OF t")\n'
        "def k(c):\n"
        '    c.execute("""SELECT c.id\n'
        "        FROM hub.credential c JOIN hub.task t ON t.id = c.task_id\n"
        '        WHERE c.id = %s FOR UPDATE OF c""", (x,))\n'
        '    c.execute("SELECT 1 FROM (SELECT id FROM hub.task) held WHERE EXISTS (SELECT 1 FROM hub.credential held"\n'
        '              " WHERE held.id = %s FOR UPDATE OF held)", (x,))\n'
        "    c.execute(\"SELECT 1 FROM hub.org o JOIN (SELECT c.id FROM hub.credential c WHERE c.facts <> '{}'\"\n"
        '              " AND c.kind IS DISTINCT FROM %s) t ON true FOR UPDATE OF t", (x,))\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR UPDATE OF"\n'
        "              # why\n"
        "              # no task\n"
        '              " c", (x,))\n',
        encoding="utf-8",
    )
    # bad.py: plain, `OF` an alias over lines, a join without `OF`, a module constant, a lock passed to a helper (no
    # table to see), an `OF` name the scan cannot resolve, a strength given at run time, a lock after a local variable
    # (no table to see, the form of develop's merging package) and after a module constant of a task, also on a line of
    # its own below the one that starts with the constant; good.py also locks after a module constant of another table
    # (`merging.freeze._ONE`), which the scan reads as that table, also over two lines with a task only in a subquery
    # (`subscriptions.store._KEPT_FAMILY`)
    # The rest: PostgreSQL locks the rows of a derived table as well (a `SELECT` or a join in parentheses in `FROM`),
    # after a module constant, over two literals, by its alias, in another one, after a comma, one whose table the scan
    # cannot tell, and in a constant that stands in `FROM`; not those of a subquery elsewhere (also in a constant of the
    # columns, `workplace.store._COLUMNS`), of a `WITH`, or of a derived table the `OF` leaves out
    # Last: a constant that ends inside a parenthesis is read in its place, a derived table of a local text fails, a
    # comment between two literals is no SQL, and an `OF` list goes on in the next literal or fails; an alias is the one
    # of the lock's own level, and a derived table with a part the source does not show fails beside its known table;
    # a text in triple quotes is read from its opening, an alias may be long, a table `%` or `str.format` fills fails,
    # also when a constant of the module has the name of the field
    assert offenders(tmp_path) == [
        "bad.py:3",
        "bad.py:6",
        "bad.py:8",
        "bad.py:9",
        "bad.py:10",
        "bad.py:11",
        "bad.py:12",
        "bad.py:14",
        "bad.py:15",
        "bad.py:18",
        "bad.py:23",
        "bad.py:27",
        "bad.py:28",
        "bad.py:29",
        "bad.py:30",
        "bad.py:31",
        "bad.py:32",
        "bad.py:33",
        "bad.py:37",
        "bad.py:38",
        "bad.py:39",
        "bad.py:41",
        "bad.py:42",
        "bad.py:44",
        "bad.py:45",
        "bad.py:47",
        "bad.py:52",
        "bad.py:54",
        "bad.py:56",
        "bad.py:61",
        "bad.py:64",
        "bad.py:66",
        "bad.py:68",
        "bad.py:69",
        "bad.py:70",
        "bad.py:74",
    ]


def test_the_watch_tries_only_the_weak_locks(ops: Ops) -> None:
    """`contexts.watch._task_free`, the one clause of `STRENGTHS` on a task: `write` tries the writer's lock
    (`taskstate.ROW_LOCK`), else a key share - never `FOR UPDATE`, so a foreign key's share never makes it give up."""
    from agent_hub.contexts import watch  # noqa: PLC0415

    task, _session = ops.session()
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE", (task,))  # an insert that names the task
        with ops.hub.pool.connection() as other, other.transaction():
            assert watch._task_free(other, UUID(task), write=True)
            assert not _probe(ops, "SELECT 1 FROM hub.task WHERE id = %s FOR NO KEY UPDATE", task)  # it holds ROW_LOCK
        with ops.hub.pool.connection() as other, other.transaction():
            assert watch._task_free(other, UUID(task), write=False)
            assert _probe(ops, "SELECT 1 FROM hub.task WHERE id = %s FOR NO KEY UPDATE", task)  # only a key share
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute(f"SELECT 1 FROM hub.task WHERE id = %s {taskstate.ROW_LOCK}", (task,))  # a writer
        with ops.hub.pool.connection() as other, other.transaction():
            assert not watch._task_free(other, UUID(task), write=True)
            assert watch._task_free(other, UUID(task), write=False)


_KEYS = (
    "SELECT array_agg(a.attname::text ORDER BY k.ord) FROM pg_index i"
    " CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)"
    " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum"
    " WHERE i.indrelid = %s::regclass AND i.indisunique AND i.indpred IS NULL"
    " AND i.indexprs IS NULL AND k.ord <= i.indnkeyatts GROUP BY i.indexrelid ORDER BY 1"
)
"""The column lists of the unique indexes PostgreSQL counts as keys (no predicate, no expression; also a deferrable
one): an update of such a column takes the row `FOR UPDATE` by itself, whatever the writer locked before."""


def test_only_a_write_of_the_rank_updates_a_key_of_a_task_or_a_session(ops: Ops) -> None:
    """The keys of both tables are columns no writer changes after the insert (the ID, the organization's number, a
    session's place under its task) except a task's `rank`, which a board move (`agent_hub.boards.ranks`) and
    `PUT /v1/tasks/{task}/fields` with `rank` write, both under `FOR UPDATE` from the start (`KEY_WRITES`): every other
    update takes the row `FOR NO KEY UPDATE` like the writer's own lock. A new unique index on a column the writers
    update would bring the deadlock back: it fails here first."""
    assert ops.desk.rows(_KEYS, "hub.task") == [(["id"],), (["org_id", "number"],), (["org_id", "rank"],)]
    assert ops.desk.rows(_KEYS, "hub.session") == [(["id"],), (["task_id", "agent_path"],)]
    task, _session = ops.session()
    with ops.hub.pool.connection() as mover, mover.transaction():
        mover.execute("SET LOCAL lock_timeout = '5s'")
        mover.execute("UPDATE hub.task SET rank = rank || 'z' WHERE id = %s", (task,))
        assert not _probe(ops, "SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE", task)  # a key changed
        raise psycopg.Rollback()


def _probe(ops: Ops, statement: str, row: str) -> bool:
    """Whether another transaction gets `statement`'s lock of the row at once (`NOWAIT`)."""
    with ops.hub.pool.connection() as probe, probe.transaction():
        try:
            probe.execute(statement + " NOWAIT", (row,))
        except psycopg.errors.LockNotAvailable:
            return False
        return True


@pytest.mark.parametrize(
    "update",
    [
        "UPDATE hub.task SET last_activity_at = now() WHERE id = %s",
        "UPDATE hub.task SET state = 'closed', state_reason = NULL, closed_at = now() WHERE id = %s",
        "UPDATE hub.task SET status_at = now(), move_after_turn = now() WHERE id = %s",
    ],
    ids=["activity", "close", "fields"],
)
def test_a_writer_of_a_task_leaves_a_foreign_keys_share_free(ops: Ops, update: str) -> None:
    """`taskstate.lock_task` and the updates the tasks area makes under it, in a real open transaction: another
    transaction takes the row `FOR KEY SHARE` at once (an insert that names the task), and never the writer's lock."""
    task, _session = ops.session()
    with ops.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SET LOCAL lock_timeout = '5s'")
        assert taskstate.lock_task(writer, task) is not None
        writer.execute(update, (task,))
        assert _probe(ops, "SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE", task)
        assert not _probe(ops, f"SELECT 1 FROM hub.task WHERE id = %s {taskstate.ROW_LOCK}", task)


def test_a_writer_of_a_device_leaves_a_foreign_keys_share_free(ops: Ops) -> None:
    """Review 2 of #2562, finding 3: a pause (`platform.pause.set_pause`) held the device's row `FOR UPDATE` and then
    waited for the audit lock, while a work start held the audit lock (its placement lock then) and inserted
    `hub.work_start`, whose foreign key waits for the row's `FOR KEY SHARE` - a cycle (8 of 12 concurrent pauses
    answered `503`). Every writer of a device takes `DEVICE_ROW_LOCK`: the share goes on beside it, the next writer
    still waits."""
    from agent_hub.platform.pause import DEVICE_ROW_LOCK  # noqa: PLC0415

    device = ops.device.id
    lock = "SELECT 1 FROM hub.device WHERE id = %s"
    with ops.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SET LOCAL lock_timeout = '5s'")
        assert writer.execute(f"{lock} {DEVICE_ROW_LOCK}", (device,)).fetchone() is not None
        writer.execute("UPDATE hub.device SET vm_class = vm_class WHERE id = %s", (device,))  # as a class's choice
        assert _probe(ops, f"{lock} FOR KEY SHARE", device)
        assert not _probe(ops, f"{lock} {DEVICE_ROW_LOCK}", device)


def test_a_writer_of_a_session_leaves_a_foreign_keys_share_free(ops: Ops) -> None:
    task, session = ops.session()
    lock = "SELECT id FROM hub.session WHERE id = %s"
    with ops.hub.pool.connection() as writer, writer.transaction():
        writer.execute("SET LOCAL lock_timeout = '5s'")
        assert writer.execute(f"{lock} {taskstate.ROW_LOCK}", (session,)).fetchone() is not None
        writer.execute("UPDATE hub.session SET state = 'stopping' WHERE id = %s", (session,))
        assert _probe(ops, f"{lock} FOR KEY SHARE", session)
        assert not _probe(ops, f"{lock} {taskstate.ROW_LOCK}", session)
    assert task


_AUDIT_LOCKS = (
    "SELECT count(*) FILTER (WHERE granted), count(*) FILTER (WHERE NOT granted) FROM pg_catalog.pg_locks"
    " WHERE locktype = 'advisory' AND classid = 0 AND objid = %s AND objsubid = 1 AND pid = ANY(%s)"
    " AND database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database())"
)
"""The holders and the waiters of the global audit lock among the given backends in the test's own database (a single
`bigint` key: `classid` 0, `objid` the key, `objsubid` 1)."""
_HELD = (
    "SELECT pid, granted, objid FROM pg_catalog.pg_locks WHERE locktype = 'advisory'"
    " AND database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database())"
)
"""Every advisory lock of the test's database, for the message of a failed step."""
_STEPS = ("operations/", "contexts/", "sessions/transitions.py")
"""The modules whose requests are the steps of the cycle test (the registration, the pr-watch report, the transition),
by the outermost frame of the hub's code that asked for the audit lock (`_asker`)."""


def _asker() -> str:
    """The outermost frame of the hub's code on the stack (as `test_audit_lock_hold_timing._asker`)."""
    for frame in traceback.extract_stack():
        if "/agent_hub/" in frame.filename:
            return frame.filename.split("/agent_hub/", 1)[1]
    return "test"


@dataclass
class Steps:
    """The backends that asked for the audit lock for a step of the cycle test (`_STEPS`): only they are counted, so a
    job of the hub that takes the audit lock meanwhile (the scheduler's worker after an answer) changes no count."""

    pids: set[int] = field(default_factory=set)
    seen: list[tuple[int, str]] = field(default_factory=list)
    """Every backend that asked for the audit lock meanwhile, with its asker (the message of a failed step)."""

    def locks(self, ops: Ops) -> tuple[int, int]:
        """The holders and the waiters of the global audit lock among the steps now (`_AUDIT_LOCKS`)."""
        [(holders, waiters)] = ops.desk.rows(_AUDIT_LOCKS, AUDIT_LOCK, sorted(self.pids))
        return int(holders), int(waiters)


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> Steps:
    found = Steps()
    execute = psycopg.Connection.execute

    def noted(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        # every statement that takes the audit lock: `WAIT_AUDIT_LOCK`, `TRY_AUDIT_LOCK` and `append_audit`'s own
        params = tuple(args[0] or ()) if args else ()
        if isinstance(query, str) and "advisory_xact_lock(" in query and AUDIT_LOCK in params:
            asker = _asker()
            found.seen.append((self.info.backend_pid, asker))
            if asker.startswith(_STEPS):
                found.pids.add(self.info.backend_pid)
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", noted)
    return found


def _until(ops: Ops, steps: Steps, done: Any) -> None:
    """Poll `done` (a read of `pg_locks`) every 20 ms for at most 10 s - no fixed sleep: each step goes on once the
    database shows the state it waits for."""
    deadline = time.monotonic() + 10
    while not done() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert done(), (steps.locks(ops), steps.seen, ops.desk.rows(_HELD))


def test_no_writer_waits_for_the_audit_lock_while_it_holds_a_task_row(
    checkpoints: Checkpoints, ops: Ops, steps: Steps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The production cycle of 2026-12-22 to 2026-12-24 (`deadlock detected` up to 58 times an hour; `503` on
    `POST /v1/device/pr-watch` and `POST /v1/device/work-start`), step by step with the hub's own code: a registration
    (B) holds the global audit lock (`operations.register`, step 2); a pr-watch report with a conflict (A) queues for it
    (`contexts.watch._lock`); a session's transition (C) locks its task (`taskstate.lock_task`, the statement
    `SELECT ... FROM hub.task WHERE id = ANY($1::uuid[]) ORDER BY id FOR NO KEY UPDATE` of the database log) and its
    session row and then asks for the audit lock to append its audit rows (`transitions.apply`); then B locks the task
    (`taskstate.lock_tasks`). Before, C held the task's row while it queued for the audit lock behind A, and B waited
    for that row: B and C waited for each other, and PostgreSQL aborted A as well - A's deadlock check found the cycle
    through C's place behind it in the queue and could not move C ahead - and then C or B. Now `lock_task` takes the
    audit lock before the row (`taskstate.lock_tasks_sent`): C queues for it holding no row, B takes the row, commits,
    and A and C follow. The steps never depend on timing: B goes on from its audit lock only once A and C wait for it,
    so a regression deadlocks on every run. C is `transitions.apply` itself (the session's report `idle`), so a change
    of its locks is tested as it runs (Review 2 of #2562, finding 7)."""
    from agent_hub.operations import register as registration  # noqa: PLC0415
    from agent_hub.sessions import transitions  # noqa: PLC0415
    from tests.platform.hub.contexts.test_pr_watch import item, report, scene  # noqa: PLC0415

    scene(checkpoints)  # the report's link, of a task of its own
    _task, session = ops.session()  # the session of the transition and of the registration
    device = ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", session)[0][0]
    body = ops.request(session)
    gate = {"open": False}
    checked = registration._check_header

    def held_open(*args: Any) -> None:
        """B, right after its audit lock: on only once A and C wait for that lock (the production order)."""
        checked(*args)
        if not gate["open"]:
            gate["open"] = True
            _until(ops, steps, lambda: steps.locks(ops)[1] >= 2)

    def transition() -> None:
        """C: `transitions.apply` of the session's report `idle` - its task, its session and its audit rows."""
        with ops.hub.pool.connection() as writer, writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '20s'")  # a regression fails, it never hangs
            now = ops.hub.clock()
            applied = transitions.apply(writer, session, "idle", None, now, received_at=now, reported_by=device)
            assert applied.changed, applied

    monkeypatch.setattr(registration, "_check_header", held_open)
    with ThreadPoolExecutor(max_workers=3) as worker:
        registering = worker.submit(ops.register, body)
        _until(ops, steps, lambda: steps.locks(ops) == (1, 0))  # B holds the audit lock
        reporting = worker.submit(report, checkpoints, item())
        _until(ops, steps, lambda: steps.locks(ops) == (1, 1))  # A waits for it
        transitioning = worker.submit(transition)  # C: queues behind A, then B goes on to the task's row
        try:
            transitioning.result(timeout=30)
        except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable) as exc:
            pytest.fail(f"the transition held the task's row while it waited for the audit lock: {exc!r}")
        reported = reporting.result(timeout=30)
        registered = registering.result(timeout=30)
    assert reported[0] == 200, reported  # the report was no victim of the cycle
    assert registered.status_code == 200, registered.text
    assert ops.desk.rows("SELECT count(*) FROM hub.operation WHERE id = %s", body["operation_id"]) == [(1,)]


def test_a_task_writer_waits_for_the_audit_lock_holding_no_row(ops: Ops) -> None:
    """`taskstate.lock_task` takes the global audit lock first: while another transaction holds it, the writer waits
    for it and holds no lock of the task's row meanwhile (another writer takes the row at once); once it has the row,
    it holds the audit lock as well. With `audit_tried` (a job that only tries the audit lock) it takes the row
    alone."""
    task, _session = ops.session()
    row = f"SELECT 1 FROM hub.task WHERE id = %s {taskstate.ROW_LOCK}"
    mine = Steps()  # the holder's and the writer's backends: a job of the hub changes no count
    with ThreadPoolExecutor(max_workers=1) as worker:
        with ops.hub.pool.connection() as holder, holder.transaction():
            mine.pids.add(holder.info.backend_pid)
            holder.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))

            def writer() -> bool:
                with ops.hub.pool.connection() as connection, connection.transaction():
                    mine.pids.add(connection.info.backend_pid)
                    connection.execute("SET LOCAL lock_timeout = '20s'")
                    assert taskstate.lock_task(connection, task) is not None
                    return mine.locks(ops) == (1, 0)  # it holds the audit lock now, nobody waits

            writing = worker.submit(writer)
            _until(ops, mine, lambda: mine.locks(ops) == (1, 1))  # the writer waits for the audit lock
            assert _probe(ops, row, task)  # and holds no lock of the task's row meanwhile
        assert writing.result(timeout=30)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        with ops.hub.pool.connection() as job, job.transaction():
            job.execute("SET LOCAL lock_timeout = '2s'")  # a regression raises LockNotAvailable, it never hangs
            assert taskstate.lock_task(job, task, audit_tried=True) is not None
            assert not _probe(ops, row, task)
            with pytest.raises(AuditHeld):  # what such a job does next: it only tries the audit lock
                try_audit_lock(job)


def test_a_tried_task_lock_tries_the_audit_lock_first(ops: Ops) -> None:
    """`taskstate.try_lock_task` (a job that waits for no lock): `AuditHeld` while another transaction holds the audit
    lock, with the task's row never touched; else the row `NOWAIT` under the audit lock."""
    task, _session = ops.session()
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        with ops.hub.pool.connection() as job, pytest.raises(AuditHeld), job.transaction():
            taskstate.try_lock_task(job, task)
        assert _probe(ops, f"SELECT 1 FROM hub.task WHERE id = %s {taskstate.ROW_LOCK}", task)
    with ops.hub.pool.connection() as job, job.transaction():
        assert taskstate.try_lock_task(job, task) is not None
        assert Steps({job.info.backend_pid}).locks(ops) == (1, 0)


def test_a_key_writer_never_waits_for_a_row_under_the_audit_lock(ops: Ops) -> None:
    """`lock_task(..., key=True)` (a move in the rank): the audit lock, then the row `FOR UPDATE NOWAIT`
    (`taskstate.KEY_ROWS`). An insert that names the task holds its `FOR KEY SHARE` and waits for the audit lock next,
    so the key writer raises `LockNotAvailable` at once (the move answers `409 conflict`) instead of waiting for it -
    a wait would be a deadlock."""
    task, _session = ops.session()
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE", (task,))  # an insert that names the task

        def move() -> None:
            with ops.hub.pool.connection() as mover, mover.transaction():
                mover.execute("SET LOCAL lock_timeout = '2s'")  # a regression waits 2 s and fails the timing below
                taskstate.lock_task(mover, task, key=True)

        started = time.monotonic()
        with pytest.raises(psycopg.errors.LockNotAvailable):
            move()
        assert time.monotonic() - started < 1
    with ops.hub.pool.connection() as mover, mover.transaction():
        assert taskstate.lock_task(mover, task, key=True) is not None


ORDERED = frozenset({"task", "session"})
"""The tables whose rows every writer locks or updates only after the global audit lock (`taskstate`, module
docstring): a lock clause of them (`FOR UPDATE`, `FOR NO KEY UPDATE`, `ROW_LOCK`, `KEY_ROWS`, `KEY_LOCK`, a strength
given at run time) and a plain `UPDATE` or `DELETE`, which takes the row's lock as well."""
AUDIT_WORDS = frozenset({"WAIT_AUDIT_LOCK", "TRY_AUDIT_LOCK", "AUDIT_LOCK"})
"""The words of a line that takes or tries the global audit lock itself."""
AFTER_AUDIT_LOCK: dict[tuple[str, str], str] = {
    ("capacity/starts.py", "_lock_owner"): (
        "the task and the session `SKIP LOCKED` (they never wait): `dispatch` under the placement lock alone, inside"
        " `without_audit_lock`, so it never waits for the audit lock while it holds them (module docstring, 'Lock"
        " order'); the polls that judge nothing (`_unjudged`, `_unjudged_run`, `workplace.store.unjudged`) take both"
        " rows the same way in a savepoint, without the placement lock and the audit lock, and wait for neither row"
    ),
    ("contexts/outbox.py", "audit"): (
        "a handler of the outbox (`HANDLERS`) behind the base handler of the kind `audit` in the same savepoint, which"
        " appends the item's audit row and so takes the audit lock first (`outbox.handlers_audit`)"
    ),
    ("earlystop/outbox.py", "audit"): (
        "a handler of the outbox (`HANDLERS`) behind the base handler of the kind `audit` in the same savepoint; it"
        " writes the session only for `session.turn_checked` (`checked`), no read action, so the base handler has"
        " appended the item's audit row and holds the audit lock first (`outbox.handlers_audit`)"
    ),
    ("records/store.py", "insert_visual"): (
        "no caller in the hub's code (the tests store visual records with it): the registration stores a visual record"
        " through `insert_record` under its audit lock"
    ),
    ("contexts/watch.py", "_startable"): (
        "`_START_FACTS`, a probe that never waits (`SKIP LOCKED`), in a savepoint `_startable` rolls back, so it keeps"
        " no row; the report takes its audit lock before any row it keeps (`_lock`)"
    ),
    ("operations/review_records.py", "record"): (
        "the record of a registration (`_decide`, `_decide_visual`, `_decide_outside`, by reference): the registration"
        " holds the audit lock from its step 2 (`operations.register`)"
    ),
    ("scheduler/reschedule.py", "_end_first"): (
        "the ending of a first child, reached through `Turn` by reference: `_turn` with `audited` took the audit lock"
        " first (`brief_audit_lock`), and `_waiting` leaves a turn without it before (`need_audit_lock`)"
    ),
    ("workplan/task_fields.py", "after_update"): (
        "the extension point `tasks.fields.TASK_AFTER`: the fields route runs it after `lock_task` took the audit lock"
    ),
}
"""The functions the call graph of `LockOrder` cannot follow to the audit lock - each is called by reference (a table
of handlers, an extension point) or keeps no row - each with where its caller took the audit lock. Every entry must
be needed: `test_every_task_or_session_write_comes_after_the_audit_lock` fails for one the graph proves alone."""
_WRITE = re.compile(r"\b(?:UPDATE|DELETE FROM) hub\.(?:task|session)\b(?!_)")
_ROW_CLAUSE = re.compile(r"\bFOR (?:NO KEY )?UPDATE\b|\{(?:taskstate\.)?(?:ROW_LOCK|KEY_ROWS|KEY_LOCK)\}|\bFOR \{\w+\}")
_USE = re.compile(r"(?<![\w.])(?:([A-Za-z_]\w*)\.)?([A-Za-z_]\w*)\b")
_IMPORT = re.compile(r"^\s*(?:from\s+\S+\s+)?import\b")
_Key = tuple[str, str]
"""A function or a module constant: `(file, name)`."""


class LockOrder:
    """The call graph of the hub's code, by name and import (`from agent_hub.x import f`, `from agent_hub import x`,
    `x.f`), for the one lock order: a statement that locks or updates a row of `ORDERED` comes after the audit lock when
    its function takes it before - a line before it (or before it on its own line) names `AUDIT_WORDS` or calls a
    function that takes or tries it (`takers`) - or when every use of its function is a call in a function that comes
    after the audit lock the same way (`guarded`). A function used by reference (a table of handlers, a route) is
    guarded only as an entry of `roots`. A module constant counts as the functions that name it."""

    tables = ORDERED
    write = _WRITE
    clause = _ROW_CLAUSE

    def __init__(self, root: Path) -> None:
        self.files: dict[str, list[str]] = {}
        self.prose: dict[str, set[int]] = {}
        self.sql: dict[str, dict[str, str]] = {}
        self.functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        self.spans: dict[_Key, tuple[int, int]] = {}
        """The lines of every function and module constant."""
        self.names: dict[str, dict[str, tuple[str, str]]] = {}
        """Per file: a name imported from the hub's code, with its module and its name there."""
        self.aliases: dict[str, dict[str, str]] = {}
        """Per file: a name imported from the hub's code, with its dotted path (a module's, or a name's in it)."""
        self.dotted: dict[str, str] = {}
        """The file of a dotted module path."""
        for path in sorted(root.rglob("*.py")):
            self._read(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
        self.kinds: set[_Key] = {(name, node.name) for name, nodes in self.functions.items() for node in nodes}
        """The functions among `spans` (the rest are module constants)."""
        self.owner = {name: self._owners(name) for name in self.files}
        """Per file and line: the innermost function around it, else the module constant whose value holds it."""
        self.uses: dict[tuple[str, int], list[tuple[int, _Key, bool]]] = {}
        """Per line: the column of each use of a function or a constant, what it names and whether it calls it."""
        self.words: set[tuple[str, int]] = set()
        """The lines that name `AUDIT_WORDS`."""
        for name, lines in self.files.items():
            for line in range(1, len(lines) + 1):
                self._use(name, line)
        self.takers = self._takers()
        self.first: dict[_Key, int] = {}
        """The first line of each function that takes or tries the audit lock."""
        for name, lines in self.files.items():
            for line in range(1, len(lines) + 1):
                owner = self.owner[name][line]
                if owner is not None and owner in self.kinds and owner not in self.first and self._takes(name, line):
                    self.first[owner] = line

    def _read(self, name: str, source: str) -> None:
        """The lines, functions, constants and imports of one file."""
        tree = ast.parse(source)
        self.files[name] = source.splitlines()
        self.sql[name], self.prose[name] = _module(source)
        self.functions[name] = [
            node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        for function in self.functions[name]:
            self.spans.setdefault((name, function.name), (function.lineno, function.end_lineno or function.lineno))
        for statement in tree.body:
            target = statement.targets[0] if isinstance(statement, ast.Assign) else None
            if isinstance(statement, ast.AnnAssign):
                target = statement.target
            if isinstance(target, ast.Name):
                self.spans[(name, target.id)] = (statement.lineno, statement.end_lineno or statement.lineno)
        names, aliases = self.names.setdefault(name, {}), self.aliases.setdefault(name, {})
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):  # names, no use of them, also over several lines
                self.prose[name].update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("agent_hub"):
                for alias in node.names:
                    names[alias.asname or alias.name] = (node.module, alias.name)
                    aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname and alias.name.startswith("agent_hub"):
                        aliases[alias.asname] = alias.name
        self.dotted["agent_hub." + name.removesuffix(".py").replace("/", ".").removesuffix(".__init__")] = name

    def _owners(self, name: str) -> list[_Key | None]:
        owner: list[_Key | None] = [None] * (len(self.files[name]) + 2)
        for key, (start, end) in self.spans.items():  # the module constants first
            if key[0] == name and key not in self.kinds:
                owner[start : end + 1] = [key] * (end + 1 - start)
        for function in sorted(self.functions[name], key=lambda node: node.lineno):  # an inner one comes later
            end = function.end_lineno or function.lineno
            owner[function.lineno : end + 1] = [(name, function.name)] * (end + 1 - function.lineno)
        return owner

    def _use(self, name: str, line: int) -> None:
        """The uses and the audit words of one line (`uses`, `words`)."""
        code = self.code(name, line)
        if not code or _IMPORT.match(code) or re.match(r"\s*(?:async\s+)?def\s", code):
            return
        if AUDIT_WORDS & set(re.findall(r"\b\w+\b", code)):
            self.words.add((name, line))
        for match in _USE.finditer(code):
            key = self.resolve(name, match.group(1), match.group(2))
            called = code[match.end() : match.end() + 1] == "("
            if key is None and match.group(1):  # `_SQL.replace(...)`: a use of the constant itself
                key, called = self.resolve(name, None, match.group(1)), False
            if key is not None:
                self.uses.setdefault((name, line), []).append((match.start(), key, called))

    def code(self, name: str, line: int) -> str:
        """The code of a line: no docstring, no import, no comment."""
        if line in self.prose[name]:
            return ""
        text = self.files[name][line - 1].split("  # ")[0]
        return "" if text.strip().startswith("#") else text

    def resolve(self, name: str, qualifier: str | None, word: str) -> _Key | None:
        """The function or module constant a use `qualifier.word` (or `word`) in the file `name` names, or None."""
        if not qualifier:
            if (name, word) in self.spans:
                return name, word
            module, attribute = self.names[name].get(word, ("", ""))
            home = self.dotted.get(module)
            return (home, attribute) if home and (home, attribute) in self.spans else None
        home = name if qualifier in ("self", "cls") else self.dotted.get(self.aliases[name].get(qualifier, ""))
        return (home, word) if home and (home, word) in self.spans else None

    def _takes(self, name: str, line: int, column: int | None = None) -> bool:
        """Whether the line (up to `column`) names `AUDIT_WORDS` or calls a function of `takers`."""
        code = self.code(name, line)[:column]
        if (name, line) in self.words and AUDIT_WORDS & set(re.findall(r"\b\w+\b", code)):
            return True
        uses = self.uses.get((name, line), [])
        return any(called and key in self.takers for at, key, called in uses if at < len(code))

    def _takers(self) -> set[_Key]:
        """The functions that take or try the audit lock: a line of theirs names `AUDIT_WORDS` or calls one of them."""
        callers: dict[_Key, set[_Key]] = {}
        for (name, line), uses in self.uses.items():
            outer = self.owner[name][line]
            for _column, key, called in uses:
                if called and outer is not None and outer in self.kinds:
                    callers.setdefault(key, set()).add(outer)
        takers: set[_Key] = set()
        queue = [owner for name, line in self.words if (owner := self.owner[name][line]) is not None]
        while queue:
            taker = queue.pop()
            if taker in self.kinds and taker not in takers:
                takers.add(taker)
                queue += callers.get(taker, ())
        return takers

    def before(self, name: str, line: int, column: int) -> bool:
        """Whether the function around `line` takes the audit lock before `column` of it."""
        owner = self.owner[name][line]
        first = None if owner is None else self.first.get(owner)
        return first is not None and (first < line or (first == line and self._takes(name, line, column)))

    def guarded(self, roots: Iterable[_Key]) -> set[_Key]:
        """The functions and constants every use of which comes after the audit lock (greatest fixed point)."""
        sites: dict[_Key, list[tuple[bool, _Key | None, bool]]] = {}
        for (name, line), uses in self.uses.items():
            outer = self.owner[name][line]
            for column, key, called in uses:
                if outer == key:
                    continue  # a recursive call, or the constant's own name where it is assigned
                used = called or key not in self.kinds  # a function named without a call is used by reference
                sites.setdefault(key, []).append((self.before(name, line, column), outer, used))
        fixed = set(roots)
        guarded = set(self.spans)
        changed = True
        while changed:
            changed = False
            for key in list(guarded - fixed):
                found = sites.get(key, [])
                if not found or not all(
                    used and (after or (outer is not None and outer in guarded)) for after, outer, used in found
                ):
                    guarded.discard(key)
                    changed = True
        return guarded

    def statements(self) -> list[tuple[str, int, int]]:
        """`(file, line, column)` of every lock clause and plain update of a row of `ORDERED` (not in
        `sessions/taskstate.py`, which keeps the order itself), read as `offenders` reads a statement.

        It passes a clause without any table the source shows (`UNKNOWN`), where `offenders` fails: one handed to a
        helper (`automation.store.find`) or added to a local text (`failover.sweep._live`, which locks sessions and
        whose callers hold the audit lock)."""
        found = []
        for name, lines in self.files.items():
            if name == "sessions/taskstate.py":
                continue
            for line in range(1, len(lines) + 1):
                code = self.code(name, line)
                if not code:
                    continue
                found += [(name, line, match.start()) for match in self.write.finditer(code)]
                for clause in self.clause.finditer(code):
                    tables = _locked(*_statement(lines, line - 1, clause.start(), self.sql[name]))
                    if (name, lines[line - 1].strip()) in SEEN:
                        tables = {SEEN[(name, lines[line - 1].strip())]}
                    if tables & (self.tables | {HIDDEN}):
                        found.append((name, line, clause.start()))
        return found

    def unordered(self, roots: Iterable[_Key]) -> list[str]:
        """`file:line` of every statement of `statements` that the graph cannot put after the audit lock."""
        guarded: set[_Key | None] = set(self.guarded(roots))
        return [
            f"{name}:{line}"
            for name, line, column in self.statements()
            if not self.before(name, line, column) and self.owner[name][line] not in guarded
        ]


def test_every_task_or_session_write_comes_after_the_audit_lock() -> None:
    """The guard of the one lock order (Review 2 of #2562, finding 6): every statement that locks or updates a row of
    a task or a session comes after the global audit lock in its function, or in every function that calls it
    (`LockOrder`); the few functions called by reference are `AFTER_AUDIT_LOCK`, each needed. The gaps of that review
    - `UPDATE hub.session` of a VM report, of an orchestrator's request - fail here."""
    graph = LockOrder(SOURCE)
    assert graph.unordered(AFTER_AUDIT_LOCK) == []
    for root in AFTER_AUDIT_LOCK:
        assert root in graph.spans, root
        assert graph.unordered(set(AFTER_AUDIT_LOCK) - {root}), f"{root} is proven without its entry"


OWN, CALLERS, LISTED = "own", "callers", "listed"
"""How a statement comes after the audit lock: its function takes the lock before it; every function that calls its
function does (`LockOrder.guarded`); the graph shows neither, and `AGENT_ROOTS` says why."""
AGENT_WRITES: dict[tuple[str, str], tuple[int, str]] = {
    ("agents/fullaccess.py", "_AGENT"): (1, CALLERS),
    ("agents/keys.py", "touch"): (1, LISTED),
    ("agents/orchestrator.py", "register"): (2, OWN),
    ("agents/orchestrator.py", "_insert"): (1, CALLERS),
    ("agents/orchestrator.py", "store_handover"): (2, OWN),
    ("agents/orchestrator.py", "report_claim"): (2, OWN),
    ("agents/orchestrator.py", "expire_restores"): (2, OWN),
    ("agents/orchestrator.py", "resumed"): (1, CALLERS),
    ("agents/orchestrator.py", "end_session"): (2, CALLERS),
    ("agents/orchestrator.py", "_PARKED"): (1, CALLERS),
    ("agents/orchestrator.py", "_park"): (1, CALLERS),
    ("agents/orchestrator.py", "take_over"): (1, CALLERS),
    ("agents/orchestrator.py", "_PARKED_OF_TASKS"): (1, CALLERS),
    ("agents/orchestrator.py", "revoke_unfit"): (1, OWN),
    ("agents/statement.py", "_SUBJECT"): (1, CALLERS),
    ("agents/store.py", "confirm"): (2, OWN),
    ("agents/store.py", "convert"): (2, OWN),
    ("agents/store.py", "install"): (1, OWN),
    ("agents/store.py", "claim"): (4, OWN),
    ("agents/store.py", "revoke_tree"): (1, OWN),
    ("agents/store.py", "revoke_trees"): (1, CALLERS),
    ("agents/store.py", "revoke_locked"): (1, CALLERS),
    ("agents/store.py", "revoke_all"): (1, OWN),
    ("agents/store.py", "clear_expired_handovers"): (1, CALLERS),
    ("agents/store.py", "purge_unclaimed"): (2, CALLERS),
    ("auth/jobs.py", "AGENT_ROWS"): (1, LISTED),
}
"""Every function or constant of the hub's code with a statement that locks, updates or deletes a row of `hub.agent`,
how many it holds and how they come after the audit lock (`agents.fullaccess`, **Locks**)."""
AGENT_ROOTS: dict[tuple[str, str], str] = {
    ("agents/keys.py", "touch"): (
        "the one writer without the audit lock: a single update in a transaction of its own, which waits for nothing"
        " while it holds the row"
    ),
    ("auth/jobs.py", "AGENT_ROWS"): (
        "a statement of the table `USER_ROWS`, which `_release` runs in a loop: it takes the audit lock right before"
        " this one (`stepconfirm/test_full_access.py`)"
    ),
    ("tasks/completion.py", "agent_done"): (
        "no gap: the graph takes the text `AGENT_REASON`, the word `agent_done`, for a use by reference; both callers"
        " (`taskstate._booked`, `recheck_reports`) hold the task's row and so the audit lock (`lock_task`)"
    ),
}
"""As `AFTER_AUDIT_LOCK`, for `AGENT_WRITES`; every entry must be needed."""


class AgentOrder(LockOrder):
    """`LockOrder` for the rows of `hub.agent`, whose readers that decide an act lock them `FOR SHARE`. It reads what
    `LockOrder.statements` reads, so it passes an `UPDATE` or `DELETE` split over two lines and one whose table is given
    at run time; an `INSERT` locks no row another transaction sees."""

    tables = frozenset({"agent"})
    write = re.compile(r"\b(?:UPDATE|DELETE FROM|MERGE INTO)(?: ONLY)? hub\.agent\b")
    clause = re.compile(rf"{_ROW_CLAUSE.pattern}|\bFOR (?:KEY )?SHARE\b")

    def writes(self, roots: Iterable[_Key]) -> dict[tuple[str, str], tuple[int, str]]:
        """`AGENT_WRITES` as the source has it; a statement outside every function and constant counts for its line."""
        roots = set(roots)
        guarded = self.guarded(roots)
        found: dict[tuple[str, str], list[str]] = {}
        for name, line, column in self.statements():
            key = self.owner[name][line] or (name, str(line))
            how = CALLERS if key in guarded - roots else LISTED
            found.setdefault(key, []).append(OWN if self.before(name, line, column) else how)
        return {
            key: (len(each), each[0] if len(set(each)) == 1 else LISTED if LISTED in each else CALLERS)
            for key, each in found.items()
        }


def test_every_write_of_an_agent_comes_after_the_audit_lock() -> None:
    """The guard of ADR-4880's order: the statements of the source that lock or change an agent's row are those of
    `AGENT_WRITES`, each after the audit lock as it says there. A new one fails until its order is looked at."""
    graph = AgentOrder(SOURCE)
    assert graph.writes(AGENT_ROOTS) == AGENT_WRITES
    assert graph.unordered(AGENT_ROOTS) == []
    for root in AGENT_ROOTS:
        assert root in graph.spans, root
        assert graph.unordered(set(AGENT_ROOTS) - {root}), f"{root} is proven without its entry"


def test_the_scan_of_the_agents_finds_a_row_taken_before_the_audit_lock(tmp_path: Path) -> None:
    """The scan itself: a lock before the audit lock, also through a join, a share and a helper, and a plain update;
    none of another table whose name begins alike, and none where the audit lock comes first."""
    (tmp_path / "agents.py").write_text(
        "def first(c):\n"
        '    c.execute("SELECT 1 FROM hub.agent WHERE id = %s FOR UPDATE", (x,))\n'
        "    c.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))\n"
        "def shared(c):\n"
        '    c.execute("SELECT 1 FROM hub.agent a JOIN hub.session s ON true FOR SHARE OF a", (x,))\n'
        "def other(c):\n"
        '    c.execute("SELECT 1 FROM hub.agent a JOIN hub.session s ON true FOR SHARE OF s", (x,))\n'
        '    c.execute("UPDATE hub.agent_proof SET voided_at = %s", (x,))\n'
        "def helper(c):\n"
        '    c.execute("DELETE FROM hub.agent WHERE id = %s", (x,))\n'
        "def early(c):\n"
        "    helper(c)\n"
        "    c.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))\n"
        "def after(c):\n"
        "    c.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))\n"
        '    c.execute("UPDATE hub.agent SET state = 1 WHERE id = %s", (x,))\n'
        "    under(c)\n"
        "def under(c):\n"
        '    c.execute("UPDATE hub.agent SET state = 2 WHERE id = %s", (x,))\n',
        encoding="utf-8",
    )
    graph = AgentOrder(tmp_path)
    assert graph.unordered(()) == ["agents.py:2", "agents.py:5", "agents.py:10"]
    assert graph.writes(()) == {
        ("agents.py", "first"): (1, LISTED),
        ("agents.py", "shared"): (1, LISTED),
        ("agents.py", "helper"): (1, LISTED),
        ("agents.py", "after"): (1, OWN),
        ("agents.py", "under"): (1, CALLERS),
    }


def test_the_order_scan_finds_a_write_before_the_audit_lock(tmp_path: Path) -> None:
    """The scan itself, on the forms of the hub: a write before the lock, a helper called before it or by reference,
    a constant named before it; and none where the lock comes first, also through a helper or on the same line."""
    (tmp_path / "locks.py").write_text(
        "def lock_task(c, task):\n"
        "    c.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))\n"
        '    return c.execute("SELECT id FROM hub.task WHERE id = %s FOR NO KEY UPDATE", (task,))\n'
        "def lock_session(c, session):\n"
        '    return c.execute("SELECT id FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (session,))\n',
        encoding="utf-8",
    )
    (tmp_path / "writes.py").write_text(
        "from agent_hub import locks\n"
        "from agent_hub.locks import lock_task\n"
        '_TOUCH = "UPDATE hub.task SET last_activity_at = now() WHERE id = %s"\n'
        "def early(c, task):\n"
        '    c.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", (1, 2))\n'
        "    lock_task(c, task)\n"
        "def helper(c, task):\n"
        "    c.execute(_TOUCH, (task,))\n"
        "def unlocked(c, task):\n"
        "    helper(c, task)\n"
        "def locked(c, task, session):\n"
        "    lock_task(c, task), locks.lock_session(c, session)\n"
        "    helper(c, task)\n"
        "def late(c, session):\n"
        "    locks.lock_session(c, session)\n"
        "HANDLERS = {'x': late}\n"
        "def kept(c, task):\n"
        "    c.execute(TRY_AUDIT_LOCK, (AUDIT_LOCK,))\n"
        "    c.execute(\n"
        '        "SELECT t.id FROM hub.task t JOIN hub.org o ON o.id = t.org_id"\n'
        '        " WHERE t.id = %s FOR NO KEY UPDATE OF t SKIP LOCKED", (task,))\n'
        "def other(c, task):\n"
        '    c.execute("SELECT 1 FROM hub.agent a JOIN hub.session s ON s.id = a.session_id FOR UPDATE OF a")\n'
        '    c.execute("UPDATE hub.task_follow SET state = 1 WHERE task_id = %s", (task,))\n'
        "def removed(c, session):\n"
        '    c.execute("DELETE FROM hub.session WHERE id = %s", (session,))\n'
        '_BASE = "SELECT 1 FROM hub.credential c"\n'
        "_DERIVED = (\n"
        '    _BASE + " CROSS JOIN (SELECT id"\n'
        '    " FROM hub.task) t FOR NO KEY UPDATE"\n'
        ")\n"
        "def derived(c):\n"
        "    c.execute(_DERIVED)\n"
        '    c.execute("SELECT 1 FROM hub.credential c CROSS JOIN (SELECT id"\n'
        '              " FROM hub.session) s FOR UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c WHERE c.id = (SELECT t.id FROM hub.task t) FOR UPDATE")\n'
        '_OPENED = "SELECT 1 FROM ((SELECT id"\n'
        '_HALF = "SELECT 1 FROM hub.credential c WHERE c.id IN (SELECT id"\n'
        "def placed(c, inner):\n"
        '    c.execute(_OPENED + " FROM hub.task) t JOIN hub.credential c ON true) FOR NO KEY UPDATE")\n'
        '    c.execute(f"SELECT 1 FROM hub.credential c JOIN ({inner}) t ON true FOR NO KEY UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN"  # the tasks\n'
        '              " (SELECT id FROM hub.task) t ON true FOR NO KEY UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR UPDATE OF"\n'
        '              " t", (x,))\n'
        '    c.execute(_HALF + " FROM hub.task) FOR NO KEY UPDATE")\n'
        '    c.execute(f"SELECT 1 FROM hub.credential c WHERE c.id IN ({inner}) FOR NO KEY UPDATE")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR UPDATE OF"\n'
        '              " c", (x,))\n'
        "_NAMED = (\n"
        '    "SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR NO KEY UPDATE OF t"\n'
        ")\n"
        '"""The rows of an `OF` list whose constant has a docstring."""\n'
        "def scoped(c, kind):\n"
        '    c.execute("SELECT 1 FROM (SELECT id FROM hub.credential) t WHERE EXISTS (SELECT 1 FROM hub.task t"\n'
        '              " WHERE t.id = %s FOR NO KEY UPDATE OF t)", (x,))\n'
        '    c.execute(f"SELECT 1 FROM hub.org o JOIN (SELECT c.id FROM hub.credential c, {kind} k) t"\n'
        '              " ON true FOR NO KEY UPDATE OF t")\n'
        '    c.execute("SELECT 1 FROM (SELECT id FROM hub.task) t WHERE EXISTS (SELECT 1 FROM hub.credential t"\n'
        '              " WHERE t.id = %s FOR NO KEY UPDATE OF t)", (x,))\n'
        '    c.execute(f"SELECT 1 FROM hub.org o JOIN (SELECT c.id FROM hub.credential c WHERE EXISTS"\n'
        '              f" (SELECT 1 FROM {kind})) t ON true FOR NO KEY UPDATE OF t")\n'
        "def tripled(c, kind):\n"
        '    c.execute("""\n'
        "        SELECT id FROM hub.task WHERE id = %s FOR NO KEY UPDATE\n"
        '    """, (x,))\n'
        '    c.execute("SELECT 1 FROM (SELECT id FROM hub.credential) held WHERE EXISTS (SELECT 1 FROM hub.task held"\n'
        '              " WHERE held.id = %s FOR NO KEY UPDATE OF held)", (x,))\n'
        '    c.execute("SELECT 1 FROM hub.org o JOIN ({}) t ON true FOR NO KEY UPDATE".format(kind))\n'
        '    c.execute("SELECT 1 FROM hub.org o JOIN (%s) t ON true FOR NO KEY UPDATE" % kind)\n'
        '    c.execute("""SELECT c.id\n'
        "        FROM hub.credential c JOIN hub.task t ON t.id = c.task_id\n"
        '        WHERE c.id = %s FOR NO KEY UPDATE OF c""", (x,))\n'
        '    c.execute(f"SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR NO KEY UPDATE OF {kind}")\n'
        '    c.execute("SELECT 1 FROM hub.credential c JOIN hub.task t ON true FOR NO KEY UPDATE OF c, t")\n'
        '    c.execute("SELECT 1 FROM hub.org o JOIN ({_KNOWN}) t ON true FOR NO KEY UPDATE".format(_KNOWN=kind))\n'
        '_KNOWN = "SELECT id FROM hub.credential"\n'
        "def touched(c, task):\n"
        '    c.execute("UPDATE hub.task SET state = 1 WHERE id = %s", (task,))\n',
        encoding="utf-8",
    )
    (tmp_path / "starts.py").write_text(  # an import over several lines is no use of `touched`
        "from agent_hub.locks import lock_task\n"
        "from agent_hub.writes import (\n"
        "    touched,\n"
        ")\n"
        "def start(c, task):\n"
        "    lock_task(c, task)\n"
        "    touched(c, task)\n",
        encoding="utf-8",
    )
    graph = LockOrder(tmp_path)
    # `early` updates before its lock; `helper` is called by `unlocked` too; `lock_session` by `late`, which only a
    # table names; `removed` deletes a session's row without the lock; `derived` locks the rows of a derived table,
    # through a constant and by itself, and none of the scalar subquery; `placed` locks through a constant that ends
    # inside a parenthesis, a derived table of a local text, one after a comment and one an `OF` names a line later;
    # `scoped` locks a task whose alias an outer derived table has too, and a derived table that is shown in part;
    # `tripled` locks in a text in triple quotes, by a long alias, in tables filled at run time, by an `OF` name given
    # at run time and by the second name of an `OF` list; `touched` is called after the lock alone
    lines = (3, 5, 26, 30, 35, 40, 41, 43, 44, 51, 56, 58, 65, 68, 69, 70, 74, 75, 76)
    writes = [f"writes.py:{line}" for line in lines]
    assert graph.unordered(()) == ["locks.py:5", *writes]
    assert graph.unordered([("writes.py", "late")]) == writes


def test_an_insert_that_names_a_held_task_never_waits(ops: Ops) -> None:
    """The cycle itself with real rows: a writer holds the task (`lock_task`) and has updated it; a second transaction
    inserts a row whose foreign key names the task (`hub.pr_involvement`, as the device's route) without waiting."""
    task, session = ops.session()
    row: Any = ops.desk.rows("SELECT wg_id FROM hub.task WHERE id = %s", task)[0]
    with ops.hub.pool.connection() as writer, writer.transaction():
        assert taskstate.lock_task(writer, task) is not None
        writer.execute("UPDATE hub.task SET last_activity_at = now() WHERE id = %s", (task,))
        with ops.hub.pool.connection() as other, other.transaction():
            other.execute("SET LOCAL lock_timeout = '2s'")  # a regression raises LockNotAvailable, it never hangs
            other.execute(
                "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at,"
                " created_at) VALUES (gen_random_uuid(), %s, 1, %s, %s, %s, 'read', %s, now(), now())",
                (row[0], "A" * 43, task, session, "A" * 379),  # the forms the checks of `tag` and `sealed` ask for
            )
            raise psycopg.Rollback()  # the row was inserted beside the writer; nothing of it stays


def _answered_while_the_audit_lock_is_held(ops: Ops, request: Any) -> Any:
    """`request` in a thread of its own while another transaction holds the global audit lock: its result once it
    answered within 10 s, a failure when it waited for the lock. A regression never hangs the test: the holder lets the
    lock go before the thread is waited for.

    `request` is sent once before, without the holder: an unchanged write leaves the write log's row `request.write`
    (`agent_hub.http.writelog`, ADR-063 section 1), whose first row of a key is appended in a transaction of its own
    after the route's and waits for the audit lock; the repeats of the key in its window are only counted
    (`agent_hub.http.readlog`). So the held lock meets only the route's own transaction."""
    first = request()
    assert first.status_code == 200, first.text
    with ThreadPoolExecutor(max_workers=1) as worker:
        with ops.hub.pool.connection() as holder, holder.transaction():
            holder.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            answer = worker.submit(request)
            done, _pending = wait([answer], timeout=10)
        assert done, "the request waited for the global audit lock"
        return answer.result()


def test_a_repeated_watch_takes_no_audit_lock(ops: Ops) -> None:
    """Review 2 of #2562: a repeated `PUT /v1/tasks/{task}/watch` (and `DELETE` of a watch that is not there) changes
    nothing and is answered from its read before the global audit lock and the task's row
    (`agent_hub.watchers.routes._own`), so it answers while another transaction holds that lock."""
    task, _session = ops.session()
    browser = ops.scene.writer.browser
    assert browser.put(f"/v1/tasks/{task}/watch", json={}).status_code == 200  # a change: watched from now on
    response = _answered_while_the_audit_lock_is_held(ops, lambda: browser.put(f"/v1/tasks/{task}/watch", json={}))
    assert (response.status_code, response.json()) == (200, {"task_id": task, "watching": True})
    assert browser.delete(f"/v1/tasks/{task}/watch").status_code == 200  # a change: not watched any more
    response = _answered_while_the_audit_lock_is_held(ops, lambda: browser.delete(f"/v1/tasks/{task}/watch"))
    assert (response.status_code, response.json()) == (200, {"task_id": task, "watching": False})


def test_deleting_a_mode_that_is_off_takes_no_audit_lock(ops: Ops) -> None:
    """Review 2 of #2562: `DELETE /v1/tasks/{task}/modes/{mode}` of a mode that is off changes nothing and is answered
    before the global audit lock and the task's row (`agent_hub.modes.routes.delete_task_mode`), so it answers while
    another transaction holds that lock."""
    task, _session = ops.session()
    browser = ops.scene.writer.browser
    response = _answered_while_the_audit_lock_is_held(ops, lambda: browser.delete(f"/v1/tasks/{task}/modes/test"))
    assert (response.status_code, response.json()) == (200, {})
    assert ops.desk.rows("SELECT count(*) FROM hub.task_mode WHERE task_id = %s", task) == [(0,)]


def test_a_supervision_step_with_nothing_to_decide_takes_no_lock(ops: Ops) -> None:
    """Review 1 of #2562, B2: `supervision.store.step` decides first without a lock (`_decision`); a task with nothing
    to decide takes neither the global audit lock nor its row, so another writer takes the row at once."""
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415
    from agent_hub.supervision import store as supervision  # noqa: PLC0415

    task, _session = ops.session()
    with ops.hub.pool.connection() as job, job.transaction():
        assert supervision.step(job, UUID(task), ops.hub.clock(), Effects()) is None
        assert Steps({job.info.backend_pid}).locks(ops) == (0, 0)  # no audit lock held, none waited for
        assert _probe(ops, f"SELECT 1 FROM hub.task WHERE id = %s {taskstate.ROW_LOCK}", task)  # the row is free
