"""Test support of the urgency suites (ADR-1148): a figure of the tests in place of the organization's (`Figures`), the
subject of a session of the scene and a hold written as the hub writes it."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import platform_state
from agent_hub.sessions.taskstate import lock_task
from agent_hub.subscriptions.summary import OrgFigure
from agent_hub.urgency import rule, store
from tests.platform.hub.models.support import Keys

Connection = psycopg.Connection[Any]
PROGRAMS: dict[str, dict[str, Any]] = {"general": {}, "fable": {"fable": True}, "openai": {"family": "openai"}}
"""The subject's fields of a session that draws on each variant: two of the first agent program, one of the second."""


def figure_at(free: float, at: datetime) -> OrgFigure:
    """A figure of the tests: `free` percent measured at `at`, over one subscription."""
    return OrgFigure(free, at, 1)


def figures_of(at: datetime, **free: float | None) -> rule.OrgFigures:
    """The figures of an organization by variant, each measured at `at`; a variant not named has no figure."""
    return {
        variant: None if (found := free.get(variant)) is None else figure_at(found, at) for variant in rule.VARIANTS
    }


@dataclass
class Figures:
    """The figure the rule reads (`judge`'s `figure`): `free` percent measured at `at`, None for no figure; every
    read is kept in `asked` as `(org, variant)`."""

    free: float | None
    at: datetime
    asked: list[tuple[UUID, str]] = field(default_factory=list)

    def __call__(self, _connection: Connection, org: UUID, _now: datetime, variant: str) -> OrgFigure | None:
        self.asked.append((org, variant))
        return None if self.free is None else figure_at(self.free, self.at)


def kept_as_computed(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass of the job `urgency.sweep` right before each decision: the kept figure the rule reads (`rule.Kept`) is
    the organization's figure as the job computes it now (`rule.org_figures` with the verified platform state), so the
    suites of the decision follow the hold over the walk through real readings; reading the kept row itself is tested
    in `test_rule` and the job's pass in `test_jobs`."""

    def computed(_self: rule.Kept, connection: Connection, org: UUID, now: datetime, variant: str) -> OrgFigure | None:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        return rule.org_figures(connection, org, now, platform)[variant]

    monkeypatch.setattr(rule.Kept, "__call__", computed)


def no_platform(_connection: Connection) -> PlatformState | None:
    """The verified platform state of a pass that grants nothing."""
    return None


def now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def subject(keys: Keys, session: str | None = None, task: str | None = None, **changes: Any) -> rule.Subject:
    """The subject of a main session of the scene on a further subscription of the organization, its runner obeys,
    urgency `normal`, the general variant, now; `session` and `task` of the scene, else new IDs."""
    found = rule.Subject(
        session=UUID(session) if session else UUID(int=1),
        task=UUID(task) if task else UUID(int=2),
        org=UUID(keys.org),
        depth=0,
        hosted=False,
        obeys=True,
        urgency="normal",
        fable=False,
        source="shared",
        waits=False,
        now=now(keys),
    )
    return replace(found, **changes)


def started(keys: Keys, **columns: Any) -> tuple[str, str]:
    """A task and its main session on the scene's device, with other columns of the session's row."""
    task, session = keys.bill.scene.start_session()
    if columns:
        changes = ", ".join(f"{name} = %s" for name in columns)
        keys.execute(f"UPDATE hub.session SET {changes} WHERE id = %s", *columns.values(), session)
    return str(task), str(session)


def judged(keys: Keys, found: rule.Subject, free: float | None, *, on: bool = True) -> rule.Verdict:
    """The verdict of the rule for `found` with the figure `free`, read in a transaction of its own."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        return rule.judge(connection, found, on=on, figure=Figures(free, found.now))


def recorded(keys: Keys, found: rule.Subject, free: float | None, *, on: bool = True) -> rule.Verdict:
    """Judge and record in one transaction under the task's row lock, as the decision of the access does."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        task = lock_task(connection, found.task)
        assert task is not None
        verdict = rule.judge(connection, found, on=on, figure=Figures(free, found.now))
        store.record(connection, task, found, verdict)
        return verdict


def holds(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(urgency, threshold, variant, free_percent, held_at, released_at, release_cause, release_percent)` of every
    hold of a session, oldest first."""
    return keys.rows(
        "SELECT urgency, threshold, variant, free_percent, held_at, released_at, release_cause, release_percent"
        " FROM hub.urgency_hold WHERE session_id = %s ORDER BY held_at, id",
        session,
    )


def audits(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(action, actor_kind, task_id, target_id, detail)` of the urgency audit rows of a session, in order."""
    return keys.rows(
        "SELECT action, actor_kind, task_id::text, target_id, detail FROM hub.audit"
        " WHERE session_id = %s AND action LIKE 'session.urgency_%%' ORDER BY seq",
        session,
    )
