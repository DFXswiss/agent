"""The row lock of a task and a session (`agent_hub.sessions.taskstate.ROW_LOCK`, the deadlocks of 2026-12-17): every
writer locks these rows `FOR NO KEY UPDATE`, never `FOR UPDATE`, so an insert that names the row - whose foreign key
holds it `FOR KEY SHARE` until its commit and which then waits for the global audit lock - never waits for a writer
that holds the audit lock, and that writer never waits for it. The one exception is a write of a task's `rank`, a key:
a board move and `PUT /v1/tasks/{task}/fields` with `rank` take `FOR UPDATE` of the moved task and of a spread's
neighbours (`KEY_WRITES`, `taskstate.KEY_LOCK`), as their update would anyway - without waiting, under the audit lock.

The order of the audit lock and the task rows (`taskstate`, module docstring; the deadlocks of 2026-12-22 to
2026-12-24): the audit lock first, then the rows, so no writer waits for the audit lock while it holds a task's row -
on a real PostgreSQL with the production cycle, and in the source (`TASK_ROW_LOCKS`).

The rule twice: in the source (no other statement of the hub takes `FOR UPDATE` of `hub.task` or `hub.session`), and
on a real PostgreSQL (a writer's lock and the updates the writers make leave a foreign key's share free, and still
exclude the next writer; no writer but those of `rank` updates a column a foreign key could reference). The source
cannot show an update that upgrades a held lock by changing a key: `boards/test_lock_order.py` races the single move."""

from __future__ import annotations

import ast
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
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
GUARDED = frozenset({"task", "session"})
"""The tables whose rows no statement locks `FOR UPDATE`."""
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
name `taskstate.KEY_ROWS` (`TASK_ROW_LOCKS`)."""
_SUFFIX = 'suffix = " FOR UPDATE" if lock else ""'
SEEN: dict[tuple[str, str], str] = {
    ("auth/passkeys_manage.py", _SUFFIX): "passkey",
    # ADR-1433: a person's merge order, read again locked before it ends (`read` is a local statement)
    (
        "automerge/orders.py",
        'row = cast(tuple[Any, ...], connection.execute(f"{read} FOR UPDATE", (order_id, wg)).fetchone())'
        "  # never deleted",
    ): "auto_merge_order",
    # ADR-849: a deploy target's row lock for the appends of its mailbox (`load(..., lock=True)`)
    ("deploy/targets.py", _SUFFIX): "deploy_target",
    # ADR-1660: a live merge manager, read again locked before it ends (`found` is a local statement)
    ("merging/managers.py", 'row = connection.execute(found + " FOR UPDATE", (manager_id, org)).fetchone()'): (
        "merge_manager"
    ),
    ("boards/store.py", 'held = _row(connection, board, " FOR UPDATE")'): "board",
    ("boards/store.py", 'stored = {row[0]: row for row in _columns(connection, board, " FOR UPDATE")}'): "board_column",
    (
        "credentials/records.py",
        'connection.execute(f"SELECT 1 FROM {table} WHERE id = %s FOR UPDATE", (owner,))',
    ): "org",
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
named at run time (`credentials.records.lock_owner`: `hub.org` or `hub.principal`) - each with the table the helper
reads; any other clause without a table fails the scan, so a new form is looked at once."""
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
_LOCK = re.compile(r"\bFOR UPDATE\b(?: OF ([\w, ]+?))?(?= SKIP| NOWAIT|\)|\"|$)")
_TABLE = re.compile(
    r"\bhub\.(\w+)(?:\s+(?:AS\s+)?(?!WHERE|ON|JOIN|SET|ORDER|LEFT|USING|FOR|GROUP|LIMIT)([a-z]\w{0,3})\b)?"
)
_CODE = re.compile(r"^\s*(?:f?\"|\+ |.*\bexecute\(|.*= f?\"|.*\(f?\")")
"""A line that continues an SQL text upwards (a string literal, a concatenation, the call that starts it)."""


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def _text(node: ast.AST, constants: dict[str, str]) -> str | None:
    """The SQL text of a constant's value: a string, the literal parts of an f-string, a sum of them, a constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [part.value for part in node.values if isinstance(part, ast.Constant)]
        return " ".join(part for part in parts if isinstance(part, str))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left, constants), _text(node.right, constants)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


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


def _statement(lines: list[str], index: int) -> str:
    """The code a lock clause's line ends: the lines from the one that starts the statement to the clause's line."""
    start = index
    while start > 0 and index - start < 15 and _CODE.match(lines[start - 1]) and "execute(" not in lines[start]:
        start -= 1
    return " ".join(line.strip() for line in lines[start : index + 1])


_GROUP = re.compile(r"\([^()]*\)")
UNKNOWN = "?"
"""The table of a lock clause the scan cannot resolve (no table before it, or an `OF` name it does not find)."""


def _locked(head: str, of: str | None) -> set[str]:
    """The tables a lock clause locks, read from the SQL before it (`head`): those of its `OF` list, else every table
    there; `UNKNOWN` for what it cannot resolve. A closed parenthesis is left out (a subquery, `EXISTS (SELECT ...)`):
    `FOR UPDATE` locks only the rows of the statement's own `FROM`."""
    while (shorter := _GROUP.sub(" ", head)) != head:
        head = shorter
    aliases: dict[str, str] = {}
    for table, alias in _TABLE.findall(head):
        aliases[table] = table
        if alias:
            aliases[alias] = table
    if of is None:
        return set(aliases.values()) or {UNKNOWN}
    return {aliases.get(name.strip(), UNKNOWN) for name in of.split(",")}


