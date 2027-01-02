"""U-HUB-storage (E-66): what the hub deletes or overwrites is kept (`agent_hub.storage.history`, migrations
`20261210092540_row_history` and `20261210092541_removed_archives`).

- the catalog: the triggers of `hub.keep_row()` equal `HISTORY`, every archive twin equals its live table, and every
  table of the schema is in exactly one of `HISTORY`, `ARCHIVED`, `EXEMPT`, the append-only tables or the keep tables;
- the static guard: every `DELETE FROM hub.<t>`, `ON CONFLICT ... DO UPDATE` and `SET <col> = NULL` of `src/agent_hub`
  names a table that `HISTORY` (for that operation and column), `ARCHIVED` or `EXEMPT` covers;
- the trigger itself on real rows: what an update and a delete keep, the selection kinds, secrets and digests;
- the keep tables refuse every change, for the owner as well, and the writer may only read them.
"""

from __future__ import annotations

import ast
import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from agent_hub.mailboxes import store as mailboxes_store
from agent_hub.sessions.child_retry import KEEP_REASON_SQL
from agent_hub.storage import history
from agent_hub.storage.history import (
    ARCHIVED,
    CLASSES,
    EXEMPT,
    HISTORY,
    KEEP_TABLES,
    RESOLVED_KINDS,
    SEL_KINDS,
    Kept,
)
from agent_hub.subscriptions import store as subscriptions_store
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.subscription_addresses import KINDS, SEALED

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / "src" / "agent_hub"
Connection = psycopg.Connection[Any]

# --- the catalog ---------------------------------------------------------------------------------------------------


def _tables(connection: Connection) -> set[str]:
    rows = connection.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def _triggers(connection: Connection, function: str) -> dict[tuple[str, str], tuple[int, tuple[str, ...], str]]:
    rows = connection.execute(
        "SELECT c.relname, t.tgname, t.tgtype, t.tgargs, t.tgnargs, pg_get_triggerdef(t.oid) FROM pg_trigger t"
        " JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hub' AND p.proname = %s",
        (function,),
    ).fetchall()
    found = {}
    for table, name, kind, raw, count, definition in rows:
        arguments = tuple(part.decode() for part in bytes(raw).split(b"\0")[:count])
        found[(str(table), str(name))] = (int(kind), arguments, str(definition))
    return found


def _columns(connection: Connection, table: str) -> list[tuple[str, str, bool]]:
    rows = connection.execute(
        "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull FROM pg_attribute a"
        " WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum",
        (f"hub.{table}",),
    ).fetchall()
    return [(str(name), str(kind), bool(notnull)) for name, kind, notnull in rows]


def _events(kept: Kept) -> int:
    # tgtype bits: 1 row, 2 before (absent: after), 8 delete, 16 update
    before = 2 if kept.timing == "BEFORE" else 0
    return 1 | before | (8 if kept.covers_delete() else 0) | (16 if kept.covers_update() else 0)


CONDITION_LEAVES_OUT: dict[str, tuple[str, ...]] = {
    # 20261223113814_guest_link (#2235) fires on `enrolled_at` or `ended_at` alone and keeps `end_reason` as a watched
    # column: both writers (guestlink/store.py `_SUPERSEDE`, `_END`) set it only with `ended_at` from NULL, and the
    # check `(ended_at IS NULL) = (end_reason IS NULL)` ties the two, so no change of it passes the condition unseen
    "guest_link_history": ("end_reason",),
}
"""Watched columns a trigger's condition leaves out because a change of another watched column always comes with
theirs; the catalog keeps them watched, as the trigger's arguments do."""


def _changed_condition(name: str, kept: Kept) -> str:
    left_out = CONDITION_LEAVES_OUT.get(name, ())
    return replace(kept, watched=tuple(c for c in kept.watched if c not in left_out)).changed_condition()


def test_the_history_triggers_equal_the_catalog(owner: Connection) -> None:
    found = _triggers(owner, "keep_row")
    expected = {(table, f"{table}_{kept.suffix}"): kept for table, triggers in HISTORY.items() for kept in triggers}
    assert set(found) == set(expected)
    for (table, name), kept in expected.items():
        kind, arguments, definition = found[(table, name)]
        assert kind == _events(kept), name
        assert arguments == kept.arguments(), name
        if kept.when:
            literal = re.search(r"'[^']*'", kept.when)
            assert literal is not None
            assert f"WHEN ((old.{kept.when.split('.')[1].split(' ')[0]}" in definition, definition
            assert literal.group(0) in definition, definition
        elif kept.changed:
            # an update that changed a watched column, only for a trigger of updates alone (NEW is no delete's)
            assert kept.events == "UPDATE", name
            assert kept.watched, name
            assert f" FOR EACH ROW {_changed_condition(name, kept)} EXECUTE " in definition, definition
        else:
            assert " WHEN " not in definition, definition
            assert kept.changed_condition() == "", name
        assert kept.columns() <= {column for column, _, _ in _columns(owner, table)}, table
        for sel_kind, _ in kept.sel:
            assert sel_kind.startswith("=") or sel_kind in {*RESOLVED_KINDS, *SEL_KINDS}, (table, sel_kind)
            # `none` is the trigger's own result, and the choice of the one table of the platform alone whose rows go
            # into no export (ADR-4754)
            assert sel_kind != "none" or table == "alert_state", table
    # `hub` only where a table names it: the hub-wide tables (the community, ADR-069; the images of the VMs, ML-05; who
    # leads the CI controller, ADR-1316 P11a)
    hub_wide = {table for table, found in HISTORY.items() for kept in found for kind, _ in kept.sel if kind == "hub"}
    assert hub_wide == {
        "ci_controller",
        "community_member",
        "community_moderator",
        "community_request",
        "vm_image_build",
        "vm_image",
    }
    assert history.trigger_names()["credential"] == ("credential_history_rules", "credential_history")
    # only the credential records run before the change (their cascade children name their owner through them)
    assert {table for table, found in HISTORY.items() for kept in found if kept.timing != "AFTER"} == {"credential"}


def test_every_table_is_kept_exempt_or_append_only(owner: Connection) -> None:
    tables = _tables(owner)
    guards = _triggers(owner, "refuse_change")
    # append-only: a table with a guard of its deletes or its truncation (tgtype bits 8 and 32); a guard of updates
    # alone keeps a table of `EXEMPT` whose rows are never changed but deleted (ADR-1914 gap G6: the fold deletes a
    # report, nothing updates it)
    guarded = {table for table, _ in guards}
    append_only = {table for (table, _), (kind, _, _) in guards.items() if kind & (8 | 32)}
    updates_only = guarded - append_only
    assert updates_only == {"github_budget_report"}
    assert EXEMPT["github_budget_report"][0] == "owner-exception"
    groups = [set(HISTORY), set(ARCHIVED), set(EXEMPT), append_only - set(KEEP_TABLES), set(KEEP_TABLES)]
    assert set(KEEP_TABLES) <= append_only
    assert set().union(*groups) == tables
    assert sum(len(group) for group in groups) == len(tables)  # each table in exactly one
    assert {kind for kind, _ in EXEMPT.values()} <= set(CLASSES)
    assert all(reason for _, reason in EXEMPT.values())


def test_every_archive_twins_its_live_table(owner: Connection) -> None:
    removal = _triggers(owner, "context_object_removed")
    assert set(removal) == {("context_object", "context_object_removed")}
    for table in ARCHIVED:
        live = _columns(owner, table)
        archive = _columns(owner, f"{table}_removed")
        assert archive[:2] == [("removed_seq", "bigint", True), ("removed_at", "timestamp with time zone", True)]
        assert archive[2:] == [(name, kind, False) for name, kind, _ in live], table
        kind, arguments, _ = _triggers(owner, f"{table}_removed")[(table, f"{table}_removed")]
        assert (kind, arguments) == (1 | 8, ())  # after delete, for each row
        constraints = owner.execute(
            "SELECT contype FROM pg_constraint WHERE conrelid = %s::regclass ORDER BY contype",
            (f"hub.{table}_removed",),
        ).fetchall()
        assert constraints == [("p",)], table  # the primary key only: no foreign key, no check
        identity = owner.execute(
            "SELECT attidentity FROM pg_attribute WHERE attrelid = %s::regclass AND attname = 'removed_seq'",
            (f"hub.{table}_removed",),
        ).fetchone()
        assert identity == ("a",)
    definers = owner.execute(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'hub'"
        " AND p.prosecdef AND p.proconfig = ARRAY['search_path=pg_catalog, pg_temp'] ORDER BY 1"
    ).fetchall()
    assert {row[0] for row in definers} >= {"keep_row", *(f"{table}_removed" for table in ARCHIVED)}


# --- the static guard ----------------------------------------------------------------------------------------------

