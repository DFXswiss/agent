"""The claim on a user's passes, the leads per task and pull request, and the watched tasks (tables of the migration
`20261226100731_orchestrator_claim_and_leads`).

Each change of a holder is one compare-and-set statement: an insert whose conflict updates the row only while it is
free (never held, ended or expired) or already the caller's. Two concurrent takes wait for each other at the row, and
the second one finds it held, so exactly one orchestrator holds a claim or a lead. A statement that changed no row is
answered with who holds it and until when. Nothing is deleted: a row ends and a later holder overwrites it, the old
values stay in `hub.row_history`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import repo_names
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orchestration.holder import Holder

Connection = psycopg.Connection[Any]
TAKEN, SET, HANDED_OVER = "taken", "set", "handed_over"
LIST_LIMIT = 500
"""The live leads and the watched tasks one answer lists at most (each with `cut`)."""


@dataclass(frozen=True)
class Target:
    """What a lead covers: a task, or a pull request by its repository (lower case) and number."""

    task: UUID | None = None
    repo: str | None = None
    number: int | None = None

    @classmethod
    def pull(cls, repo: str, number: int) -> Target:
        return cls(repo=repo_names.present(repo), number=number)

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}" if self.task is None else str(self.task)

    def view(self) -> dict[str, Any]:
        if self.task is not None:
            return {"task_id": str(self.task)}
        return {"repo": self.repo, "number": self.number}


@dataclass(frozen=True)
class Claim:
    """The user's live claim."""

    holder: Holder
    since: datetime
    expires_at: datetime
    way: str

    def view(self, caller: Holder | None) -> dict[str, Any]:
        return {
            "holder": self.holder.view(),
            "own": self.holder == caller,
            "since": format_time(self.since),
            "expires_at": format_time(self.expires_at),
            "way": self.way,
        }


@dataclass(frozen=True)
class Lead:
    """A live lead."""

    target: Target
    holder: Holder
    since: datetime
    until: datetime
    way: str

    def view(self, caller: Holder | None) -> dict[str, Any]:
        return {
            "target": self.target.view(),
            "holder": self.holder.view(),
            "own": self.holder == caller,
            "since": format_time(self.since),
            "until": format_time(self.until),
            "way": self.way,
        }


def held(reason: str, holder: Holder, until: datetime) -> HubError:
    """`409 conflict` naming who holds the claim or the lead and until when."""
    return HubError("conflict", detail={"reason": reason, "holder": holder.view(), "until": format_time(until)})


def local_agent(connection: Connection, user: UUID, agent: UUID) -> bool:
    """Whether `agent` is an active local agent of the user, to which a claim or a lead may be handed over."""
    row = connection.execute(
        "SELECT 1 FROM hub.agent WHERE id = %s AND user_id = %s AND state = 'active' AND session_id IS NULL",
        (agent, user),
    ).fetchone()
    return row is not None


# --- the claim ------------------------------------------------------------------------------------------------------

_CLAIM = "SELECT holder_agent, holder_name, since, expires_at, way FROM hub.orchestrator_claim"
_CLAIM_LIVE = "ended_at IS NULL AND expires_at > %(now)s"
_CLAIM_OWN = "holder_agent IS NOT DISTINCT FROM %(agent)s AND holder_name = %(name)s"
_TAKE = (
    "INSERT INTO hub.orchestrator_claim AS c (user_id, holder_agent, holder_name, since, expires_at, way)"
    " VALUES (%(user)s, %(agent)s, %(name)s, %(now)s, %(until)s, 'taken')"
    " ON CONFLICT (user_id) DO UPDATE SET holder_agent = excluded.holder_agent, holder_name = excluded.holder_name,"
    " since = CASE WHEN c.ended_at IS NULL AND c.expires_at > %(now)s THEN c.since ELSE excluded.since END,"
    " way = CASE WHEN c.ended_at IS NULL AND c.expires_at > %(now)s THEN c.way ELSE excluded.way END,"
    " expires_at = excluded.expires_at, ended_at = NULL"
    " WHERE c.ended_at IS NOT NULL OR c.expires_at <= %(now)s"
    " OR (c.holder_agent IS NOT DISTINCT FROM %(agent)s AND c.holder_name = %(name)s)"
    " RETURNING user_id"
)
_RENEW = (
    "UPDATE hub.orchestrator_claim SET expires_at = %(until)s"
    f" WHERE user_id = %(user)s AND {_CLAIM_LIVE} AND {_CLAIM_OWN} RETURNING user_id"
)
_HAND_CLAIM = (
    "UPDATE hub.orchestrator_claim SET holder_agent = %(to_agent)s, holder_name = %(to_name)s, since = %(now)s,"
    f" expires_at = %(until)s, way = 'handed_over' WHERE user_id = %(user)s AND {_CLAIM_LIVE} AND {_CLAIM_OWN}"
    " RETURNING user_id"
)
_RELEASE = (
    "UPDATE hub.orchestrator_claim SET ended_at = %(now)s"
    f" WHERE user_id = %(user)s AND {_CLAIM_LIVE} AND {_CLAIM_OWN} RETURNING user_id"
)


