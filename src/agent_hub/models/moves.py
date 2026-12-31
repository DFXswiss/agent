"""What the hub writes when it changes the model access of a session (KONZEPT E-73, ADR-818 section 6, step 4).

The hub decides the moves, waits and pauses of a session (`agent_hub.models.access.decide`); a runner that obeys the
orders only carries them out and no longer reports a wait (`session_wait`) or a switch (`session.model_switched`) of
its own. This module holds what the decision writes besides the order, and nothing of the decision itself:

- `Former` - what the session ran on before a new order and why it leaves it: `exhausted` with the release time of
  the former access, `removed` (the owner's own record is gone), `unusable` (blocked, refused, no longer released),
  `model` (a subscription of the organization, or the owner's own one of either agent program, does not cover the
  session's model) or `released` (the former access is free: the session moves back in the order of the kinds, or its
  wait ended). The order carries it as `cause.former {access, why, until}`: the runner renders the continuation
  sentence of ADR-081 section 5 from these fields and nothing else (prompts are sealed, so the hub cannot write it).
- `switched(...)` - the audit row `session.model_switched` (`from_access`, `to_access`, `from_model`, `to_model`,
  `cause`, `until`; the contract of the runner's former row, unchanged) and the notification of the task's owner
  (`agent_hub.notifications.rules.switch_rule`), when the order names another access than the session ran on.
  `stayed(...)` writes the rows that name no move (HOT-26): `renewed` and `model_unavailable`, the latter also for
  a first order that waits on an access refusing the session's model (`access._first_wait`).
- `wait(...)` - the wait of a main session in the existing columns `hub.session.wait_until`, `dfx_choice` and
  `wait_at` (the web client and the derivation of the task's attention stay as they are): set while the order waits
  on an access, cleared by the next order that does not.

Lock order: the callers hold the task row (`lock_task`) before the decision takes the lock of the audit chain, the
order of `agent_hub.sessions.transitions.apply`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.notifications import rules
from agent_hub.sessions.derive import continued_stop_sql
from agent_hub.sessions.taskstate import HUB, TaskRow, audit

Connection = psycopg.Connection[Any]

EXHAUSTED, REMOVED, UNUSABLE, RELEASED, MODEL = "exhausted", "removed", "unusable", "released", "model"
WHY = (EXHAUSTED, REMOVED, UNUSABLE, RELEASED, MODEL)
"""Why a session leaves the access it ran on (`cause.former.why` of an access order); `model`: a subscription of the
organization, or the owner's own one, does not cover the session's model."""
AUDIT_CAUSE = {
    EXHAUSTED: "exhausted",
    REMOVED: "unusable",
    UNUSABLE: "unusable",
    RELEASED: "released",
    MODEL: "unusable",
}
"""The cause of `session.model_switched` for each of them (the closed list of the audit contract)."""
RENEWED, MODEL_UNAVAILABLE = "renewed", "model_unavailable"
"""The causes of a row that names no move (HOT-26): a refused own subscription continued on its renewed record, and a
session that waits for a subscription with access to its model."""
ACTION = "session.model_switched"


@dataclass(frozen=True)
class Former:
    """The access a session ran on before a new order (the access label: `subscription`, `api_key`, `operator`,
    `platform`), why it leaves it and, for a used-up one, its release."""

    access: str
    why: str
    until: datetime | None = None

    def as_json(self) -> dict[str, Any]:
        """`cause.former` of the order."""
        return {
            "access": self.access,
            "why": self.why,
            "until": None if self.until is None else format_time(self.until),
        }


@dataclass(frozen=True)
class Session:
    """The session a decision writes for: its device, the model it runs (as its runner reported it) and the model
    the new access serves it with (None: the default of that access)."""

    id: UUID
    device: UUID
    from_model: str | None
    to_model: str | None


def _row(
    connection: Connection, task: TaskRow, session: Session, detail: dict[str, Any], now: datetime
) -> dict[str, Any]:
    audit(
        connection,
        HUB,
        ACTION,
        task,
        now,
        detail=detail,
        session_id=session.id,
        device_id=session.device,
        target=("session", session.id),
    )
    return detail


def switched(
    connection: Connection, task: TaskRow, session: Session, former: Former, to_access: str, *, now: datetime
) -> list[rules.Notification]:
    """The audit row of a move from `former` to the access label `to_access` and the notification rows of the task's
    owner (published by the caller after its commit)."""
    detail = {
        "from_access": former.access,
        "to_access": to_access,
        "from_model": session.from_model,
        "to_model": session.to_model,
        "cause": AUDIT_CAUSE[former.why],
        "until": None if former.until is None else format_time(former.until),
    }
    return rules.switch_rule(connection, task.id, _row(connection, task, session, detail, now), now)


def stayed(
    connection: Connection, task: TaskRow, session: Session, access: str, cause: str, *, now: datetime
) -> list[rules.Notification]:
    """The audit row of a session that stays on the access label `access` (`RENEWED`, `MODEL_UNAVAILABLE`) with the
    session's model on both sides. `renewed` is the task's quiet line and notifies nobody (nobody needs to act,
    HOT-26); a session that waits for its model notifies the task's owner like a move."""
    shown = session.from_model or session.to_model
    detail = {
        "from_access": access,
        "to_access": access,
        "from_model": shown,
        "to_model": shown,
        "cause": cause,
        "until": None,
    }
    _row(connection, task, session, detail, now)
    return [] if cause == RENEWED else rules.switch_rule(connection, task.id, detail, now)


_WAIT = (
    "UPDATE hub.session SET wait_until = %(until)s, dfx_choice = %(choice)s, wait_at = %(now)s,"
    " retry_wait_until = CASE WHEN %(until)s::timestamptz IS NULL AND state IN ('idle', 'suspended')"
    f" AND {continued_stop_sql('hub.session.id')}"
    " THEN GREATEST(retry_wait_until, %(now)s) ELSE retry_wait_until END WHERE id = %(session)s"
    " AND (wait_until, dfx_choice) IS DISTINCT FROM (%(until)s::timestamptz, %(choice)s) RETURNING id"
)


def wait(connection: Connection, session: UUID, until: datetime | None, choice: bool, now: datetime) -> bool:
    """Store the wait of a session as its order says (`until` None: it does not wait); True when it changed. The end of
    the wait starts the continuation of a turn the provider refused: until its runner names another time or the turn
    begins, that is now (`agent_hub.sessions.derive.retry_until_sql`), so the task shows neither a wait for a person in
    between nor gets a second continuation of the hub (ADR-4686)."""
    chosen = choice and until is not None
    changed = connection.execute(_WAIT, {"until": until, "choice": chosen, "now": now, "session": session}).fetchone()
    return changed is not None