DELETE = re.compile(r"\bDELETE\s+FROM\s+hub\.(\w+)", re.IGNORECASE)
DYNAMIC_DELETE = re.compile(r"\bDELETE\s+FROM\s+hub\.\{", re.IGNORECASE)
UPSERT = re.compile(
    r"\bINSERT\s+INTO\s+hub\.(\w+)\b(?:(?!\bINSERT\s+INTO\b).)*?\bON\s+CONFLICT\b"
    r"(?:(?!\bINSERT\s+INTO\b)[^;])*?\bDO\s+UPDATE\b",
    re.IGNORECASE | re.DOTALL,
)
"""An insert with its own `DO UPDATE`; that of a later insert of the same statement belongs to the later one."""
UPDATE = re.compile(
    r"\bUPDATE\s+hub\.(\w+)\b(?:\s+(?:AS\s+)?\w+)?\s+SET\b(.*?)(?=\bWHERE\b|\bRETURNING\b|\bFROM\b|$)",
    re.IGNORECASE | re.DOTALL,
)
NULLED = re.compile(r"(\w+)\s*=\s*NULL\b", re.IGNORECASE)
NEVER_REMOVED = frozenset({"kept", "additive"})
DYNAMIC = {
    # the restore replaces the seeded rows of an empty database by exported ones (`TableRule.seeded`)
    "backup/restore.py": "seeded tables only",
    # `agent-hub reports-reset` deletes the six projection tables of the reports by name, each `projection` in
    # `EXEMPT` (ADR-906 section 7, migration 20261219174310_reports; the open E-66 deviation of KONZEPT part D)
    "reports/projection.py": "the six report projection tables only",
}
MANUAL_CLEANUP = {
    # the owner's manual cleanup (E-67: "Manuelles Löschen zum Aufräumen ist erlaubt"): `agent-hub storage-cleanup
    # --apply --class <name>` removes a named class of a keep table, as the owner, only by name; no job and no route
    # reaches it (task 01a2699c). The archives are named by a composed identifier, which the scan does not see.
    ("storage/classes.py", "delete", "row_history"),
}
UNWATCHED_ON_PURPOSE = {
    # the figures of a waiting start's last judgement (migration 20261229040702_work_start_refusals, 02-data-model.md
    # `held`): they move with every judgement, every 3 s, and are cleared with the reason they belong to, which the
    # history keeps; a device's own figures over time are in the metric series
    ("work_start", "held"),
    # when the hub looks at a ping again (migration 20261231071000_step_wake): it moves with every try and is cleared
    # when the next main session took the step over; what became of the ping stays in its row (`EXEMPT`, `kept`)
    ("session_ping", "next_at"),
}
"""The columns the hub sets to NULL although the history trigger of their table does not watch them, each a decision of
the data model with its reason; every other column stays in the guard."""