def offenders(
    root: Path = SOURCE, exempt: frozenset[str] = EXEMPT, keys: dict[tuple[str, str], str] | None = None
) -> list[str]:
    """Every `file:line` of the hub's code (but `exempt`) whose statement locks a row of `GUARDED` `FOR UPDATE`, or
    whose locked table the scan cannot tell (not listed in `SEEN`). Every code line counts, not docstrings and
    comments; module constants a statement names are read as their SQL (`_TASK + " FOR UPDATE"`)."""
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
            code = stripped.split("  # ")[0]
            if (name, stripped) in (KEY_WRITES if keys is None else keys):
                continue
            if _STRENGTH.search(code) and (name, stripped) not in STRENGTHS:
                found.append(f"{name}:{index + 1}")
            for clause in _LOCK.finditer(code):
                statement = _statement(lines, index)
                head = statement[: len(statement) - len(stripped)] + code[: clause.start()]
                named = [constants[word] for word in re.findall(r"\b\w+\b", head) if word in constants]
                tables = _locked(" ".join([*named, head]), clause.group(1))
                if (name, stripped) in SEEN:
                    tables = {SEEN[(name, stripped)]}
                if tables & (GUARDED | {UNKNOWN}):
                    found.append(f"{name}:{index + 1}")
    return found


def test_no_statement_locks_a_task_or_a_session_for_update() -> None:
    assert taskstate.ROW_LOCK == "FOR NO KEY UPDATE"
    assert taskstate.KEY_LOCK == "FOR UPDATE"
    assert offenders() == []
    seen = offenders(keys={})  # the scan sees every deliberate lock of `KEY_WRITES`, one per entry
    assert len(seen) == len(KEY_WRITES)
    assert {entry.split(":")[0] for entry in seen} == {name for name, _line in KEY_WRITES}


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
        '    c.execute(f"{_TASK} FOR UPDATE", (x,))\n',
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
        "    # a comment that says hub.task is held FOR UPDATE\n",
        encoding="utf-8",
    )
    # bad.py: plain, `OF` an alias over lines, a join without `OF`, a module constant, a lock passed to a helper (no
    # table to see), an `OF` name the scan cannot resolve, a strength given at run time, a lock after a local variable
    # (no table to see, the form of develop's merging package) and after a module constant of a task; good.py also locks
    # after a module constant of another table (`merging.freeze._ONE`), which the scan reads as that table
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
    " WHERE locktype = 'advisory' AND classid = 0 AND objid = %s AND objsubid = 1"
    " AND database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database())"
)
"""The holders and the waiters of the global audit lock in the test's own database (a single `bigint` key: `classid`
0, `objid` the key, `objsubid` 1)."""


