"""The records of a session's work nobody reads afterwards are kept 14 days (ADR-3022).

Two lists name what goes; every other event stays, also every operation type added later:

- `KINDS`, whatever they belong to: `session.hook` (the hook calls of a session), `platform.read` (one per read of a
  platform tool) and `session.tool` (the facts of a tool call, shown in the chat of its task and session). What must
  stay of them stays elsewhere: a tool call refused before it ran has its audit row `hook.denied` (tool and rule
  number, not the reason text), a platform read its audit row `read.session.<tool>`.
- `CONTENTS`, per operation type the sealed events that go 14 days after the operation ended, both together or not at
  all. An operation that ended more than an hour after its last event was stored - its result, or its parameters when it
  has none - keeps them for good. A type comes on the list only after every reader of its parameters and results in the
  hub, the runner, the web client and the scripts was read and does without them after 14 days. Type, state, times and
  error code of every operation stay (`hub.operation`, `hub.operation_transition`).

What the answers of the hub say of it is stored with the removal in `hub.contents_removed` and read from there alone,
never derived from what is missing or from the time of the request: an operation names its removed contents
(`expired_contents`), a task and a session the time of their newest removed tool record (`expired_before`). So both are
true as well while a backlog is being removed, and say nothing of what another cleanup took. The open pages learn of it
from the live frame `contents_removed` after each commit (`tell`, KONZEPT E-105).

The rules stand in the database (`hub.event_expired`, `hub.operation_event_deletable` and
`hub.operation_event_expired`, migrations `20261226200100_bounded_retention` and
`20270101210000_event_retention_rules`); a test compares both lists with them. Two functions are the only ways through
the append-only guard:

- `hub.prune_expired_events` (`prune`) takes the oldest `session.hook` and `platform.read` through their own index.
- `hub.prune_events_onward` (`prune_onward`) looks at the events of every kind in the order they were stored, removes
  what the lists name - with one event of an operation also its other one - and keeps its place in
  `hub.event_expiry_cursor`, so what stays is looked at once.

They remove an event only after the audit job counted it (`hub.event_audit_cover`) and book it in `hub.event_pruned`, so
a restore still proves that no other event is missing. A statement takes a small fixed number of events and a pass runs
at most `STATEMENTS` statements per function, each in a transaction of its own (ADR-1191: every statement within its
maximum).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from types import MappingProxyType
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned
from agent_hub.stream.publish import Audience, publish

LOG = logging.getLogger("agent_hub.storage")
Pool = ConnectionPool[psycopg.Connection[Any]]

KINDS = frozenset({"session.hook", "platform.read", "session.tool"})
"""The kinds with a retention whatever they belong to; the database's rule is `hub.event_expired`."""
OPERATION_KINDS = frozenset({"operation.params", "operation.result"})
"""The kinds whose retention depends on their operation; the database's rule is `hub.operation_event_expired`."""
_READS = (
    "github.bundle",
    "github.checkout",
    "github.get_checks",
    "github.get_issue",
    "github.get_job_logs",
    "github.get_pull_request",
    "github.list_commits",
    "github.list_identities",
    "github.list_issues",
    "github.list_pull_requests",
    "github.list_repositories",
    "github.list_reviews",
    "github.merge_base",
    "pull.note_list",
    "task.todo_list",
)
"""Reads: what they read stands at its source, in GitHub or in the to-dos and notes themselves."""
_RESULTS = ("dfx.debug", "loki.query")
"""Queries of production: what was asked stays, the answer goes."""
CONTENTS: Mapping[str, frozenset[str]] = MappingProxyType(
    {**dict.fromkeys(_READS, OPERATION_KINDS), **dict.fromkeys(_RESULTS, frozenset({"operation.result"}))}
)
"""The operation types that lose contents, each with the kinds it loses; the database's rule is
`hub.operation_event_deletable`."""
KEEP_DAYS = 14
"""How long an event the lists name is kept: after the hub stored it, of an operation after the operation ended."""
EVENTS = 50
"""Events removed per statement of `prune`."""
ONWARD_EVENTS = 100
"""Events looked at per statement of `prune_onward`: 4,000 a pass, several times what the hub stores in a minute."""
STATEMENTS = 40
"""Statements per pass and function."""
FRAME = "contents_removed"
FRAME_ROWS = 50
"""Rows per live frame: with about 120 bytes each a frame stays below the bus limit (`agent_hub.stream.bus`)."""


def prune(pool: Pool, now: datetime, events: int = EVENTS, statements: int = STATEMENTS) -> Pruned:
    """Remove the oldest expired hook and read records, until a statement finds fewer than it asked for or the pass is
    full."""
    total = Pruned()
    for _ in range(statements):
        with transaction(pool) as connection:
            row = connection.execute(
                "SELECT pruned_events, pruned_bytes FROM hub.prune_expired_events(%s, %s)", (events, now)
            ).fetchone()
        assert row is not None  # the function always returns one row
        found = Pruned(int(row[0]), int(row[1]))
        total += found
        if found.events < events:
            break
    return total


def prune_onward(pool: Pool, now: datetime, events: int = ONWARD_EVENTS, statements: int = STATEMENTS) -> Pruned:
    """Remove what the lists name among the next events, until a statement looked at fewer events than it asked for or
    the pass is full. What each statement removed is told to the open pages right after its commit (`tell`)."""
    total = Pruned()
    for _ in range(statements):
        with transaction(pool) as connection:
            row = connection.execute(
                "SELECT seen_events, pruned_events, pruned_bytes, told FROM hub.prune_events_onward(%s, %s)",
                (events, now),
            ).fetchone()
        assert row is not None  # the function always returns one row
        tell(row[3])
        total += Pruned(int(row[1]), int(row[2]))
        if int(row[0]) < events:
            break
    return total


def tell(written: Sequence[Mapping[str, Any]]) -> None:
    """The live frame `contents_removed` (03-api.md section 5) of the rows a statement wrote, per workgroup at most
    `FRAME_ROWS` in one. A failure is logged and never fails what was committed: a page reads the same rows again after
    each reconnect."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in written:
        if row["wg_id"] is not None:  # every operation, task and session belongs to a workgroup
            entry = {"id": row["id"], "parts": row["parts"], "at": format_time(datetime.fromisoformat(row["at"]))}
            groups.setdefault((row["org_id"], row["wg_id"]), []).append(entry)
    try:
        for (org, wg), rows in groups.items():
            for start in range(0, len(rows), FRAME_ROWS):
                body = {"org_id": org, "wg_id": wg, "removed": rows[start : start + FRAME_ROWS]}
                publish(Audience("org", UUID(org)), FRAME, body, wg_id=UUID(wg))
    except Exception:
        LOG.exception("storage.event_retention not told")


def expired_before(connection: psycopg.Connection[Any], of: UUID | str) -> datetime | None:
    """The time up to which the tool records of the task or session `of` are no longer stored, as the removal stored it;
    None while none of them was removed."""
    found = connection.execute("SELECT at FROM hub.contents_removed WHERE id = %s", (of,)).fetchone()
    return None if found is None else found[0]


def expired_contents(
    connection: psycopg.Connection[Any], operations: Sequence[UUID]
) -> dict[UUID, dict[str, datetime | list[str]]]:
    """Of the operations with these IDs, those the retention removed contents of: which (`parts`) and when
    (`removed_at`), as the removal stored it."""
    found = connection.execute(
        "SELECT id, at, parts FROM hub.contents_removed WHERE id = ANY(%s)", (list(operations),)
    ).fetchall()
    return {row[0]: {"removed_at": row[1], "parts": row[2]} for row in found}