def _text(node: ast.AST) -> str | None:
    """The SQL text of a string node: constants, f-strings (`{}` for a value) and `+` of strings."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "{}" for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        return None if left is None and right is None else (left or "") + (right or "")
    return None


def scan(text: str) -> set[tuple[str, str, str]]:
    """`(operation, table, column)` of every delete, upsert and SET NULL of one SQL text (column "" but for null)."""
    found = {("delete", table, "") for table in DELETE.findall(text)}
    found |= {("update", table, "") for table in UPSERT.findall(text)}
    for match in UPDATE.finditer(text):
        found |= {("null", match.group(1), column) for column in NULLED.findall(match.group(2))}
    return found


def covered(operation: str, table: str, column: str) -> bool:
    """Whether `HISTORY`, `ARCHIVED` or `EXEMPT` keeps what the operation loses. A table the hub never deletes or
    overwrites (`kept`) or only adds to (`additive`) takes no delete and no SET NULL: only its additive upserts."""
    if table in EXEMPT and EXEMPT[table][0] in NEVER_REMOVED:
        return operation == "update"
    if table in ARCHIVED or table in EXEMPT:
        return True
    for kept in HISTORY.get(table, ()):
        if operation == "delete" and kept.covers_delete():
            return True
        if operation == "update" and kept.covers_update():
            return True
        if operation == "null" and kept.covers_update():
            return not kept.watched or column in kept.watched or column in kept.excluded
    return False


def sources() -> dict[str, set[tuple[str, str, str]]]:
    found: dict[str, set[tuple[str, str, str]]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        name = path.relative_to(SOURCE).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            text = _text(node)
            if text is None:
                continue
            found.setdefault(name, set()).update(scan(text))
            if DYNAMIC_DELETE.search(text):
                found[name].add(("dynamic", "", ""))
    return found


def test_every_delete_and_overwrite_of_the_hub_is_kept() -> None:
    missing = []
    dynamic = set()
    manual = set()
    unwatched = set()
    for name, operations in sources().items():
        for operation, table, column in operations:
            if operation == "dynamic":
                dynamic.add(name)
            elif (name, operation, table) in MANUAL_CLEANUP:
                manual.add((name, operation, table))
            elif not covered(operation, table, column):
                if operation == "null" and (table, column) in UNWATCHED_ON_PURPOSE:
                    unwatched.add((table, column))
                else:
                    missing.append((name, operation, table, column))
    assert missing == []
    assert dynamic == set(DYNAMIC)
    assert manual == MANUAL_CLEANUP
    assert unwatched == UNWATCHED_ON_PURPOSE
    assert covered("null", "work_start", "reason")  # what the cleared figures belong to is kept
    # the scan finds the known places (a scan that finds nothing would pass as well)
    found = {(table, operation) for operations in sources().values() for operation, table, _ in operations}
    known = {("passkey", "delete"), ("quota_snapshot", "update"), ("invite", "null"), ("subscription_course", "delete")}
    assert known <= found


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DELETE FROM hub.agent WHERE id = %s", {("delete", "agent", "")}),
        ("delete from hub.vm", {("delete", "vm", "")}),
        (
            "INSERT INTO hub.vm (id) VALUES (%s) ON CONFLICT (id) DO UPDATE SET state = EXCLUDED.state",
            {("update", "vm", "")},
        ),
        ("INSERT INTO hub.vm (id) VALUES (%s) ON CONFLICT DO NOTHING", set()),
        (
            "WITH added AS (INSERT INTO hub.vm (id) VALUES (%s) ON CONFLICT DO NOTHING) INSERT INTO hub.agent (id)"
            " VALUES (%s) ON CONFLICT (id) DO UPDATE SET state = EXCLUDED.state",
            {("update", "agent", "")},
        ),
        ("UPDATE hub.vm v SET upgrade = NULL, state = %s WHERE id = %s", {("null", "vm", "upgrade")}),
        ("UPDATE hub.invite SET registered_user = NULL RETURNING id", {("null", "invite", "registered_user")}),
        ("UPDATE hub.vm SET state = %s FROM hub.device d WHERE x = NULL", set()),
    ],
)
def test_the_scan(text: str, expected: set[tuple[str, str, str]]) -> None:
    assert scan(text) == expected


def test_the_coverage_rule() -> None:
    assert covered("delete", "metric_sample", "")  # archived
    assert covered("delete", "metric_rollup", "")  # archived
    assert covered("delete", "request_nonce", "")  # archived (the replay window)
    assert covered("delete", "push_key", "")  # exempt: a secret
    # a table the hub never removes from takes no delete and no SET NULL, only its additive upsert
    for table in ("usage_daily", "operation", "ui_health_daily", "ui_health_slot"):
        assert not covered("delete", table, ""), table
        assert not covered("null", table, "x"), table
        assert covered("update", table, ""), table
    assert not covered("delete", "device_presence", "")  # update only: 0095 keeps its deletes
    assert covered("update", "device_presence", "")
    assert not covered("update", "ceremony_of_tests", "")  # unknown
    assert covered("null", "agent", "user_ct")  # an excluded secret
    assert covered("null", "pr_link_watch", "told_key")  # watched
    assert not covered("null", "pr_link_watch", "polled_at")
    assert covered("null", "vm", "upgrade")  # every column watched
    assert not covered("delete", "nothing", "")
    sample = ast.parse("x = 'DELETE FROM ' + 'hub.vm' + name\ny = f'DELETE FROM hub.{t}'\nz = 1 + 2")
    texts = [_text(node.value) for node in sample.body if isinstance(node, ast.Assign)]
    assert texts == ["DELETE FROM hub.vm", "DELETE FROM hub.{}", None]


# --- the trigger on real rows --------------------------------------------------------------------------------------


def _history(connection: Connection, table: str) -> list[tuple[str, dict[str, Any], dict[str, Any], str, UUID | None]]:
    rows = connection.execute(
        "SELECT op, row_key, old_values, sel_kind, sel_id FROM hub.row_history WHERE table_name = %s"
        " ORDER BY changed_at, id",
        (table,),
    ).fetchall()
    return [(str(op), key, values, str(kind), sel) for op, key, values, kind, sel in rows]


def _principal(connection: Connection, kind: str = "user") -> UUID:
    principal = uuid7()
    connection.execute(
        "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, %s, %s)", (principal, kind, FIXED_NOW)
    )
    return principal


def _org(connection: Connection) -> UUID:
    org, wg, founder = uuid7(), uuid7(), uuid7()
    connection.execute(
        "INSERT INTO hub.org (id, private, platform_access, default_wg, created_by, created_at, log_head_seq,"
        " log_head_hash, rotation_pending) VALUES (%s, false, false, %s, %s, %s, 0, %s, '[]')",
        (org, wg, founder, FIXED_NOW, "a" * 64),
    )
    return org


def test_an_update_keeps_the_changed_watched_columns_and_a_delete_the_row(writer: Connection) -> None:
    user = _principal(writer)
    subscription = uuid7()
    endpoint = "https://push.example/endpoint"
    writer.execute(
        "INSERT INTO hub.push_subscription (id, user_id, endpoint, service, p256dh, auth, lang, created_at, updated_at)"
        " VALUES (%s, %s, %s, 'google', %s, %s, 'en', %s, %s)",
        (subscription, user, endpoint, bytes(65), bytes(16), FIXED_NOW, FIXED_NOW),
    )
    writer.execute("UPDATE hub.push_subscription SET last_used_at = %s", (FIXED_NOW,))  # not watched
    writer.execute("UPDATE hub.push_subscription SET auth = %s", (bytes([1] * 16),))  # a secret only
    assert _history(writer, "push_subscription") == []
    writer.execute("UPDATE hub.push_subscription SET lang = 'de', auth = %s", (bytes([2] * 16),))
    writer.execute("DELETE FROM hub.push_subscription")
    kept = _history(writer, "push_subscription")
    assert [row[0] for row in kept] == ["update", "delete"]
    assert kept[0][1:] == ({"id": str(subscription)}, {"lang": "en"}, "user", user)
    deleted = kept[1][2]
    assert deleted["endpoint_sha256"] == hashlib.sha256(endpoint.encode()).hexdigest()
    assert {"endpoint", "p256dh", "auth"}.isdisjoint(deleted)
    assert (deleted["lang"], deleted["service"], deleted["user_id"]) == ("de", "google", str(user))


def test_a_task_keeps_only_the_changes_its_triggers_watch(writer: Connection) -> None:
    """The triggers of `hub.task` fire only for a change of what they watch (`Kept.changed`): a state change and a
    close keep nothing, a change of watched columns keeps their old values as before, one row per trigger."""
    org, owner, task = _org(writer), _principal(writer), uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, id, default_wg, %s, 'idle', %s, %s, %s FROM hub.org WHERE id = %s",
        (task, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, org),
    )
    writer.execute("UPDATE hub.task SET state = 'working', last_activity_at = now() WHERE id = %s", (task,))
    writer.execute(
        "UPDATE hub.task SET state = 'closed', state_at = now(), closed_at = now(), last_activity_at = now()"
        " WHERE id = %s",
        (task,),
    )
    assert _history(writer, "task") == []
    before = writer.execute("SELECT rank FROM hub.task WHERE id = %s", (task,)).fetchone()
    assert before is not None
    writer.execute(
        "UPDATE hub.task SET moved_at = now(), estimate_seconds = 60, rank = rank || 'm' WHERE id = %s", (task,)
    )
    kept = _history(writer, "task")
    assert all(row[:2] == ("update", {"id": str(task)}) and row[3:] == ("task", task) for row in kept), kept
    assert sorted((row[2] for row in kept), key=str) == sorted(
        [{"moved_at": None}, {"estimate_seconds": None}, {"rank": before[0]}], key=str
    ), kept


def test_a_session_keeps_only_the_changes_its_trigger_watches_and_its_delete(writer: Connection) -> None:
    """The session's update trigger fires only for a change of what it watches (`Kept.changed`), its delete trigger
    keeps the whole row as before."""
    org, owner, task, session = _org(writer), _principal(writer), uuid7(), uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, id, default_wg, %s, 'idle', %s, %s, %s FROM hub.org WHERE id = %s",
        (task, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, org),
    )
    writer.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
        " SELECT %s, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'requested', %s FROM hub.task t WHERE t.id = %s",
        (session, FIXED_NOW, task),
    )
    writer.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", (session,))
    assert _history(writer, "session") == []
    writer.execute("UPDATE hub.session SET estimate_ms = 5 WHERE id = %s", (session,))
    writer.execute("DELETE FROM hub.session WHERE id = %s", (session,))
    kept = _history(writer, "session")
    assert [row[:2] for row in kept] == [("update", {"id": str(session)}), ("delete", {"id": str(session)})]
    assert kept[0][2:] == ({"estimate_ms": None}, "session", session)
    assert (kept[1][2]["state"], kept[1][2]["estimate_ms"], kept[1][3:]) == ("stopped", 5, ("session", session))


def test_a_waiting_child_keeps_the_reason_a_judgement_replaces_and_a_placement_clears(writer: Connection) -> None:
    """E-66 (20261227221201_session_history_state_reason): the next judgement of a child without a device replaces why
    it waits (`sessions/child_retry.py` `keep_reason`) and its placement clears it (`place`); the history keeps both
    old reasons. A judgement that names the same reason again keeps nothing."""
    org, owner, task, session = _org(writer), _principal(writer), uuid7(), uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, id, default_wg, %s, 'idle', %s, %s, %s FROM hub.org WHERE id = %s",
        (task, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, org),
    )
    writer.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, state_reason, created_at)"
        " SELECT %s, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'requested', 'no_device', %s FROM hub.task t"
        " WHERE t.id = %s",
        (session, FIXED_NOW, task),
    )
    writer.execute(KEEP_REASON_SQL, ("no_device", session, "no_device"))
    writer.execute("UPDATE hub.session SET state_reason = state_reason, active_at = now() WHERE id = %s", (session,))
    assert _history(writer, "session") == []
    writer.execute(KEEP_REASON_SQL, ("capacity_exhausted", session, "capacity_exhausted"))
    writer.execute("UPDATE hub.session SET placed_at = %s, state_reason = NULL WHERE id = %s", (FIXED_NOW, session))
    key = {"id": str(session)}
    assert _history(writer, "session") == [
        ("update", key, {"state_reason": "no_device"}, "session", session),
        ("update", key, {"placed_at": None, "state_reason": "capacity_exhausted"}, "session", session),
    ]


def test_a_work_start_keeps_the_grant_and_its_time_that_a_judgement_voids(writer: Connection) -> None:
    """E-66 (20261222143700_work_start_history_granted_at): a ticket judged again loses its grant and its grant time
    (`capacity/starts.py` `dispatch`, #1855); the history keeps both. A renewal of the lease changes neither and keeps
    nothing; a close keeps the grant it ends and leaves the grant time in the row."""
    org, owner, task, session = _org(writer), _principal(writer), uuid7(), uuid7()
    device = _principal(writer, "device")
    writer.execute(
        "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os, arch,"
        " updated_at) VALUES (%s, 'org', %s, %s, %s, 'active', %s, '0.1.0', 'macos', 'arm64', %s)",
        (device, secrets.token_bytes(32), secrets.token_bytes(32), org, FIXED_NOW, FIXED_NOW),
    )
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, id, default_wg, %s, 'idle', %s, %s, %s FROM hub.org WHERE id = %s",
        (task, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, org),
    )
    writer.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
        " SELECT %s, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'requested', %s FROM hub.task t WHERE t.id = %s",
        (session, FIXED_NOW, task),
    )
    [(seq,)] = writer.execute(
        "INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, target, granted_at) VALUES (%s, '00000000000000a1', %s, 'work', 1, 2048, 20480, %s,"
        " %s, %s, %s, %s) RETURNING seq",
        (session, device, FIXED_NOW, LATER, FIXED_NOW, device, FIXED_NOW),
    ).fetchall()
    writer.execute("UPDATE hub.work_start SET expires_at = %s WHERE seq = %s", (LATEST, seq))  # a renewal
    assert _history(writer, "work_start") == []
    writer.execute(  # judged again (`starts.py`): the grant and its time are void
        "UPDATE hub.work_start SET target=NULL,granted_at=NULL,expires_at=%s,disk_mib=%s WHERE seq=%s",
        (LATEST, 20480, seq),
    )
    writer.execute(  # granted again, then closed
        "UPDATE hub.work_start SET target = %s, granted_at = %s WHERE seq = %s", (device, LATER, seq)
    )
    writer.execute("UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s", (LATEST, seq))
    kept = _history(writer, "work_start")
    assert all(row[:2] == ("update", {"seq": seq}) and row[3:] == ("session", session) for row in kept), kept
    assert [row[2] for row in kept] == [
        {"target": str(device), "granted_at": T0},
        {"target": None, "granted_at": None},
        {"target": str(device), "closed_at": None},
    ]
    assert writer.execute("SELECT granted_at FROM hub.work_start WHERE seq = %s", (seq,)).fetchone() == (LATER,)


def test_a_ci_placement_keeps_the_claim_time_a_refusal_clears(writer: Connection) -> None:
    """E-66 (20261223022051_ci_placement_history_started_at): a VM refused after the claim makes the placement
    `requested` again and clears its claim time (`ciplace/store.py` `report`, ML-20), and the placement anew on the next
    device overwrites the placement's time and VM size (`decide`); the history keeps all three, and the devices that
    refused it, which a check of the hub's own queue forgets (20261230133000_hub_ci_controller)."""
    org, owner, task, session, ident = _org(writer), _principal(writer), uuid7(), uuid7(), uuid7()
    source, target, other = _principal(writer, "device"), _principal(writer, "device"), _principal(writer, "device")
    for device in (source, target, other):
        writer.execute(
            "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os,"
            " arch, updated_at) VALUES (%s, 'org', %s, %s, %s, 'active', %s, '0.1.0', 'macos', 'arm64', %s)",
            (device, secrets.token_bytes(32), secrets.token_bytes(32), org, FIXED_NOW, FIXED_NOW),
        )
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT %s, id, default_wg, %s, 'idle', %s, %s, %s FROM hub.org WHERE id = %s",
        (task, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, org),
    )
    writer.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
        " SELECT %s, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'requested', %s FROM hub.task t WHERE t.id = %s",
        (session, FIXED_NOW, task),
    )
    writer.execute(
        "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,"
        " target_id, state, created_at, placed_at) VALUES (%s, %s, %s, %s, %s, 1, 1, 2048, 'sealed', %s, 'placed',"
        " %s, %s)",
        (ident, source, "a" * 32, session, uuid7(), target, FIXED_NOW, FIXED_NOW),
    )
    writer.execute(  # the claim
        "UPDATE hub.ci_placement SET state = 'running', started_at = %s WHERE id = %s", (LATER, ident)
    )
    writer.execute(  # its VM refused after the claim: the next device takes it
        "UPDATE hub.ci_placement SET state = 'requested', target_id = NULL, started_at = NULL,"
        " refused = %s::uuid[] WHERE id = %s",
        ([target], ident),
    )
    writer.execute(  # placed anew on the next device, of another VM size
        "UPDATE hub.ci_placement SET state = 'placed', target_id = %s, memory_mib = 4096, refused = %s::uuid[],"
        " placed_at = %s WHERE id = %s",
        (other, [target], LATER + timedelta(seconds=15), ident),
    )
    kept = _history(writer, "ci_placement")
    assert all(row[:2] == ("update", {"id": str(ident)}) and row[3:] == ("session", session) for row in kept), kept
    assert [row[2] for row in kept] == [
        {"state": "placed", "started_at": None},
        {
            "state": "running",
            "target_id": str(target),
            "started_at": "2026-11-21T12:00:15.123+00:00",
            "refused": [],
        },
        {"state": "requested", "target_id": None, "placed_at": "2026-11-21T12:00:00.123+00:00", "memory_mib": 2048},
    ]
    assert writer.execute(
        "SELECT target_id, placed_at, memory_mib FROM hub.ci_placement WHERE id = %s", (ident,)
    ).fetchone() == (other, LATER + timedelta(seconds=15), 4096)
    writer.execute("UPDATE hub.ci_placement SET refused = '{}' WHERE id = %s", (ident,))
    assert _history(writer, "ci_placement")[-1][2] == {"refused": [str(target)]}


