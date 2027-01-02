"""A cause of a red branch with its repair, as the rule of ADR-4983 takes them (`agent_hub.redrepair.store`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.config import ModelCatalog
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
DEVELOP = "develop"
WAITING, RERUN, MEASURING, ORDERED = "waiting", "rerun", "measuring", "ordered"
PAUSED, SHARED, PERSON, ENDED = "paused", "shared", "person", "ended"
ATTEMPTS = 3
"""The attempts of a repair in all, as the checks of the tables hold them."""
WATCHED: LiteralString = "b.unlisted_at IS NULL AND r.unlisted_at IS NULL AND r.coordinated"
"""SQL over a branch `b` and its repository `r`: both are listed and the hub coordinates the repository, the one
condition under which a cause gets an order and an order is handed."""
_CASE: LiteralString = (
    "SELECT c.id, c.org_id, b.repo_id, b.id, b.name, r.full_name, c.kind, c.reason, c.ended_at, c.entries, c.pulls,"
    " c.pulls_unnamed, c.checks, e.head_sha, b.name = 'develop' OR NOT EXISTS (SELECT 1 FROM hub.core_branch d"
    f" WHERE d.repo_id = b.repo_id AND d.name = 'develop' AND d.unlisted_at IS NULL), c.since, {WATCHED}"
    " FROM hub.core_branch_red_cause c JOIN hub.core_branch_red e ON e.id = c.red_id"
    " JOIN hub.core_branch b ON b.id = e.branch_id JOIN hub.core_repo r ON r.id = b.repo_id WHERE c.id = %s"
)
_REPAIR: LiteralString = (
    "SELECT id, state, reason, attempt, shares_id, run_id, head_sha, since, next_at, held_since"
    " FROM hub.core_branch_repair WHERE cause_id = %s FOR NO KEY UPDATE"
)
_ORDER: LiteralString = (
    "SELECT id, attempt, task_id, ordered_at, delivered_at, failed, task_created FROM hub.core_branch_repair_order"
    " WHERE repair_id = %s AND kind = 'order' ORDER BY attempt DESC LIMIT 1 FOR NO KEY UPDATE"
)


@dataclass(frozen=True)
class Case:
    """A cause of a red branch. `own`: it is repaired on this very branch - `develop`, or the branch of a repository
    without a `develop`. `watched`: `WATCHED` holds now."""

    id: UUID
    org_id: UUID
    repo_id: UUID
    branch_id: UUID
    branch: str
    repo: str
    kind: str
    reason: str
    ended_at: datetime | None
    entries: tuple[Mapping[str, Any], ...]
    pulls: tuple[int, ...] | None
    unnamed: int
    checks: tuple[str, ...]
    head_sha: str
    own: bool
    since: datetime
    watched: bool

    @property
    def rows(self) -> frozenset[tuple[str, str]]:
        """The rows of the lists it names."""
        return frozenset((str(row["list"]), str(row["entry"])) for row in self.entries)


@dataclass(frozen=True)
class Repair:
    """The repair of a cause as it is stored. `held_since`: when its re-run was first refused for a moment."""

    id: UUID
    state: str
    reason: str
    attempt: int
    shares_id: UUID | None
    run_id: UUID | None
    head_sha: str
    since: datetime
    next_at: datetime | None
    held_since: datetime | None


@dataclass(frozen=True)
class Attempt:
    """The newest order of a repair. `created`: the hub created the task for it."""

    id: UUID
    attempt: int
    task_id: UUID
    ordered_at: datetime
    delivered_at: datetime | None
    failed: str | None
    created: bool


@dataclass(frozen=True)
class Hub:
    """What a decision needs beside the database: the hub's settings, and what goes out after the commit."""

    features: Switches
    catalog: ModelCatalog
    root_key: bytes
    online_seconds: int
    effects: Effects


def case_of(connection: Connection, cause: UUID) -> Case | None:
    """The cause, None for an unknown one or while its repository has no name."""
    row = connection.execute(_CASE, (cause,)).fetchone()
    if row is None or row[5] is None:
        return None
    pulls = None if row[10] is None else tuple(row[10])
    values: tuple[Any, ...] = (*row[:9], tuple(row[9]), pulls, row[11], tuple(row[12]), *row[13:])
    return Case(*values)


def repair_of(connection: Connection, cause: UUID) -> Repair | None:
    """The repair of the cause with its row locked."""
    row = connection.execute(_REPAIR, (cause,)).fetchone()
    return None if row is None else Repair(*row)


def attempt_of(connection: Connection, repair: UUID) -> Attempt | None:
    """The newest order of the repair with its row locked, so the report of its delivery comes before the decision on
    the attempt or after it, never between."""
    row = connection.execute(_ORDER, (repair,)).fetchone()
    return None if row is None else Attempt(*row)
