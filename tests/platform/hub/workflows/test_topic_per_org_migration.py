"""MIG-01 for migration `20261223193552_topic_per_org` (ADR-906 section 1, "A topic's identity"): on the schema before
it, real PostgreSQL. With rows of two organizations that share nothing, the migration keys the four tables of a topic's
configuration by organization and topic and keeps every row as it was. With rows that more than one organization shares
under the old keys - in any of the forms the old keys allowed - it fails loudly instead: `agent-hub migrate` prints
`failed migrate:` with each such table and its count, and its transaction changes nothing, so no row is lost or given
to one organization (rule E-66)."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261223193552_topic_per_org"
VERSION = 20261223193552
AT = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, topic_id,"
    " status, status_id) VALUES (%s, %s, %s, %s, 'working', %s, %s, %s, %s, 'inProgress', %s)"
)
TABLES = ("topic_workflow", "topic_type", "topic_key_counter", "task_key", "task", "board_column_status", "row_history")
"""Every table whose rows the migration reads or could touch, compared row by row before and after."""
REFUSED = f"failed migrate: {NAME}: rows shared by more than one organization: "

Writer = psycopg.Connection[Any]


@dataclass
class Org:
    """One organization's rows of the old schema: a workflow with one status in progress, an own type, a workgroup."""

    id: UUID = field(default_factory=uuid7)
    wg: UUID = field(default_factory=uuid7)
    flow: UUID = field(default_factory=uuid7)
    status: UUID = field(default_factory=uuid7)
    own_type: UUID = field(default_factory=uuid7)


@dataclass
class Scene:
    ours: Org
    theirs: Org
    user: UUID
    our_ref: UUID
    their_ref: UUID


def _migrate(hub_db: HubDatabase, tmp_path: Path, *, through: bool) -> tuple[str, int]:
    """`agent-hub migrate` with the migrations before this one, or (`through`) up to and with it: no later migration
    runs in the same transaction, so the rows compared are this migration's alone."""
    directory = tmp_path / ("through" if through else "previous")
    directory.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < NAME or (through and path.stem == NAME)]
    for path in files:
        shutil.copy(path, directory / path.name)
    return run_migrate(hub_db.migrate_env(), directory=directory)