def test_the_selection_kinds(writer: Connection) -> None:
    org = _org(writer)
    user = _principal(writer)
    device = _principal(writer, "device")
    writer.execute("DELETE FROM hub.principal WHERE id = ANY(%s)", ([user, device],))
    assert {(row[3], row[4]) for row in _history(writer, "principal")} == {("user", user), ("device", device)}
    # key wraps: `=scope`, the credential key of a user counts as the user's
    for scope, scope_id in (("cred", user), ("org", org)):
        writer.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES (%s, %s, 1, %s, %s, %s, %s, %s)",
            (scope, scope_id, user, bytes(80), user, bytes(64), FIXED_NOW),
        )
    writer.execute("DELETE FROM hub.key_wrap")
    wraps = _history(writer, "key_wrap")
    assert sorted((row[3], row[4]) for row in wraps) == sorted([("user", user), ("org", org)])
    assert all("wrap" not in row[2] and row[2]["sig"] for row in wraps)
    # an invitation of the platform belongs to the whole hub
    writer.execute(
        "INSERT INTO hub.invite (id, scope, kind, created_at, expires_at, package_ct) VALUES"
        " ('platform-invite', 'platform', 'user', %s, %s, %s)",
        (FIXED_NOW, FIXED_NOW + timedelta(days=1), b"sealed"),
    )
    writer.execute("DELETE FROM hub.invite")
    [invite] = _history(writer, "invite")
    assert (invite[3], invite[4], "package_ct" in invite[2]) == ("hub", None, False)
    # a VM of a workgroup by its workgroup, a pool VM by its device
    wg = uuid7()
    for vm, wg_id in (("vm-0000000a", wg), ("vm-0000000b", None)):
        writer.execute(
            "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
            " state_at) VALUES (%s, %s, %s, 'pool', 'g1', 2, 2048, 20, %s, %s)",
            (vm, device, wg_id, FIXED_NOW, FIXED_NOW),
        )
    writer.execute("DELETE FROM hub.vm")
    assert sorted((row[1]["id"], row[3], row[4]) for row in _history(writer, "vm")) == [
        ("vm-0000000a", "wg", wg),
        ("vm-0000000b", "device", device),
    ]
    # the community belongs to the whole hub
    writer.execute("INSERT INTO hub.community_moderator (user_id, granted_at) VALUES (%s, %s)", (user, FIXED_NOW))
    writer.execute("DELETE FROM hub.community_moderator")
    assert [(row[3], row[4]) for row in _history(writer, "community_moderator")] == [("hub", None)]


def _credential(connection: Connection, owner: UUID, kind: str, owner_kind: str) -> UUID:
    record = uuid7()
    address = (SEALED, 1) if kind in KINDS else (None, None)  # no subscription without one (ADR-1892 section 6e)
    connection.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary, address, address_epoch)"
        " VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, %s, %s, %s, %s)",
        (record, owner, kind, b"sealed", bytes(64), FIXED_NOW, owner_kind, FIXED_NOW, owner_kind == "user", *address),
    )
    return record


SECRET_KINDS = ("anthropic_api_key", "claude_subscription", "openai_api_key", "openai_subscription")
"""The model-access records of both agent programs: the second program's are kept like the first program's (the owner
decision of 2026-12-14) - the history never holds their ciphertext."""


OWN_TEXT_KINDS = (
    "personal_rules",
    "orchestrator_mission",
    "orchestrator_repositories",
    "orchestrator_instructions",
    "orchestrator_state",
)
"""The records of a user's own words, no secret: the history keeps their ciphertext."""


@pytest.mark.parametrize("secret_kind", SECRET_KINDS)
def test_a_credential_keeps_its_owner_and_only_the_users_own_texts_keep_their_text(
    writer: Connection, secret_kind: str
) -> None:
    org = _org(writer)
    user = _principal(writer)
    company = _credential(writer, org, "github", "org")
    secret = _credential(writer, user, secret_kind, "user")
    texts = [_credential(writer, user, kind, "user") for kind in OWN_TEXT_KINDS]
    for changed in (secret, texts[-1]):
        writer.execute("UPDATE hub.credential SET ct = %s, version = 2 WHERE id = %s", (b"new", changed))
    writer.execute("DELETE FROM hub.credential")
    kept = {(row[0], row[1]["id"]): row for row in _history(writer, "credential")}
    assert kept[("update", str(secret))][2] == {"version": 1}
    assert (kept[("delete", str(company))][3], kept[("delete", str(company))][4]) == ("org", org)
    assert (kept[("delete", str(secret))][3], "ct" in kept[("delete", str(secret))][2]) == ("user", False)
    # a text is kept in every version: the one an update replaced and the one a delete removed
    old = {kept[("delete", str(record))][2]["ct"] for record in texts[:-1]} | {
        kept[("update", str(texts[-1]))][2]["ct"]
    }
    assert old == {"\\x" + b"sealed".hex()}
    assert kept[("delete", str(texts[-1]))][2]["ct"] == "\\x" + b"new".hex()