def _audit_locks(ops: Ops) -> tuple[int, int]:
    """The holders and the waiters of the global audit lock now (`_AUDIT_LOCKS`)."""
    [(holders, waiters)] = ops.desk.rows(_AUDIT_LOCKS, AUDIT_LOCK)
    return int(holders), int(waiters)


def _until(ops: Ops, done: Any) -> None:
    """Poll `done` (a read of `pg_locks`) every 20 ms for at most 10 s - no fixed sleep: each step goes on once the
    database shows the state it waits for."""
    deadline = time.monotonic() + 10
    while not done() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert done(), _audit_locks(ops)


def test_no_writer_waits_for_the_audit_lock_while_it_holds_a_task_row(
    checkpoints: Checkpoints, ops: Ops, monkeypatch: pytest.MonkeyPatch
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
    so a regression deadlocks on every run."""
    from agent_hub.operations import register as registration  # noqa: PLC0415
    from tests.platform.hub.contexts.test_pr_watch import item, report, scene  # noqa: PLC0415

    scene(checkpoints)  # the report's link, of a task of its own
    task, session = ops.session()  # the task of the transition and of the registration
    body = ops.request(session)
    gate = {"open": False}
    checked = registration._check_header

    def held_open(*args: Any) -> None:
        """B, right after its audit lock: on only once A and C wait for that lock (the production order)."""
        checked(*args)
        if not gate["open"]:
            gate["open"] = True
            _until(ops, lambda: _audit_locks(ops)[1] >= 2)

    def transition() -> None:
        """C: the locks of `transitions.apply` - the task, its session, then the audit lock of its audit rows."""
        with ops.hub.pool.connection() as writer, writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '20s'")  # a regression fails, it never hangs
            assert taskstate.lock_task(writer, task) is not None
            writer.execute(f"SELECT id FROM hub.session WHERE id = %s {taskstate.ROW_LOCK}", (session,))
            writer.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))

    monkeypatch.setattr(registration, "_check_header", held_open)
    with ThreadPoolExecutor(max_workers=3) as worker:
        registering = worker.submit(ops.register, body)
        _until(ops, lambda: _audit_locks(ops) == (1, 0))  # B holds the audit lock
        reporting = worker.submit(report, checkpoints, item())
        _until(ops, lambda: _audit_locks(ops) == (1, 1))  # A waits for it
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
    with ThreadPoolExecutor(max_workers=1) as worker:
        with ops.hub.pool.connection() as holder, holder.transaction():
            holder.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))

            def writer() -> bool:
                with ops.hub.pool.connection() as connection, connection.transaction():
                    connection.execute("SET LOCAL lock_timeout = '20s'")
                    assert taskstate.lock_task(connection, task) is not None
                    return _audit_locks(ops) == (1, 0)  # it holds the audit lock now, nobody waits

            writing = worker.submit(writer)
            _until(ops, lambda: _audit_locks(ops) == (1, 1))  # the writer waits for the audit lock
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
        assert _audit_locks(ops) == (1, 0)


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


_SKIPPED = '" FOR NO KEY UPDATE SKIP LOCKED",'
_HELD_HERE = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE pid = pg_catalog.pg_backend_pid()"
    " AND locktype = 'advisory' AND classid = 0 AND objid = %s AND objsubid = 1 AND granted)"
)
"""Whether the transaction of the connection holds the global audit lock already."""


def test_the_audit_lock_a_task_writer_now_holds_longer(
    checkpoints: Checkpoints, ops: Ops, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cost of the order (ADR-1191): a writer that took the audit lock only for its first audit row now holds it
    from its task lock on. Measured on the paths of the production cycle with the hub's own code: for every
    `taskstate.lock_tasks_sent` whose transaction did not hold the audit lock yet, the time from that call to the
    transaction's first append to the chain (`audit.chain._append`) - the hold the order adds; a call under a held
    audit lock adds nothing. The figures are printed (`audit-hold`); the bound of ADR-1191 is on statements, which
    this changes by one advisory lock per such call."""
    from agent_hub.audit import chain  # noqa: PLC0415
    from tests.platform.hub.contexts.test_pr_watch import item, report, scene  # noqa: PLC0415

    starts: dict[int, float] = {}
    added: list[float] = []
    held = {"before": 0}
    sent, append = taskstate.lock_tasks_sent, chain._append

    def timed_sent(connection: Any, task_ids: Any, **options: Any) -> Any:
        if connection.execute(_HELD_HERE, (AUDIT_LOCK,)).fetchone()[0]:
            held["before"] += 1
        else:
            starts.setdefault(id(connection), time.perf_counter())
        return sent(connection, task_ids, **options)

    def timed_append(connection: Any, rows: Any, **options: Any) -> Any:
        start = starts.pop(id(connection), None)
        if start is not None:
            added.append(time.perf_counter() - start)
        return append(connection, rows, **options)

    scene(checkpoints)
    task, session = ops.session()
    monkeypatch.setattr(taskstate, "lock_tasks_sent", timed_sent)
    monkeypatch.setattr(chain, "_append", timed_append)
    flows: dict[str, Callable[[], object]] = {
        "registration": lambda: ops.decide(session),
        "pr-watch report": lambda: report(checkpoints, item()),
        "session transition": lambda: ops.outbox.push(
            ops.outbox.transition(ops.outbox.position() + 1, session, "idle")
        ),
        "operation result": lambda: ops.finish(ops.decide(session)[0]),
    }
    lines = []
    for name, flow in flows.items():
        starts.clear()
        added.clear()
        held["before"] = 0
        flow()
        figures = sorted(added)
        top = f"{figures[-1] * 1000:.2f}" if figures else "-"
        lines.append(
            f"audit-hold {name}: added={len(figures)} max_ms={top}"
            f" under_held_lock={held['before']} without_append={len(starts)}"
        )
    with capsys.disabled():
        print("\n" + "\n".join(lines))
    assert task


TASK_ROW_LOCKS: dict[tuple[str, str], str] = {
    ("boards/ranks.py", 'f"SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id {KEY_ROWS}",'): (
        "a spread's neighbours (`lock_neighbours`): `WAIT_AUDIT_LOCK` right before, then without waiting"
    ),
    (
        "boards/ranks.py",
        'connection.execute(f"SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id {KEY_ROWS}", (ids,))',
    ): "a spread's neighbours where they are written (`store_neighbours`): `WAIT_AUDIT_LOCK` right before",
    (
        "boards/ranks.py",
        'f"SELECT {_ROW}, rank FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id {KEY_ROWS}", (list(tasks),)',
    ): "the moved tasks of `POST /v1/tasks/rank` (`move_many`): the rank lock, `WAIT_AUDIT_LOCK`, these rows",
    ("capacity/marks.py", _SKIPPED): "`expire`: `try_audit_lock` first, the job never waits",
    (
        "capacity/rebalance.py",
        'task = connection.execute(_TASK + f" {ROW_LOCK} SKIP LOCKED", (task_id,)).fetchone()',
    ): "`_locked`: `try_audit_lock` first, the job never waits",
    ("capacity/starts.py", _SKIPPED): "`_lock_owner`: the work start holds the audit lock before (its lock order)",
    (
        "capacity/stuck.py",
        'row = connection.execute(f"SELECT id FROM hub.task WHERE id = %s {ROW_LOCK} SKIP LOCKED",'
        " (task_id,)).fetchone()",
    ): "`clear_stale`: `try_audit_lock` first",
    ("contexts/watch.py", 'f"SELECT 1 FROM hub.task WHERE id = %s FOR {strength} SKIP LOCKED", (task_id,)'): (
        "`_task_free`: `TRY_AUDIT_LOCK` right before (the report holds it from `_lock`; the open-pull guard and the"
        " coordinator's wake leave a held one to the next pass), or the sweep of `autofix.wake` tries it later"
        " (`audit_tried`)"
    ),
    ("contexts/watch.py", 'f" (SELECT true FROM hub.task f WHERE f.id = t.id {ROW_LOCK} SKIP LOCKED) IS NOT NULL,"'): (
        "`_START_FACTS`: a probe that never waits (`SKIP LOCKED`), in a savepoint `_startable` rolls back, so it keeps"
        " no row; the report takes its audit lock before any row it keeps (`_lock`)"
    ),
    ("failover/sweep.py", _SKIPPED): "`_task`: `handle` and `resume` take the audit lock first",
    ("failover/watchdog.py", _SKIPPED): "`_locked`: `handle` takes the audit lock first",
    ("sessions/overflow.py", _SKIPPED): "`_locked`: `handle` takes the audit lock first",
    ("supervision/store.py", 'tried = f"SELECT 1 FROM hub.task WHERE id = %s {ROW_LOCK} SKIP LOCKED"'): (
        "`step`: `TRY_AUDIT_LOCK` right before - the job never waits, a held audit lock is the next pass's"
    ),
    (
        "workflows/moves.py",
        'f" AND org_id = %s FOR NO KEY UPDATE {wait}) UPDATE hub.task t SET status_id = %s, status_at = %s FROM held"',
    ): "`_move`, a step of a move: `WAIT_AUDIT_LOCK` right before, bounded by the step's `lock_timeout`",
    ("workplan/store.py", '" WHERE sprint_id = %s ORDER BY id FOR NO KEY UPDATE",'): (
        "`_members`: `WAIT_AUDIT_LOCK` right before"
    ),
    ("workplan/task_fields.py", '" FOR NO KEY UPDATE OF t",'): (
        "the sub-tasks that follow a task into its sprint: in the fields route after `lock_task` took the audit lock"
    ),
}
"""Every statement of the hub outside `sessions/taskstate.py` that locks a row of `hub.task` itself (filled below),
each with where it takes the global audit lock before it - the one order of `agent_hub.sessions.taskstate`: the
audit lock, then the task rows. A new one fails `test_every_task_row_lock_comes_after_the_audit_lock` until it is
listed here with its reason."""
_TASK_ROW_CLAUSE = re.compile(
    r"(?:\bFOR (?:NO KEY )?UPDATE\b|\{(?:taskstate\.)?(?:ROW_LOCK|KEY_ROWS|KEY_LOCK)\}|\bFOR \{\w+\})"
    r"(?: OF ([\w, ]+?))?(?= SKIP| NOWAIT| \{\w+\}|\)|\"|$|,)"
)


def task_row_locks(root: Path = SOURCE) -> list[tuple[str, str]]:
    """`(file, line)` of every lock clause of the hub's code (but `sessions/taskstate.py`) whose statement locks rows
    of `hub.task` - `FOR UPDATE`, `FOR NO KEY UPDATE`, `ROW_LOCK`, `KEY_ROWS`, `KEY_LOCK`, a strength given at run
    time -, read as `offenders` reads a statement (its `OF` list, module constants, no docstrings or comments)."""
    found: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        name = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        if name == "sessions/taskstate.py" or "hub.task" not in source:
            continue
        constants, prose = _module(source)
        lines = source.splitlines()
        for index, line in enumerate(lines):
            stripped = line.strip()
            if index + 1 in prose or stripped.startswith("#"):
                continue
            code = stripped.split("  # ")[0]
            for clause in _TASK_ROW_CLAUSE.finditer(code):
                statement = _statement(lines, index)
                head = statement[: len(statement) - len(stripped)] + code[: clause.start()]
                named = [constants[word] for word in re.findall(r"\b\w+\b", head) if word in constants]
                if "task" in _locked(" ".join([*named, head]), clause.group(1)):
                    found.append((name, stripped))
    return found


def test_every_task_row_lock_comes_after_the_audit_lock() -> None:
    """The guard of the one lock order: `taskstate.lock_tasks_sent` takes the audit lock right before the rows, and
    every other statement that locks a task's row is listed in `TASK_ROW_LOCKS` with where its transaction took the
    audit lock first (or only tries it, which never waits)."""
    assert sorted(set(task_row_locks())) == sorted(TASK_ROW_LOCKS)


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
