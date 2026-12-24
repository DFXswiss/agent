"""MIG-02 for migration `20261223193552_topic_per_org` (ADR-906 section 12, invariant 6: rollout and rollback): the
schema it leaves runs every statement the previous hub release sends to the tables of a topic's configuration, copied
here verbatim from that release (develop `e305e4da`, file and line named at each), so its routes keep working beside
the new code and after a rollback.

The migration is the first of two stages (ADR-906 section 1, "A topic's identity"): `hub.topic_workflow` keeps its key
by `topic_id` beside the new unique index by `(org_id, topic_id)`, because the previous release upserts a topic's row
`ON CONFLICT (topic_id)`; the types, the counter and the keys of a topic are keyed by organization and topic already.
A write of the previous release that would leave a row naming another organization's workflow or status is repaired by
the database, never refused: its upsert through another organization's topic with the same ref leaves the first
organization's row as it was, a row naming another organization's workflow holds the default workflow, and a board's
map row naming another organization's status ends at once. The new code answers a change of a topic's workflow whose
ref another organization's row holds `409 conflict` with `detail.reason` `in_use` until the later stage."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, refusal, topic
from tests.platform.hub.workitems.support import offer, start

AT = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)

# --- the previous release's statements, verbatim (develop e305e4da) ---
# agent_hub/workflows/store.py:966-968, put_topic_workflow
PUT_TOPIC_WORKFLOW = (
    "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, mapping, updated_by, updated_at)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (topic_id) DO UPDATE SET workflow_id = EXCLUDED.workflow_id,"
    " mapping = EXCLUDED.mapping, updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at"
)
# agent_hub/workflows/store.py:844, topic_workflow (with its lock " FOR UPDATE" of put_topic_workflow)
TOPIC_WORKFLOW = "SELECT workflow_id FROM hub.topic_workflow WHERE topic_id = %s FOR UPDATE"
# agent_hub/workflows/store.py:897, _stored_mapping
STORED_MAPPING = "SELECT mapping FROM hub.topic_workflow WHERE topic_id = %s"
# agent_hub/workflows/store.py:609-612 and 616, _repoint
REPOINT_ROWS = (
    "SELECT topic_id, mapping FROM hub.topic_workflow WHERE workflow_id = %s"
    " AND EXISTS (SELECT 1 FROM jsonb_each_text(mapping) e WHERE e.value = ANY(%s)) FOR UPDATE"
)
REPOINT = "UPDATE hub.topic_workflow SET mapping = %s WHERE topic_id = %s"
# agent_hub/workitems/store.py:360-361, _topic_rows
TOPIC_ROWS = (
    "SELECT id, issue_type, type_id, position, hidden_at FROM hub.topic_type WHERE topic_id = %s"
    " ORDER BY position, id LIMIT %s"
)
# agent_hub/workitems/store.py:461-462 and 469, put_topic_types
TYPE_INSERT = (
    "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position, hidden_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s)"
)
TYPE_UPDATE = "UPDATE hub.topic_type SET position = %s, hidden_at = %s WHERE id = %s"
# agent_hub/workitems/store.py:561, topic_keys; agent_hub/workitems/follow.py:135, room
TOPIC_KEYS = "SELECT started_by, started_at, adopted FROM hub.topic_key_counter WHERE topic_id = %s"
ROOM = "SELECT last FROM hub.topic_key_counter WHERE topic_id = %s"
# agent_hub/workitems/store.py:615-637, start_keys
COUNTER = (
    "INSERT INTO hub.topic_key_counter (topic_id, org_id, last, adopted, started_by, started_at)"
    " VALUES (%s, %s, 0, %s, %s, %s)"
)
NAMED_KEYS = (
    "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at)"
    " SELECT %s, n, id, %s, %s FROM unnest(%s::uuid[], %s::bigint[]) AS named(id, n)"
)
OTHER_KEYS = (
    "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at)"
    " SELECT %s, %s + row_number() OVER (ORDER BY t.created_at, t.id), t.id, %s, %s FROM hub.task t"
    " WHERE t.org_id = %s AND t.topic_id = %s AND NOT (t.id = ANY(%s::uuid[]))"
)
LAST = (
    "UPDATE hub.topic_key_counter"
    " SET last = COALESCE((SELECT max(number) FROM hub.task_key WHERE topic_id = %s), 0)"
    " WHERE topic_id = %s"
)
# agent_hub/boards/store.py:586-587, a status of a board's column
BOARD_STATUS = (
    "INSERT INTO hub.board_column_status (id, board_id, column_id, org_id, status_id, category, added_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s)"
)

TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, topic_id,"
    " status) VALUES (%s, %s, %s, %s, 'working', %s, %s, %s, %s, 'inProgress')"
)


def _migrated(hub_db: HubDatabase) -> None:
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)


def _flow(writer: Any, org: UUID, user: UUID) -> tuple[UUID, UUID]:
    """An own workflow of `org` with one status in progress."""
    flow, status = uuid7(), uuid7()
    writer.execute(
        "INSERT INTO hub.workflow (id, org_id, created_by, created_at) VALUES (%s, %s, %s, %s)", (flow, org, user, AT)
    )
    writer.execute(
        "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position) VALUES (%s, %s, %s, %s, 0)",
        (status, flow, org, "inProgress"),
    )
    return flow, status


def _board(writer: Any, org: UUID, ref: UUID, user: UUID) -> tuple[UUID, UUID]:
    board, column = uuid7(), uuid7()
    writer.execute(
        "INSERT INTO hub.board (id, org_id, topic_id, mode, swimlane, position, created_by, created_at, updated_by,"
        " updated_at) VALUES (%s, %s, %s, 'kanban', 'none', 0, %s, %s, %s, %s)",
        (board, org, ref, user, AT, user, AT),
    )
    writer.execute(
        "INSERT INTO hub.board_column (id, board_id, org_id, position) VALUES (%s, %s, %s, 0)", (column, board, org)
    )
    return board, column


def test_the_previous_releases_statements_run_on_the_migrated_schema(hub_db: HubDatabase) -> None:
    _migrated(hub_db)
    org, wg, user, ref = uuid7(), uuid7(), uuid7(), uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        flow, review = _flow(writer, org, user)
        # a topic's workflow, set and set again
        for mapping in ({}, {str(review): None}):
            writer.execute(PUT_TOPIC_WORKFLOW, (ref, org, flow, Jsonb(mapping), user, AT))
        assert writer.execute(TOPIC_WORKFLOW, (ref,)).fetchall() == [(flow,)]
        assert writer.execute(STORED_MAPPING, (ref,)).fetchall() == [({str(review): None},)]
        assert writer.execute(REPOINT_ROWS, (flow, [str(review)])).fetchall() == []
        writer.execute(REPOINT, (Jsonb({}), ref))
        # the types it offers
        listed = uuid7()
        writer.execute(TYPE_INSERT, (listed, ref, org, "bug", None, 0, None))
        writer.execute(TYPE_UPDATE, (1, AT, listed))
        assert writer.execute(TOPIC_ROWS, (ref, 105)).fetchall() == [(listed, "bug", None, 1, AT)]
        # its keys: one task named, one numbered after it
        named, other = uuid7(), uuid7()
        for task in (named, other):
            writer.execute(TASK, (task, org, wg, user, AT, AT, AT, ref))
        writer.execute(COUNTER, (ref, org, 1, user, AT))
        writer.execute(NAMED_KEYS, (ref, org, AT, [named], [7]))
        writer.execute(OTHER_KEYS, (ref, 7, org, AT, org, ref, [named]))
        writer.execute(LAST, (ref, ref))
        assert writer.execute(TOPIC_KEYS, (ref,)).fetchall() == [(user, AT, 1)]
        assert writer.execute(ROOM, (ref,)).fetchall() == [(8,)]
        numbers = writer.execute("SELECT task_id, number FROM hub.task_key WHERE topic_id = %s ORDER BY number", (ref,))
        assert numbers.fetchall() == [(named, 7), (other, 8)]
        # a board's column shows one of its statuses
        board, column = _board(writer, org, ref, user)
        writer.execute(BOARD_STATUS, (uuid7(), board, column, org, review, None, AT))
        assert writer.execute(
            "SELECT ended_at FROM hub.board_column_status WHERE board_id = %s", (board,)
        ).fetchall() == [(None,)]


def test_a_previous_release_write_across_organizations_is_repaired_never_refused(hub_db: HubDatabase) -> None:
    _migrated(hub_db)
    ours, theirs, user, ref = uuid7(), uuid7(), uuid7(), uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        our_flow, our_status = _flow(writer, ours, user)
        their_flow, _their_status = _flow(writer, theirs, user)
        writer.execute(PUT_TOPIC_WORKFLOW, (ref, ours, our_flow, Jsonb({}), user, AT))
        # the other organization's `PUT` through its topic with our ref lands on our row by the ref alone: the row
        # would name their workflow, so it stays ours as it was
        writer.execute(PUT_TOPIC_WORKFLOW, (ref, theirs, their_flow, Jsonb({str(our_status): None}), user, AT))
        assert writer.execute("SELECT org_id, workflow_id, mapping FROM hub.topic_workflow").fetchall() == [
            (ours, our_flow, {})
        ]
        # its types and its counter are its own rows of the ref
        writer.execute(TYPE_INSERT, (uuid7(), ref, theirs, "bug", None, 0, None))
        writer.execute(TYPE_INSERT, (uuid7(), ref, ours, "bug", None, 0, None))
        writer.execute(COUNTER, (ref, theirs, 0, user, AT))
        writer.execute(COUNTER, (ref, ours, 0, user, AT))
        held = writer.execute("SELECT org_id FROM hub.topic_key_counter WHERE topic_id = %s ORDER BY org_id", (ref,))
        assert held.fetchall() == sorted([(ours,), (theirs,)])
        # a topic's new row that names another organization's workflow holds the default workflow
        alone = uuid7()
        writer.execute(PUT_TOPIC_WORKFLOW, (alone, ours, their_flow, Jsonb({"a": None}), user, AT))
        assert writer.execute(
            "SELECT org_id, workflow_id, mapping FROM hub.topic_workflow WHERE topic_id = %s", (alone,)
        ).fetchall() == [(ours, None, {})]
        # a board's map row that names another organization's status ends at once
        board, column = _board(writer, theirs, ref, user)
        writer.execute(BOARD_STATUS, (uuid7(), board, column, theirs, our_status, None, AT))
        assert writer.execute(
            "SELECT ended_at FROM hub.board_column_status WHERE board_id = %s", (board,)
        ).fetchall() == [(AT,)]
        # the first organization still writes its ref, the previous release's way
        writer.execute(PUT_TOPIC_WORKFLOW, (ref, ours, None, Jsonb({}), user, AT))
        assert writer.execute(TOPIC_WORKFLOW, (ref,)).fetchall() == [(None,)]


def _other(desk: Desk) -> Desk:
    return Desk.build(desk.scene.world)


def _same_topic(other: Desk, ref: str) -> None:
    writer = other.scene.writer
    response = other.scene.post(writer, other.scene.org_event(writer, "topic.profile", ref=ref))
    assert response.status_code == 200, response.text


def test_a_ref_whose_workflow_another_organization_set_is_refused_a_workflow_until_the_later_stage(desk: Desk) -> None:
    ours = Flow(desk).saved()
    subject = topic(desk)
    assert assign(desk, subject, ours.id).status_code == 200
    other = _other(desk)
    _same_topic(other, subject)
    theirs = Flow(other).saved()
    assert refusal(assign(other, subject, theirs.id)) == (409, "conflict", {"reason": "in_use"})
    # naming the default workflow it uses already changes nothing and writes nothing: no refusal
    assert assign(other, subject, None).status_code == 200
    rows = desk.rows("SELECT org_id::text, workflow_id::text FROM hub.topic_workflow WHERE topic_id = %s", subject)
    assert rows == [(desk.org, ours.id)]
    # the types and the keys of a topic are its organization's own already
    assert offer(other, subject, [{"issue_type": "story"}]).status_code == 200
    assert start(other, subject).status_code == 200
    for table in ("topic_type", "topic_key_counter"):
        held = desk.rows(f"SELECT DISTINCT org_id::text FROM hub.{table} WHERE topic_id = %s", subject)
        assert held == [(other.org,)]