def test_the_updates_of_credentials_have_one_trigger_per_statement(owner: Connection) -> None:
    [(place, (kind, arguments, _))] = _triggers(owner, "keep_credential_updates").items()
    assert (place, kind) == (("credential", "credential_history_updates"), 16)  # after an update, per statement
    assert arguments == history.CREDENTIAL_UPDATES
    [whole, secret] = HISTORY["credential"]
    assert arguments[0].split(",") == list(secret.excluded)
    # the kinds it leaves out are exactly those of the trigger that keeps their text
    assert re.findall(r"'([^']*)'", whole.when) == re.findall(r"'([^']*)'", secret.when) == arguments[1].split(",")
    assert sorted(arguments[1].split(",")) == sorted(OWN_TEXT_KINDS)


def test_one_update_of_many_credentials_keeps_each_record_once(writer: Connection, owner: Connection) -> None:
    """The rows `hub.keep_row()` wrote per record: the old values of the changed columns, by the old owner. A column
    added later is kept without a change of the function, one of a type without an equality of its own (`json`)
    included, and a record whose ID changes keeps every old value that was not NULL."""
    org, user = _org(writer), _principal(writer)
    company = _credential(writer, org, "github", "org")
    secret = _credential(writer, user, "claude_subscription", "user")
    text = _credential(writer, user, "personal_rules", "user")
    later = FIXED_NOW + timedelta(hours=1)
    writer.execute("UPDATE hub.credential SET version = version + 1, ct = %s, updated_at = %s", (b"new", later))
    old = {"version": 1, "updated_at": _history(writer, "credential")[0][2]["updated_at"]}
    assert datetime.fromisoformat(old["updated_at"]) == FIXED_NOW
    kept = sorted(_history(writer, "credential"), key=lambda row: str(row[1]))
    assert kept == sorted(
        [
            ("update", {"id": str(company)}, old, "org", org),
            ("update", {"id": str(secret)}, old, "user", user),
            ("update", {"id": str(text)}, {**old, "ct": "\\x" + b"sealed".hex()}, "user", user),
        ],
        key=lambda row: str(row[1]),
    )
    writer.execute("UPDATE hub.credential SET version = version")  # the same values again
    writer.execute("UPDATE hub.credential SET version = 9 WHERE false")
    assert len(_history(writer, "credential")) == 3
    owner.execute("ALTER TABLE hub.credential ADD COLUMN later text DEFAULT 'before'")
    owner.execute("UPDATE hub.credential SET later = 'after' WHERE id = %s", (secret,))
    assert _history(writer, "credential")[-1][2] == {"later": "before"}
    owner.execute("""ALTER TABLE hub.credential ADD COLUMN form json DEFAULT '{"a": 1}'""")
    owner.execute("""UPDATE hub.credential SET form = '{"a": 2}' WHERE id = %s""", (secret,))
    assert _history(writer, "credential")[-1][2] == {"form": {"a": 1}}
    moved = uuid7()
    owner.execute("UPDATE hub.credential SET id = %s WHERE id = %s", (moved, secret))
    [(_, key, whole, kind, sel)] = [row for row in _history(writer, "credential") if "owner_id" in row[2]]
    assert (key, whole["id"], whole["later"], kind, sel) == ({"id": str(secret)}, str(secret), "after", "user", user)
    assert not {"ct", "record_digest"} & set(whole)


def test_a_credential_key_of_an_org_is_selected_by_the_org(writer: Connection) -> None:
    """D3: a `cred` scope names the owner of the records - a user, or an org with company records."""
    org = _org(writer)
    user = _principal(writer)
    for owner in (org, user):
        writer.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)",
            (owner, FIXED_NOW),
        )
        writer.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s)",
            (owner, user, bytes(80), user, bytes(64), FIXED_NOW),
        )
    writer.execute("DELETE FROM hub.key_wrap")
    writer.execute("DELETE FROM hub.scope_epoch")
    for table in ("key_wrap", "scope_epoch"):
        assert sorted((row[3], row[4]) for row in _history(writer, table)) == sorted([("org", org), ("user", user)])


def test_an_update_is_kept_in_the_scope_the_row_had(writer: Connection) -> None:
    """(a): the old values belong to the old scope - a VM that leaves its workgroup, a usage row of another owner."""
    device = _principal(writer, "device")
    wg = uuid7()
    writer.execute(
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at) VALUES ('vm-0000000c', %s, %s, 'running', 'g1', 2, 2048, 20, %s, %s)",
        (device, wg, FIXED_NOW, FIXED_NOW),
    )
    writer.execute("UPDATE hub.vm SET wg_id = NULL, state = 'pool'")
    [(op, _key, old, kind, sel)] = _history(writer, "vm")
    assert (op, old["wg_id"], kind, sel) == ("update", str(wg), "wg", wg)
    first, second = _principal(writer), _principal(writer)
    record = _credential(writer, first, "claude_subscription", "user")
    writer.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1, 1,"
        " 1, 0, 0)",
        (record, first, first, uuid7(), uuid7(), FIXED_NOW),
    )
    writer.execute("UPDATE hub.subscription_usage SET requests = requests + 1")  # additive: nothing to keep
    writer.execute("UPDATE hub.subscription_usage SET owner_id = %s", (second,))
    [(op, _key, old, kind, sel)] = _history(writer, "subscription_usage")
    assert (op, old, kind, sel) == ("update", {"owner_id": str(first)}, "user", first)


def test_a_mac_booking_keeps_its_earlier_duration(writer: Connection) -> None:
    """A request that takes a pending booking raises its duration (`macbooking/store.py:take`); the history keeps the
    value before (20261214170512_mac_booking_duration)."""
    booking, wg = uuid7(), uuid7()
    until = FIXED_NOW + timedelta(hours=24)
    writer.execute(
        "INSERT INTO hub.mac_booking (id, org_id, wg_id, device_id, operation_id, state, minimum_hours, created_at,"
        " minimum_until, ends_at, duration_minutes) VALUES (%s, %s, %s, %s, %s, 'pending', 24, %s, %s, %s, 60)",
        (booking, uuid7(), wg, uuid7(), uuid7(), FIXED_NOW, until, until),
    )
    writer.execute("UPDATE hub.mac_booking SET minimum_charged = true")  # not watched
    assert _history(writer, "mac_booking") == []
    writer.execute("UPDATE hub.mac_booking SET duration_minutes = 1800")
    writer.execute("UPDATE hub.mac_booking SET duration_minutes = 2400")
    assert _history(writer, "mac_booking") == [
        ("update", {"id": str(booking)}, {"duration_minutes": 60}, "wg", wg),
        ("update", {"id": str(booking)}, {"duration_minutes": 1800}, "wg", wg),
    ]


def test_a_notification_of_an_org_is_selected_by_the_org(writer: Connection) -> None:
    """D1: an org's notification belongs to that org (also for a user of several orgs), an account notification
    (no org) to its user."""
    org = _org(writer)
    user = _principal(writer)
    for org_id in (org, None):
        writer.execute(
            "INSERT INTO hub.notification (id, recipient_id, kind, org_id, created_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid7(), user, "agent.account_change" if org_id is None else "task.idle", org_id, FIXED_NOW),
        )
    writer.execute("DELETE FROM hub.notification")
    assert sorted((row[3], row[4]) for row in _history(writer, "notification")) == sorted(
        [("org", org), ("user", user)]
    )


def test_a_github_app_is_selected_by_the_org_of_its_record(writer: Connection) -> None:
    """D2: the App of a company record belongs to the record's org - when the record still exists (a direct delete)
    and when its delete removed the App by cascade (the record's history row, written before the cascade)."""
    org = _org(writer)
    admin = _principal(writer)
    for app_id in (1, 2):
        record = _credential(writer, org, "github", "org")
        writer.execute(
            "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, %s, 'app', %s, %s)",
            (record, app_id, admin, FIXED_NOW),
        )
        if app_id == 1:
            writer.execute("DELETE FROM hub.github_app WHERE identity_id = %s", (record,))
        writer.execute("DELETE FROM hub.credential WHERE id = %s", (record,))
    kept = _history(writer, "github_app")
    assert [(row[2]["app_id"], row[3], row[4]) for row in kept] == [(1, "org", org), (2, "org", org)]


def test_a_github_app_of_an_unknown_record_is_exported_to_nobody(migrated_db: HubDatabase, writer: Connection) -> None:
    """A record neither live nor in the history (removed with the triggers off) names no owner: `none`, which no
    export selects."""
    org = _org(writer)
    record = _credential(writer, org, "github", "org")
    writer.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, 3, 'app', %s, %s)",
        (record, _principal(writer), FIXED_NOW),
    )
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # neither the cascade nor the history fires
        admin.execute("DELETE FROM hub.credential WHERE id = %s", (record,))
    writer.execute("DELETE FROM hub.github_app")
    assert [(row[3], row[4]) for row in _history(writer, "github_app")] == [("none", None)]


