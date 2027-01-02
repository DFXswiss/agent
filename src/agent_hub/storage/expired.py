"""The records of a session's work nobody reads afterwards are kept 14 days (ADR-3022).

Two lists name what goes; every other event stays, also every operation type added later:

- `KINDS`, whatever they belong to: `session.hook` (the hook calls of a session), `platform.read` (one per read of a
  platform tool), `session.tool` (the facts of a tool call, shown in the full view of a session) and `workvm.run` (the
  commands of work VMs stored before the hub stopped recording them). What must stay of them stays elsewhere: a tool
  call refused before it ran has its audit row `hook.denied` (tool and rule number, not the reason text), a platform
  read its audit row `read.session.<tool>`.
- `CONTENTS`, per operation type the sealed events that go once the operation ended. A type comes on the list only after
  every reader of its parameters and results in the hub, the runner, the web client and the scripts was read and does
  without them after 14 days. Type, state, times and error code of every operation stay (`hub.operation`,
  `hub.operation_transition`), and the answers about an operation name what is gone (`expired_contents`).

The rules stand in the database (`hub.event_expired`, `hub.operation_event_deletable` and
`hub.operation_event_expired`, migrations `20261226200100_bounded_retention` and
`20270101210000_event_retention_rules`); a test compares both lists with them. Two functions are the only ways through
the append-only guard:

- `hub.prune_expired_events` (`prune`) takes the oldest `session.hook` and `platform.read` through their own index.
- `hub.prune_events_onward` (`prune_onward`) looks at the events of every kind in the order they were stored, removes
  what the lists name and keeps its place in `hub.event_expiry_cursor`, so what stays is looked at once.

They remove an event only after the audit job counted it (`hub.event_audit_cover`) and book it in `hub.event_pruned`, so
a restore still proves that no other event is missing. A statement takes a small fixed number of events and a pass runs
at most `STATEMENTS` statements per function, each in a transaction of its own (ADR-1191: every statement within its
maximum).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Pool = ConnectionPool[psycopg.Connection[Any]]

KINDS = frozenset({"session.hook", "platform.read", "session.tool", "workvm.run"})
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
FINAL = frozenset({"rejected", "duplicate", "denied", "succeeded", "failed", "expired"})
"""The states of an ended operation."""
KEEP_DAYS = 14
"""How long an event the lists name is kept after the hub stored it."""
EVENTS = 50
"""Events removed per statement of `prune`."""
ONWARD_EVENTS = 100
"""Events looked at per statement of `prune_onward`: 4,000 a pass, several times what the hub stores in a minute."""
STATEMENTS = 40
"""Statements per pass and function."""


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
    the pass is full."""
    total = Pruned()
    for _ in range(statements):
        with transaction(pool) as connection:
            row = connection.execute(
                "SELECT seen_events, pruned_events, pruned_bytes FROM hub.prune_events_onward(%s, %s)", (events, now)
            ).fetchone()
        assert row is not None  # the function always returns one row
        total += Pruned(int(row[1]), int(row[2]))
        if int(row[0]) < events:
            break
    return total


def cut(now: datetime) -> datetime:
    """What was stored before this time is past its retention."""
    return now - timedelta(days=KEEP_DAYS)


def expired_contents(
    op_type: str, state: str, created_at: datetime, ended_at: datetime | None, now: datetime
) -> dict[str, Any] | None:
    """Which contents of an operation are past their retention (`parts`) and how many days they are kept; None when
    nothing of it is. The parameters are stored with its registration, the result with its end."""
    kinds = CONTENTS.get(op_type, frozenset())
    before = cut(now)
    parts = []
    if state in FINAL:
        if "operation.params" in kinds and created_at < before:
            parts.append("params")
        if "operation.result" in kinds and (ended_at or created_at) < before:
            parts.append("result")
    return {"kept_days": KEEP_DAYS, "parts": parts} if parts else None