def claim(connection: Connection, user: UUID, now: datetime) -> Claim | None:
    """The user's live claim, None while the passes are free."""
    row = connection.execute(
        f"{_CLAIM} WHERE user_id = %(user)s AND {_CLAIM_LIVE}", {"user": user, "now": now}
    ).fetchone()
    return None if row is None else Claim(Holder(row[0], row[1]), row[2], row[3], row[4])


def _claim_change(
    connection: Connection, statement: str, user: UUID, holder: Holder, now: datetime, **values: object
) -> None:
    """One compare-and-set of the claim; `409 conflict` when it changed no row (`claim_held` by another orchestrator,
    `claim_not_held` while nobody holds it)."""
    params = {"user": user, "agent": holder.agent, "name": holder.name, "now": now, **values}
    if connection.execute(statement, params).fetchone() is not None:
        return
    current = claim(connection, user, now)
    if current is None:
        raise HubError("conflict", detail={"reason": "claim_not_held"})
    raise held("claim_held", current.holder, current.expires_at)


def take_claim(connection: Connection, user: UUID, holder: Holder, until: datetime, now: datetime) -> None:
    """Take the free claim, or renew the caller's own."""
    _claim_change(connection, _TAKE, user, holder, now, until=until)


def renew_claim(connection: Connection, user: UUID, holder: Holder, until: datetime, now: datetime) -> None:
    """Renew the caller's live claim; an expired one is not renewed, so its holder learns that it lost the passes."""
    _claim_change(connection, _RENEW, user, holder, now, until=until)


def hand_claim(  # noqa: PLR0917 - both holders and the new end
    connection: Connection, user: UUID, holder: Holder, to: Holder, until: datetime, now: datetime
) -> None:
    """Give the caller's live claim to another orchestrator, which holds it from now on."""
    _claim_change(connection, _HAND_CLAIM, user, holder, now, until=until, to_agent=to.agent, to_name=to.name)


def release_claim(connection: Connection, user: UUID, holder: Holder, now: datetime) -> None:
    """End the caller's live claim: the next orchestrator may take it at once."""
    _claim_change(connection, _RELEASE, user, holder, now)


# --- the leads ------------------------------------------------------------------------------------------------------

_LEAD_COLUMNS = "task_id, repo, number, holder_agent, holder_name, since, until, way"
_LEAD_LIVE = "ended_at IS NULL AND until > %(now)s"
_LEAD_MINE = "(%(force)s OR (holder_agent IS NOT DISTINCT FROM %(agent)s AND holder_name = %(name)s))"
_SET = (
    "INSERT INTO hub.orchestrator_lead AS l (user_id, target, task_id, repo, number, holder_agent, holder_name, since,"
    " until, way) VALUES (%(user)s, %(target)s, %(task)s, %(repo)s, %(number)s, %(agent)s, %(name)s, %(now)s,"
    " %(until)s, 'set')"
    " ON CONFLICT (user_id, target) DO UPDATE SET holder_agent = excluded.holder_agent,"
    " holder_name = excluded.holder_name, until = excluded.until, ended_at = NULL,"
    " since = CASE WHEN l.ended_at IS NULL AND l.until > %(now)s"
    " AND l.holder_agent IS NOT DISTINCT FROM excluded.holder_agent AND l.holder_name = excluded.holder_name"
    " THEN l.since ELSE excluded.since END,"
    " way = CASE WHEN l.ended_at IS NULL AND l.until > %(now)s"
    " AND l.holder_agent IS NOT DISTINCT FROM excluded.holder_agent AND l.holder_name = excluded.holder_name"
    " THEN l.way ELSE excluded.way END"
    " WHERE l.ended_at IS NOT NULL OR l.until <= %(now)s OR %(force)s"
    " OR (l.holder_agent IS NOT DISTINCT FROM excluded.holder_agent AND l.holder_name = excluded.holder_name)"
    " RETURNING target"
)
_HAND_LEAD = (
    "UPDATE hub.orchestrator_lead SET holder_agent = %(to_agent)s, holder_name = %(to_name)s, since = %(now)s,"
    " until = COALESCE(%(until)s, until), way = 'handed_over'"
    f" WHERE user_id = %(user)s AND target = %(target)s AND {_LEAD_LIVE} AND {_LEAD_MINE} RETURNING target"
)
_END = (
    "UPDATE hub.orchestrator_lead SET ended_at = %(now)s"
    f" WHERE user_id = %(user)s AND target = %(target)s AND {_LEAD_LIVE} AND {_LEAD_MINE} RETURNING target"
)


def _lead(row: Sequence[Any]) -> Lead:
    return Lead(Target(row[0], row[1], row[2]), Holder(row[3], row[4]), row[5], row[6], row[7])