def test_a_github_app_of_a_users_record_is_the_users(writer: Connection) -> None:
    """R4: the live record of a user names the user (`owner_kind` other than `org`)."""
    user = _principal(writer)
    record = _credential(writer, user, "github", "user")
    writer.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, 4, 'app', %s, %s)",
        (record, user, FIXED_NOW),
    )
    writer.execute("DELETE FROM hub.github_app")
    assert [(row[3], row[4]) for row in _history(writer, "github_app")] == [("user", user)]


@pytest.mark.parametrize("secret_kind", SECRET_KINDS)
def test_a_change_of_a_secret_alone_applies_and_keeps_nothing(writer: Connection, secret_kind: str) -> None:
    """R4: the BEFORE trigger of a credential returns the row when only its secret changed: the update applies."""
    user = _principal(writer)
    record = _credential(writer, user, secret_kind, "user")
    assert writer.execute("UPDATE hub.credential SET ct = %s WHERE id = %s", (b"rotated", record)).rowcount == 1
    assert writer.execute("SELECT ct FROM hub.credential WHERE id = %s", (record,)).fetchone() == (b"rotated",)
    assert _history(writer, "credential") == []


def test_a_row_without_an_owner_goes_into_no_export(writer: Connection) -> None:
    """M2: a login ceremony without a user, pairing or invitation has no owner: kept as `none`, which no export
    selects (it belongs to no org)."""
    writer.execute(
        "INSERT INTO hub.ceremony (id, kind, challenge, created_at, expires_at) VALUES (%s, 'login', %s, %s, %s)",
        (uuid7(), bytes(32), FIXED_NOW, FIXED_NOW + timedelta(seconds=300)),
    )
    writer.execute("DELETE FROM hub.ceremony")
    assert [(row[3], row[4]) for row in _history(writer, "ceremony")] == [("none", None)]


def _pairing(connection: Connection, *, session: UUID | None = None, net: str | None = None) -> UUID:
    """An open agent pairing (no user), of an orchestrator session when `session` is given."""
    agent = uuid7()
    connection.execute(
        "INSERT INTO hub.agent (id, kem_pub, sig_pub, state, source, source_net, created_at, expires_at, remote,"
        " own_identity, held_identity, session_id, device_id, device_sig) VALUES (%s, %s, %s, 'open', %s, %s, %s, %s,"
        " false, false, false, %s, %s, %s)",
        (
            agent,
            secrets.token_bytes(32),
            secrets.token_bytes(32),
            None if net is None else "browser",
            net,
            FIXED_NOW,
            FIXED_NOW + timedelta(minutes=10),
            session,
            None if session is None else uuid7(),
            None if session is None else bytes(64),
        ),
    )
    return agent


def test_pairings_are_kept_by_their_user_or_session_and_else_in_no_export(writer: Connection) -> None:
    """M2: a confirmed pairing belongs to its new user (the old row has none); an orchestrator pairing to its session;
    an anonymous pairing (with its network address) to no export."""
    user = _principal(writer)
    session = uuid7()
    confirmed = _pairing(writer, net="203.0.113.7")
    writer.execute(
        "UPDATE hub.agent SET state = 'confirmed', user_id = %s, bundle_ct = %s, label_ct = %s, claim_hash = %s,"
        " confirmed_at = %s, source = NULL, source_net = NULL WHERE id = %s",
        (user, bytes(48), bytes(48), bytes(32), FIXED_NOW, confirmed),
    )
    orchestrator = _pairing(writer, session=session)
    anonymous = _pairing(writer, net="198.51.100.9")
    writer.execute("DELETE FROM hub.agent WHERE id = ANY(%s)", ([orchestrator, anonymous],))
    kept = {row[1]["id"]: row for row in _history(writer, "agent")}
    assert (kept[str(confirmed)][0], kept[str(confirmed)][3], kept[str(confirmed)][4]) == ("update", "user", user)
    assert kept[str(confirmed)][2]["source_net"] == "203.0.113.7"
    assert (kept[str(orchestrator)][3], kept[str(orchestrator)][4]) == ("session", session)
    assert (kept[str(anonymous)][3], kept[str(anonymous)][4]) == ("none", None)


def test_a_ceremony_is_kept_by_its_pairing_or_its_invitation(writer: Connection) -> None:
    """M2: a ceremony before its user goes with the pairing it confirms (the agent's user, else its session - live or
    from the agent's kept delete row) or with its invitation (an org's: the org; a platform invitation: the hub)."""
    org, user, session = _org(writer), _principal(writer), uuid7()
    paired = _pairing(writer)
    writer.execute(
        "UPDATE hub.agent SET state = 'confirmed', user_id = %s, bundle_ct = %s, label_ct = %s, claim_hash = %s,"
        " confirmed_at = %s WHERE id = %s",
        (user, bytes(48), bytes(48), bytes(32), FIXED_NOW, paired),
    )
    live, gone = _pairing(writer, session=session), _pairing(writer, session=session)
    writer.execute("DELETE FROM hub.agent WHERE id = %s", (gone,))
    for invite, scope, org_id in (("org-invite", "org", org), ("platform-invite", "platform", None)):
        writer.execute(
            "INSERT INTO hub.invite (id, scope, kind, org_id, created_at, expires_at) VALUES (%s, %s, 'user', %s, %s,"
            " %s)",
            (invite, scope, org_id, FIXED_NOW, FIXED_NOW + timedelta(days=1)),
        )
    ceremonies = {"paired": (paired, None), "live": (live, None), "gone": (gone, None), "org": (None, "org-invite")}
    ceremonies["platform"] = (None, "platform-invite")
    ids = {}
    for name, (pairing, of_invite) in ceremonies.items():
        ids[name] = uuid7()
        writer.execute(
            "INSERT INTO hub.ceremony (id, kind, challenge, pairing_id, invite_id, created_at, expires_at)"
            " VALUES (%s, 'login', %s, %s, %s, %s, %s)",
            (ids[name], bytes(32), pairing, of_invite, FIXED_NOW, FIXED_NOW + timedelta(seconds=300)),
        )
    writer.execute("DELETE FROM hub.ceremony")
    kept = {row[1]["id"]: (row[3], row[4]) for row in _history(writer, "ceremony")}
    assert kept[str(ids["paired"])] == ("user", user)
    assert kept[str(ids["live"])] == ("session", session)
    assert kept[str(ids["gone"])] == ("session", session)
    assert kept[str(ids["org"])] == ("org", org)
    assert kept[str(ids["platform"])] == ("hub", None)


def test_the_rows_of_a_cascade_are_kept(writer: Connection) -> None:
    user = _principal(writer)
    record = _credential(writer, user, "claude_subscription", "user")
    writer.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, true, %s, %s)",
        (record, user, Jsonb([]), FIXED_NOW),
    )
    writer.execute("DELETE FROM hub.credential WHERE id = %s", (record,))
    assert [row[1] for row in _history(writer, "subscription_use")] == [{"credential_id": str(record)}]


LATER = FIXED_NOW + timedelta(seconds=15)
LATEST = FIXED_NOW + timedelta(seconds=30)


def test_a_repeated_vm_state_keeps_the_time_the_vm_entered_its_state(writer: Connection) -> None:
    """Review 1 of #1022: `vm.state_at` is no bump column. A repeated `vm_state` (the golden switch reports the
    running VM again with a new `at`, vm/golden_switch.py via vm/pool.py `emit`) moves only `state_at`; its version is
    the only place that keeps the time the VM entered its state (T0) once a later update replaces the row (E-66)."""
    device = _principal(writer, "device")
    upsert = (
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at) VALUES ('vm-0000000d', %s, NULL, %s, 'g1', 2, 2048, 20, %s, %s) ON CONFLICT (id) DO UPDATE SET"
        " wg_id = EXCLUDED.wg_id, state = EXCLUDED.state, golden_version = EXCLUDED.golden_version,"
        " cpus = EXCLUDED.cpus, memory_mib = EXCLUDED.memory_mib, disk_gib = EXCLUDED.disk_gib,"
        " state_at = EXCLUDED.state_at WHERE hub.vm.device_id = EXCLUDED.device_id"
    )  # outbox/handlers_vm.py
    writer.execute(upsert, (device, "running", FIXED_NOW, FIXED_NOW))  # running at T0
    writer.execute(upsert, (device, "running", FIXED_NOW, LATER))  # reported again at T1
    writer.execute("UPDATE hub.vm SET upgrade = %s", (Jsonb({"golden_version": "g2"}),))  # vmswitch apply_report
    writer.execute(upsert, (device, "stopped", FIXED_NOW, LATEST))  # stopped at T2
    assert [values for _op, _key, values, _kind, _sel in _history(writer, "vm")] == [
        {"state_at": "2026-11-21T12:00:00.123+00:00"},  # T0
        {"upgrade": None, "upgrade_shown": None},
        {"state": "running", "state_at": "2026-11-21T12:00:15.123+00:00"},  # T1
    ]
    assert all("state_at" not in kept.bumped for kept in HISTORY["vm"])