def _previous(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the hub before this migration."""
    assert _migrate(hub_db, tmp_path, through=False)[1] == 0


def _org(writer: Writer, org: Org, user: UUID) -> None:
    writer.execute(
        "INSERT INTO hub.workflow (id, org_id, created_by, created_at) VALUES (%s, %s, %s, %s)",
        (org.flow, org.id, user, AT),
    )
    writer.execute(
        "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position) VALUES (%s, %s, %s, %s, 0)",
        (org.status, org.flow, org.id, "inProgress"),
    )
    writer.execute(
        "INSERT INTO hub.issue_type (id, org_id, level, icon, created_by, created_at)"
        " VALUES (%s, %s, 'standard', 'feature', %s, %s)",
        (org.own_type, org.id, user, AT),
    )


def _topic_workflow(
    writer: Writer, ref: UUID, org: UUID, flow: UUID | None, user: UUID, *, mapping: str = "{}"
) -> None:
    writer.execute(
        "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, mapping, updated_by, updated_at)"
        " VALUES (%s, %s, %s, %s::jsonb, %s, %s)",
        (ref, org, flow, mapping, user, AT),
    )


def _topic_type(writer: Writer, ref: UUID, org: UUID, issue_type: str, type_id: UUID | None = None) -> None:
    writer.execute(
        "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position)"
        " VALUES (%s, %s, %s, %s, %s, 0)",
        (uuid7(), ref, org, issue_type, type_id),
    )


def _counter(writer: Writer, ref: UUID, org: UUID, user: UUID) -> None:
    writer.execute(
        "INSERT INTO hub.topic_key_counter (topic_id, org_id, started_by, started_at) VALUES (%s, %s, %s, %s)",
        (ref, org, user, AT),
    )


def _task(writer: Writer, org: Org, ref: UUID, user: UUID, status: UUID | None = None) -> UUID:
    task = uuid7()
    writer.execute(TASK, (task, org.id, org.wg, user, AT, AT, AT, ref, status))
    return task


def _board(writer: Writer, org: Org, ref: UUID, user: UUID, status: UUID) -> None:
    """A board of `org`'s topic `ref` whose column shows `status`."""
    board, column = uuid7(), uuid7()
    writer.execute(
        "INSERT INTO hub.board (id, org_id, topic_id, mode, swimlane, position, created_by, created_at, updated_by,"
        " updated_at) VALUES (%s, %s, %s, 'kanban', 'none', 0, %s, %s, %s, %s)",
        (board, org.id, ref, user, AT, user, AT),
    )
    writer.execute(
        "INSERT INTO hub.board_column (id, board_id, org_id, position) VALUES (%s, %s, %s, 0)", (column, board, org.id)
    )
    writer.execute(
        "INSERT INTO hub.board_column_status (id, board_id, column_id, org_id, status_id, added_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (uuid7(), board, column, org.id, status, AT),
    )


def _clean(hub_db: HubDatabase) -> Scene:
    """Two organizations, each with a topic of its own ref and every kind of row of a topic's configuration: a workflow,
    types (one of them an own type), started keys with numbered tasks in the topic's status, a board showing it."""
    scene = Scene(Org(), Org(), uuid7(), uuid7(), uuid7())
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for org, ref in ((scene.ours, scene.our_ref), (scene.theirs, scene.their_ref)):
            _org(writer, org, scene.user)
            _topic_workflow(writer, ref, org.id, org.flow, scene.user, mapping=f'{{"{org.status}": null}}')
            _topic_type(writer, ref, org.id, "bug")
            _topic_type(writer, ref, org.id, "custom", org.own_type)
            _counter(writer, ref, org.id, scene.user)
            for _ in range(2):
                _task(writer, org, ref, scene.user, org.status)
            _board(writer, org, ref, scene.user, org.status)
    return scene


def _rows(hub_db: HubDatabase) -> dict[str, list[str]]:
    """Every row of `TABLES`, as text, in a stable order."""
    with hub_db.connect(hub_db.owner_role, autocommit=True) as reader:
        return {
            table: [
                row[0] for row in reader.execute(f"SELECT to_jsonb(r)::text FROM hub.{table} r ORDER BY 1").fetchall()
            ]
            for table in TABLES
        }


def _applied(hub_db: HubDatabase) -> bool:
    with hub_db.connect(hub_db.owner_role, autocommit=True) as reader:
        found = reader.execute("SELECT count(*) FROM hub.schema_version WHERE version = %s", (VERSION,)).fetchone()
    return found is not None and int(found[0]) == 1


def test_it_keys_the_tables_by_organization_and_topic_and_keeps_every_row(hub_db: HubDatabase, tmp_path: Path) -> None:
    _previous(hub_db, tmp_path)
    scene = _clean(hub_db)
    before = _rows(hub_db)
    assert [len(before[table]) for table in TABLES[:-1]] == [2, 4, 2, 4, 4, 2]

    applied, code = _migrate(hub_db, tmp_path, through=True)
    assert (applied.startswith("applied "), code) == (True, 0)

    assert _applied(hub_db)
    # every row as it was: none changed, moved, deleted or added, and so no history row either
    assert _rows(hub_db) == before
    ours, theirs, user, ref = scene.ours, scene.theirs, scene.user, scene.our_ref
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        # the other organization's topic with our ref has rows of its own in every table
        _topic_workflow(writer, ref, theirs.id, theirs.flow, user)
        _topic_type(writer, ref, theirs.id, "bug")
        _counter(writer, ref, theirs.id, user)
        their_task = _task(writer, theirs, ref, user)
        assert writer.execute("SELECT number FROM hub.task_key WHERE task_id = %s", (their_task,)).fetchall() == [(1,)]
        held = writer.execute(
            "SELECT org_id, workflow_id FROM hub.topic_workflow WHERE topic_id = %s ORDER BY org_id", (ref,)
        ).fetchall()
        assert held == sorted([(ours.id, ours.flow), (theirs.id, theirs.flow)])
        # the old key by the ref alone is gone: a second row of an organization's topic is still refused
        with pytest.raises(psycopg.errors.UniqueViolation) as refused:
            _topic_workflow(writer, ref, ours.id, None, user)
        assert refused.value.diag.constraint_name == "topic_workflow_pkey"
        # a task of the other organization takes no status of our topic's workflow
        writer.execute("UPDATE hub.task SET status_id = %s WHERE id = %s", (ours.status, their_task))
        assert writer.execute("SELECT status_id FROM hub.task WHERE id = %s", (their_task,)).fetchone() == (None,)
        assert _key_of(writer, ref, ours.status, "inProgress") == str(ours.status)


SHARED: dict[str, tuple[Callable[[Writer, Scene], object], str]] = {
    # the other organization's `PUT` of our topic's workflow by the ref alone left its workflow in our row
    "workflow": (
        lambda w, s: w.execute(
            "UPDATE hub.topic_workflow SET workflow_id = %s WHERE topic_id = %s", (s.theirs.flow, s.our_ref)
        ),
        "hub.topic_workflow 1",
    ),
    # ... or a mapping that names its status
    "mapping": (
        lambda w, s: w.execute(
            "UPDATE hub.topic_workflow SET mapping = jsonb_build_object(%s::text, NULL) WHERE topic_id = %s",
            (str(s.theirs.status), s.our_ref),
        ),
        "hub.topic_workflow 1",
    ),
    # the types both organizations listed for one ref were one list under the old key
    "types": (
        lambda w, s: _topic_type(w, s.our_ref, s.theirs.id, "story"),
        "hub.topic_workflow 1, hub.topic_type 3, hub.topic_key_counter 1, hub.task_key 2",
    ),
    # our list names the other organization's own type
    "own type": (
        lambda w, s: _topic_type(w, s.our_ref, s.ours.id, "custom", s.theirs.own_type),
        "hub.topic_type 1",
    ),
    # a task of the other organization's topic with our ref, numbered from our counter by the old trigger
    "keys": (
        lambda w, s: _task(w, s.theirs, s.our_ref, s.user),
        "hub.topic_workflow 1, hub.topic_type 2, hub.topic_key_counter 1, hub.task_key 3",
    ),
    # a task of the other organization's topic with our ref, which the old trigger let hold our status
    "status": (
        lambda w, s: w.execute(
            "UPDATE hub.task SET topic_id = %s, status_id = %s WHERE org_id = %s AND topic_id = %s",
            (s.our_ref, s.ours.status, s.theirs.id, s.their_ref),
        ),
        "hub.topic_workflow 1, hub.topic_type 2, hub.topic_key_counter 1, hub.task_key 4, hub.task 2",
    ),
    # the other organization's board of its topic with our ref shows our status
    "board": (lambda w, s: _board(w, s.theirs, s.their_ref, s.user, s.ours.status), "hub.board_column_status 1"),
}


@pytest.mark.parametrize("case", sorted(SHARED))
def test_it_fails_loudly_on_rows_more_than_one_organization_shares(
    hub_db: HubDatabase, tmp_path: Path, case: str
) -> None:
    _previous(hub_db, tmp_path)
    scene = _clean(hub_db)
    share, counted = SHARED[case]
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        share(writer, scene)
    before = _rows(hub_db)

    assert _migrate(hub_db, tmp_path, through=True) == (f"{REFUSED}{counted}; no row was changed", 1)

    # nothing applied, nothing changed: the rows wait for a person, the old keys still hold
    assert not _applied(hub_db)
    assert _rows(hub_db) == before
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer, pytest.raises(psycopg.errors.UniqueViolation):
        _topic_workflow(writer, scene.our_ref, scene.theirs.id, None, scene.user)


def _key_of(writer: Writer, topic: UUID, status: UUID, category: str) -> str:
    found = writer.execute("SELECT hub.board_status_key(%s, %s, %s)", (topic, status, category)).fetchone()
    assert found is not None
    return str(found[0])