def leads(connection: Connection, user: UUID, now: datetime) -> tuple[list[Lead], bool]:
    """The user's live leads, the one that ends first at the top, and whether more exist than `LIST_LIMIT`."""
    rows = connection.execute(
        f"SELECT {_LEAD_COLUMNS} FROM hub.orchestrator_lead WHERE user_id = %(user)s AND {_LEAD_LIVE}"
        " ORDER BY until, target LIMIT %(limit)s",
        {"user": user, "now": now, "limit": LIST_LIMIT + 1},
    ).fetchall()
    return [_lead(row) for row in rows[:LIST_LIMIT]], len(rows) > LIST_LIMIT


def leads_of(connection: Connection, user: UUID, targets: Sequence[Target], now: datetime) -> dict[str, Lead]:
    """The live leads of exactly these targets by their key."""
    rows = connection.execute(
        f"SELECT {_LEAD_COLUMNS} FROM hub.orchestrator_lead"
        f" WHERE user_id = %(user)s AND target = ANY(%(targets)s) AND {_LEAD_LIVE}",
        {"user": user, "now": now, "targets": [target.key for target in targets]},
    ).fetchall()
    return {lead.target.key: lead for lead in map(_lead, rows)}


def _lead_change(  # noqa: PLR0917 - the parts of one compare-and-set
    connection: Connection,
    statement: str,
    user: UUID,
    target: Target,
    holder: Holder | None,
    now: datetime,
    **values: object,
) -> Lead | None:
    """One compare-and-set of a lead; the lead it replaced. `409 conflict` when it changed no row (`led_by_other`, or
    `lead_not_held` while nobody leads the target)."""
    before = leads_of(connection, user, [target], now).get(target.key)
    params = {
        "user": user,
        "target": target.key,
        "agent": None if holder is None else holder.agent,
        "name": None if holder is None else holder.name,
        "now": now,
        **values,
    }
    if connection.execute(statement, params).fetchone() is not None:
        return before
    current = leads_of(connection, user, [target], now).get(target.key)
    if current is None:
        raise HubError("conflict", detail={"reason": "lead_not_held"})
    raise held("led_by_other", current.holder, current.until)


def set_lead(  # noqa: PLR0917 - the lead's target, holder and end
    connection: Connection,
    user: UUID,
    target: Target,
    holder: Holder,
    until: datetime,
    now: datetime,
    *,
    force: bool = False,
) -> Lead | None:
    """The caller leads the target until `until`: a free one, its own (a new end), or with `force` another's."""
    return _lead_change(
        connection,
        _SET,
        user,
        target,
        holder,
        now,
        task=target.task,
        repo=target.repo,
        number=target.number,
        until=until,
        force=force,
    )


def hand_lead(  # noqa: PLR0917 - the lead's target, both holders and the new end
    connection: Connection,
    user: UUID,
    target: Target,
    holder: Holder | None,
    to: Holder,
    until: datetime | None,
    now: datetime,
    *,
    force: bool = False,
) -> Lead | None:
    """Give the caller's live lead to another orchestrator, with its end unless `until` names a new one; with `force`
    any orchestrator's lead."""
    return _lead_change(
        connection,
        _HAND_LEAD,
        user,
        target,
        holder,
        now,
        to_agent=to.agent,
        to_name=to.name,
        until=until,
        force=force,
    )


def end_lead(
    connection: Connection, user: UUID, target: Target, holder: Holder | None, now: datetime, *, force: bool = False
) -> Lead | None:
    """End the caller's live lead; with `force` any orchestrator's."""
    return _lead_change(connection, _END, user, target, holder, now, force=force)


# --- the watched tasks ----------------------------------------------------------------------------------------------


def watch(connection: Connection, user: UUID, task: UUID, now: datetime) -> bool:
    """Watch a task; whether that changed anything. A task watched again starts without an event of the time before."""
    row = connection.execute(
        "INSERT INTO hub.orchestrator_watch AS w (user_id, task_id, since) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id, task_id) DO UPDATE SET since = excluded.since, ended_at = NULL, event = NULL,"
        " event_at = NULL WHERE w.ended_at IS NOT NULL RETURNING task_id",
        (user, task, now),
    ).fetchone()
    return row is not None


def unwatch(connection: Connection, user: UUID, task: UUID, now: datetime) -> bool:
    """Watch a task no more; whether that changed anything."""
    row = connection.execute(
        "UPDATE hub.orchestrator_watch SET ended_at = %s WHERE user_id = %s AND task_id = %s AND ended_at IS NULL"
        " RETURNING task_id",
        (now, user, task),
    ).fetchone()
    return row is not None


def watched(connection: Connection, user: UUID) -> tuple[list[dict[str, Any]], bool]:
    """The tasks the user's passes watch, the newest first, and whether more exist than `LIST_LIMIT`."""
    rows = connection.execute(
        "SELECT task_id, since FROM hub.orchestrator_watch WHERE user_id = %s AND ended_at IS NULL"
        " ORDER BY since DESC, task_id LIMIT %s",
        (user, LIST_LIMIT + 1),
    ).fetchall()
    found = [{"task_id": str(task), "since": format_time(since)} for task, since in rows[:LIST_LIMIT]]
    return found, len(rows) > LIST_LIMIT