def _bump_dfx_issuer(connection: Connection) -> tuple[str, dict[str, Any]]:
    """An issuer announced again (models/outbox.py `dfx_key_state`), then a row of another device."""
    device, other = _principal(connection, "device"), _principal(connection, "device")
    upsert = (
        "INSERT INTO hub.dfx_issuer (device_id, announced_at) VALUES (%s, %s)"
        " ON CONFLICT (device_id) DO UPDATE SET announced_at = EXCLUDED.announced_at"
    )
    connection.execute(upsert, (device, FIXED_NOW))
    connection.execute(upsert, (device, LATER))
    assert _history(connection, "dfx_issuer") == []
    connection.execute("UPDATE hub.dfx_issuer SET device_id = %s, announced_at = %s", (other, LATEST))
    return "dfx_issuer", {"device_id": str(device), "announced_at": "2026-11-21T12:00:15.123+00:00"}


T0 = "2026-11-21T12:00:00.123+00:00"


def _set_subscription_use(connection: Connection, record: UUID, user: UUID, value: list[str], now: Any) -> None:
    # `pool` stays true; an empty list with `pool` false would be the removal
    subscriptions_store.set_use(connection, record, user, pool=True, orgs=value, now=now)


def _set_mailbox_use(connection: Connection, record: UUID, user: UUID, value: list[str], now: Any) -> None:
    mailboxes_store.set_use(connection, record, user, wgs=value, now=now)


def _remove_subscription_use(connection: Connection, record: UUID, user: UUID, value: list[str], now: Any) -> None:
    subscriptions_store.set_use(connection, record, user, pool=False, orgs=value, now=now)


def _remove_mailbox_use(connection: Connection, record: UUID, user: UUID, value: list[str], now: Any) -> None:
    mailboxes_store.set_use(connection, record, user, wgs=value, now=now)


Write = Callable[[Connection, UUID, UUID, list[str], Any], None]
USE_MIRRORS: dict[str, tuple[str, Write, str, Write]] = {
    # table: (credential kind, write of a value, the value column, the removal - written with an empty value)
    "subscription_use": ("claude_subscription", _set_subscription_use, "orgs", _remove_subscription_use),
    "mailbox_use": ("mailbox", _set_mailbox_use, "wgs", _remove_mailbox_use),
}


@pytest.fixture
def open_workgroups(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mailbox mirror names only workgroups the owner may access (checked by `wg_access`); here every one."""
    monkeypatch.setattr(mailboxes_store, "wg_access", lambda *_args: "member")


@pytest.mark.usefixtures("open_workgroups")
@pytest.mark.parametrize("table", sorted(USE_MIRRORS))
def test_a_use_mirror_sent_again_keeps_the_time_its_release_began(writer: Connection, table: str) -> None:
    """Review 2 of #1022 (E-66): `row_history` records no insert, and every write of a record sends its use mirror
    again (src/agent_platform/subscriptions.py, mailboxes.py). The same value again updates nothing (`set_use` updates
    only a changed value), so `set_at` stays T0, no version is written, and the removal keeps T0 - the start of the
    release; a changed value keeps the version of the value it replaced with its time."""
    kind, write, column, remove = USE_MIRRORS[table]
    user = _principal(writer)
    record = _credential(writer, user, kind, "user")
    first, second = [str(uuid7())], [str(uuid7())]
    write(writer, record, user, first, FIXED_NOW)  # T0
    write(writer, record, user, first, LATER)  # the same value at T1
    assert _history(writer, table) == []
    live = writer.execute(f"SELECT set_at FROM hub.{table}").fetchone()
    assert live == (FIXED_NOW,)
    remove(writer, record, user, [], LATEST)  # T2
    [(op, _key, kept, _kind, _sel)] = _history(writer, table)
    assert (op, kept["set_at"], kept[column]) == ("delete", T0, first)
    # another value replaces the release and keeps the one it replaced, with the time that one was set
    write(writer, record, user, first, FIXED_NOW)
    write(writer, record, user, second, LATER)
    replaced = _history(writer, table)[-1]
    assert (replaced[0], replaced[2]) == ("update", {column: first, "set_at": T0})


def _bump_personal_rules_use(connection: Connection) -> tuple[str, dict[str, Any]]:
    """Personal rules set again for the same workgroup (credentials/personal_rules.py), then for another."""
    user = _principal(connection)
    record = _credential(connection, user, "personal_rules", "user")
    first, second = uuid7(), uuid7()
    upsert = (
        "INSERT INTO hub.personal_rules_use (credential_id, owner_id, wg_id, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (credential_id) DO UPDATE SET wg_id = EXCLUDED.wg_id, set_at = EXCLUDED.set_at"
    )
    connection.execute(upsert, (record, user, first, FIXED_NOW))
    connection.execute(upsert, (record, user, first, LATER))
    assert _history(connection, "personal_rules_use") == []
    connection.execute(upsert, (record, user, second, LATEST))
    return "personal_rules_use", {"wg_id": str(first), "set_at": "2026-11-21T12:00:15.123+00:00"}


@pytest.mark.parametrize("bump", [_bump_dfx_issuer, _bump_personal_rules_use])
def test_a_new_bump_time_alone_keeps_nothing_and_a_real_change_keeps_it_too(writer: Connection, bump: Any) -> None:
    """Task 01a2699c (`20261212095639_row_history_bumps`): the same values written again with a new time keep no
    version; the next real change keeps one, with the time the replaced values were written."""
    table, old = bump(writer)
    [(op, _key, values, _kind, _sel)] = _history(writer, table)
    assert (op, values) == ("update", old)
    assert {kept.bumped for kept in HISTORY[table]} == {tuple(column for column in old if column.endswith("_at"))}


MERGE_STATE: dict[str, Any] = {
    "mergeable_current": False,
    "class": "waiting",
    "counted": False,
    "merge_ready": False,
    "release": True,
    "review1_on_head": False,
    "review2_on_head": False,
}
"""The merge state of a pull request and what the hub derives from it, each with another value than `_core_pull`."""
OTHER: dict[str, Any] = {"title": "Another title", "mergeable": None, "ci": "failure", "open_blockers": 1}


def _core_pull(connection: Connection) -> UUID:
    """A mergeable pull request of a core repository, with a value in every column of `MERGE_STATE`."""
    org, repo, pull = _org(connection), uuid7(), uuid7()
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'example-org/core', %s)",
        (repo, org, FIXED_NOW),
    )
    connection.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, mergeable, mergeable_current, review1_on_head, review2_on_head, class, counted,"
        " merge_ready, release, read_at, written_by) VALUES (%(id)s, %(org)s, %(repo)s, 7, 'Invented change',"
        " 'dev-one', false, 'open', 'develop', 'feature-7', %(sha)s, %(now)s, %(now)s, 'clean', true, true, true,"
        " 'merge_ready', true, true, false, %(now)s, 'reconcile')",
        {"id": pull, "org": org, "repo": repo, "sha": "a" * 40, "now": FIXED_NOW},
    )
    return pull


@pytest.mark.parametrize(
    "change",
    [
        *({column: value} for column, value in MERGE_STATE.items()),
        *({column: value} for column, value in OTHER.items()),
        MERGE_STATE,
        {**MERGE_STATE, **OTHER},
        # what a push's delivery writes, with every bump column a writer sets
        {"mergeable_current": False, "written_by": "delivery", "delivery_seq": 9, "read_at": LATER, "claimed": True},
        {"mergeable_current": False, "responsible_task": UUID(int=7)},
        {"class": "waiting", "decision_hold": Jsonb({"kind": "fresh_facts", "found": {"code": "x", "values": {}}})},
        {"written_by": "delivery", "delivery_seq": 9, "read_at": LATER},
        {"claimed": True},
    ],
    ids="-".join,
)
def test_a_core_pull_request_keeps_the_old_value_of_every_changed_column(
    writer: Connection, change: dict[str, Any]
) -> None:
    """ADR-3826, fifth amendment (`20270102044800_row_history_merge_state`): an update that changes only the merge state
    takes the short way of `hub.keep_row()`. Whichever way an update takes, its version names exactly the columns that
    differ between the row before and after it, with the old values, and bump columns alone keep nothing."""
    pull = _core_pull(writer)
    read = "SELECT to_jsonb(p), p.org_id FROM hub.core_pull p WHERE id = %s"
    [(before, org)] = writer.execute(read, (pull,)).fetchall()
    assigned = sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(name), sql.Placeholder(name)) for name in change
    )
    writer.execute(sql.SQL("UPDATE hub.core_pull SET {} WHERE id = {}").format(assigned, pull), change)
    [(after, _)] = writer.execute(read, (pull,)).fetchall()
    old = {name: value for name, value in before.items() if after[name] != value}
    assert set(change) <= set(old), "the update did not change every column of the case"
    [kept] = HISTORY["core_pull"]
    expected = [] if set(old) <= set(kept.bumped) else [("update", {"id": str(pull)}, old, "org", org)]
    assert _history(writer, "core_pull") == expected


def test_the_bump_columns_are_a_seventh_argument_only_where_a_table_has_some() -> None:
    plain = Kept(history.DEVICE, ("device_id",))
    bumped = Kept(history.DEVICE, ("device_id",), bumped=("announced_at", "seen_at"))
    assert len(plain.arguments()) == 6
    assert bumped.arguments() == (*plain.arguments(), "announced_at,seen_at")
    assert bumped.columns() == {"device_id", "announced_at", "seen_at"}
    assert {table for table, found in HISTORY.items() for kept in found if kept.bumped} == {
        "dfx_issuer",
        # ADR-1316 P11: the time a device's controller asked or the hub looked, the claim of a pass over a head, and the
        # link of a check (20261230133000_hub_ci_controller)
        "ci_controller",
        "ci_head",
        "ci_check",
        # ADR-4550: the time and the answer of a creation that is only sent again (20261230184500_hub_ci_report)
        "ci_report",
        # ADR-1660 section 4: a look at a request in the merge queue (20261219035921_merge_request_enqueued)
        "merge_request",
        "personal_rules_use",
        # a further refused reading moves only its time (20261229080600_quota_unreadable_refused_at)
        "quota_unreadable",
        # ADR-1137 section 4: a re-read that changes nothing but its time and source (20261214110324_core_pulls)
        "core_repo",
        "core_branch",
        # HOT-33: a push to a branch that is there moves only its times (20270101060000_core_branch_place)
        "core_branch_place",
        "core_pull",
        "core_check",
        "core_review",
        # ADR-4518: a re-read, its next time or another responsible task (20261230120622_covered_pulls)
        "covered_repo",
        "covered_pull",
        # ADR-2784: a request for the changed lists changes only when it was asked (20261226090000_core_lists)
        "core_list",
        # ADR-3234: a read of the skipped tests that only started (20261227094500_core_skips)
        "core_skip_read",
        # ADR-3726: a re-read of a right that changes nothing but its time (20261228123000_person_acts)
        "github_right",
        # ADR-3819: a read of a named pull request that changes nothing but its times
        # (20261228191500_person_acts_any_repository)
        "person_pull",
        # ADR-1088 section 11: the sweep's last look at an order (20261214082911_pr_auto_fix)
        "pr_fix",
        # TASK-GLANCE: a re-check that changes only its time and the branch head it saw
        # (20261214173809_core_pull_stages)
        "core_pull_stage",
        # ADR-1316 P5: a build of the facts of auto-merge that changes nothing but its times
        # (20261215213012_core_pull_facts)
        "core_pull_facts",
        # E-93, ADR-1869 part 1: a pass that changes nothing but the times of a stored decision
        # (20261222132748_e93_pull_decision)
        "core_pull_decision",
        # PR-2915: a failed post of a head's CI entry that changes only its retry (20261226132046_core_head_light)
        "core_head_light",
        # ADR-3794: a check run of a dispatched run that changes only its retry (20261228095911_core_run_check)
        "core_run_check",
        # ADR-3826: the next move of a branch (20261231205000_core_base_move)
        "core_base_move",
        # ADR-4716: what the pull readers wait for on a pull request (20270102084109_core_pull_awaited)
        "core_pull_awaited",
        # ADR-1821 section 9: a re-read of a release pull request that changes nothing but its time
        # (20261219170459_release_approvals)
        "release_fact",
        # ADR-1821 section 12: a read of the overview that changes nothing but its times (20261224111936_release_page)
        "release_overview",
        # ADR-1821 section 13: a re-read of the canary branch that changes nothing but its time
        # (20261224114757_release_canary)
        "release_canary",
        # ADR-1316 D-2: a read of a linked pull request that changes nothing but its times
        # (20261222193000_pr_link_pull)
        "pr_link_pull",
        # ADR-1316 D-2: an answer or failed ask of the installation's repositories that changes only its times
        # (20261222193000_pr_link_pull)
        "installation_reach",
        # the pull requests outside the core repositories: overwritten by the next registration and by a stored review
        # record; a write that changes nothing but `updated_at` keeps nothing (20261223213000_pull_record_pull), nor one
        # that changes nothing but the time of the hub's read (`read_at`, 20261224101011_pull_record_pull_hub)
        "pull_record_pull",
        # the claim on the passes of a user's orchestrators: a renewal moves its end alone
        # (20261226100731_orchestrator_claim_and_leads)
        "orchestrator_claim",
        # KONZEPT E-101: what the hub derives from a VM's reported switch status, first filled for the rows stored
        # before (20261229181000_vm_upgrade_shown)
        "vm",
    }


def test_presence_keeps_a_replaced_connection_and_its_delete_writes_back(writer: Connection) -> None:
    device = _principal(writer, "device")
    writer.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at) VALUES"
        " (%s, 'a', %s, %s)",
        (device, FIXED_NOW, FIXED_NOW),
    )
    writer.execute("UPDATE hub.device_presence SET last_heartbeat_at = last_heartbeat_at + interval '1 s'")
    assert _history(writer, "device_presence") == []
    writer.execute("UPDATE hub.device_presence SET hub_instance = 'b', connected_at = connected_at + interval '1 s'")
    [replaced] = _history(writer, "device_presence")
    assert replaced[2] == {"hub_instance": "a", "connected_at": "2026-11-21T12:00:00.123+00:00"}
    # a delete (the previous hub code) is written back as ended by 0095_device_presence_kept: nothing to keep
    writer.execute("DELETE FROM hub.device_presence")
    row = writer.execute("SELECT hub_instance, disconnected_at IS NOT NULL FROM hub.device_presence").fetchall()
    assert row == [("b", True)]
    assert len(_history(writer, "device_presence")) == 1


def test_ui_health_counters_are_never_deleted(writer: Connection) -> None:
    writer.execute(
        "INSERT INTO hub.ui_health_daily (day, version, view, reports, blocks, blocked_ms, max_bucket)"
        " VALUES ('2026-01-01', '0.1.0', 'home', 1, 1, 1, 1)"
    )
    assert writer.execute("DELETE FROM hub.ui_health_daily").rowcount == 0
    assert writer.execute("SELECT count(*) FROM hub.ui_health_daily").fetchone() == (1,)
    # ... and their slots (20261219013056_ui_health_slot)
    writer.execute(
        "INSERT INTO hub.ui_health_slot (day, version, view, slot, reports, blocks, blocked_ms, max_bucket)"
        " VALUES ('2026-01-01', '0.1.0', 'home', 3, 1, 1, 1, 1)"
    )
    assert writer.execute("DELETE FROM hub.ui_health_slot").rowcount == 0
    assert writer.execute("SELECT count(*) FROM hub.ui_health_slot").fetchone() == (1,)


# --- the keep tables -----------------------------------------------------------------------------------------------


def _keep_row(connection: Connection, table: str) -> None:
    if table == "row_history":
        connection.execute(
            "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind) VALUES"
            " ('t', 'delete', '{}', '{}', 'hub')"
        )
    else:
        connection.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))


@pytest.mark.parametrize("table", KEEP_TABLES)
def test_the_keep_tables_refuse_every_change(migrated_db: HubDatabase, owner: Connection, table: str) -> None:
    name = sql.Identifier("hub", table)
    _keep_row(owner, table)
    changes = [
        sql.SQL("UPDATE {} SET removed_at = removed_at" if table != "row_history" else "UPDATE {} SET op = op").format(
            name
        ),
        sql.SQL("DELETE FROM {}").format(name),
        sql.SQL("TRUNCATE {}").format(name),
    ]
    for statement in changes:
        with pytest.raises(psycopg.errors.RaiseException, match="append-only rows are never changed or removed"):
            owner.execute(statement)
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        for statement in changes:
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(statement)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
        assert writer.execute(sql.SQL("SELECT count(*) FROM {}").format(name)).fetchone() == (1,)
        for statement in [*changes, sql.SQL("INSERT INTO {} DEFAULT VALUES").format(name)]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                writer.execute(statement)
