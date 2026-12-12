"""The session operations of milestones (ADR-1049 section 8): the hub does their work when it accepts the registration.

The parameters of an operation stay sealed in its `operation.params` event; the device writes the clear fields the hub
needs into the registration (`agent_hub.operations.register`): `milestone_query {state?, milestone_id?}` for
`milestone.list` and `milestone.show`, `milestone_link {milestone_id, epoch?, tag?}` for `milestone.link_pr` (with the
epoch and tag of the task's link row the device computed from repository and number) and `milestone.link_task`. A
registration without its field, or with a field of another type, is refused `params_invalid` (`refusal`, check H4b).

The work runs as the task owner (the agent acts as the agent of its task, KONZEPT E-72): the owner's read right for
list and show, the contributor's right for a link (`agent_hub.milestones.service`). A session links only link rows of
its own task, and only its own task: `milestone.link_task` links the session's task by construction, and a link row of
another task is not found for `milestone.link_pr` (`pr_not_linked`). The answer (`perform`) is the result the executor
returns, or `{error, reason?}` the executor fails with: `not_found` (unknown or unreadable milestone), `rights_denied`
(the owner may not change it), `params_invalid` (`pr_not_linked`: the task has no such link row; `other_workgroup`;
`milestone_ended`) or `limit_exceeded` (a bound of the milestone). A refused work writes nothing (it runs in a
savepoint).

The answer of a link is kept (`keep`, `hub.milestone_operation`): a repeated registration answers it (`kept`) and never
links again - a person may have unlinked the link or cancelled the milestone meanwhile. A repeated `milestone.list` or
`milestone.show` writes nothing and answers as of now.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.auth.fields import B64u32, Strict, Uuid7
from agent_hub.errors import HubError
from agent_hub.milestones import service
from agent_hub.notifications.rules import Notification

Connection = psycopg.Connection[Any]
LIST, SHOW, LINK_PR, LINK_TASK = "milestone.list", "milestone.show", "milestone.link_pr", "milestone.link_task"
TYPES = frozenset({LIST, SHOW, LINK_PR, LINK_TASK})
LINKS = frozenset({LINK_PR, LINK_TASK})
"""The types that write: their answer is kept and answered again on a repetition (module docstring)."""
LIST_MAX = 50
PARAMS_INVALID = "params_invalid"


class MilestoneQuery(Strict):
    """`milestone_query` of a registration (module docstring)."""

    state: Literal["open", "ended"] | None = None
    milestone_id: Uuid7 | None = None


class MilestoneLink(Strict):
    """`milestone_link` of a registration (module docstring)."""

    milestone_id: Uuid7
    epoch: Annotated[int, Field(ge=1, le=2**31 - 1)] | None = None
    tag: B64u32 | None = None


@dataclass(frozen=True)
class Session:
    """The requesting session as the work needs it: the task, the session, the audit actor's kind and person."""

    org_id: UUID
    task_id: UUID
    owner_id: UUID
    session_id: UUID
    actor_kind: str
    on_behalf_of: UUID | None


def refusal(kind: str, query: MilestoneQuery | None, link: MilestoneLink | None) -> str | None:
    """H4b: the clear field of a milestone type is there and fits it (`params_invalid` otherwise), None when it does
    and for every other type."""
    if kind not in TYPES:
        return None
    fits = {
        LIST: query is not None and link is None and query.milestone_id is None,
        SHOW: query is not None and link is None and query.milestone_id is not None and query.state is None,
        LINK_PR: link is not None and query is None and link.epoch is not None and link.tag is not None,
        LINK_TASK: link is not None and query is None and link.epoch is None and link.tag is None,
    }
    return None if fits[kind] else PARAMS_INVALID


ERRORS = {
    "not_found": ("not_found", None),
    "forbidden": ("rights_denied", None),
    "quota_exceeded": ("limit_exceeded", None),
    "conflict": (PARAMS_INVALID, "milestone_ended"),
    "request_invalid": (PARAMS_INVALID, "other_workgroup"),
}
"""The hub's codes of the service and the error the executor fails with (module docstring)."""


def _error(code: str, reason: str | None) -> dict[str, Any]:
    return {"error": code} if reason is None else {"error": code, "reason": reason}


def perform(
    connection: Connection,
    kind: str,
    session: Session,
    *,
    query: MilestoneQuery | None,
    link: MilestoneLink | None,
    now: datetime,
) -> tuple[dict[str, Any], list[Notification]]:
    """The work of an accepted milestone operation (module docstring; `refusal` passed before): the answer and the
    notification rows of a transition it recorded, to publish after the commit."""
    try:
        with connection.transaction():  # a savepoint: a refused work writes nothing
            if kind == LIST:
                return _list(connection, session, cast(MilestoneQuery, query), now), []
            if kind == SHOW:
                return _show(connection, session, UUID(str(cast(MilestoneQuery, query).milestone_id)), now), []
            return _link(connection, kind, session, cast(MilestoneLink, link), now)
    except _Refused as refused:
        return _error(PARAMS_INVALID, refused.reason), []
    except HubError as error:
        return _error(*ERRORS.get(error.code, (PARAMS_INVALID, None))), []


class _Refused(Exception):
    """A link the session may not make (module docstring), with its reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _linked(connection: Connection, task_id: UUID, ids: list[UUID]) -> set[UUID]:
    """The milestones of `ids` the task, or one of its link rows, is in."""
    rows = connection.execute(
        "SELECT milestone_id FROM hub.milestone_task WHERE milestone_id = ANY(%s) AND task_id = %s AND ended_at IS NULL"
        " UNION SELECT milestone_id FROM hub.milestone_pr WHERE milestone_id = ANY(%s) AND task_id = %s"
        " AND ended_at IS NULL",
        (ids, task_id, ids, task_id),
    ).fetchall()
    return {row[0] for row in rows}


def _list(connection: Connection, session: Session, query: MilestoneQuery, now: datetime) -> dict[str, Any]:
    state = query.state or service.OPEN
    found = service.list_milestones(
        connection, session.owner_id, session.org_id, service.Query(state=state, limit=LIST_MAX), now
    )
    linked = _linked(connection, session.task_id, [UUID(item["id"]) for item in found["items"]])
    keys = ("id", "wg_id", "due_at", "target", "state", "reasons", "figures")
    return {
        "milestones": [
            {**{key: item[key] for key in keys}, "linked": UUID(item["id"]) in linked} for item in found["items"]
        ]
    }


def _show(connection: Connection, session: Session, milestone_id: UUID, now: datetime) -> dict[str, Any]:
    row = service.readable(connection, session.owner_id, session.org_id, milestone_id)
    found = service.detail(connection, session.owner_id, row, now)
    return {
        "milestone": service.milestone_json(row, found.state),
        "prs": [
            {"id": pr.id, "task_id": str(values[5]), "state": pr.state, "own": values[5] == session.task_id}
            for pr, values in found.prs
        ],
        "items": [{"id": item.id, "position": item.position, "done": item.done} for item, _ in found.items],
        "hidden": found.hidden,
    }


def _link(
    connection: Connection, kind: str, session: Session, link: MilestoneLink, now: datetime
) -> tuple[dict[str, Any], list[Notification]]:
    milestone_id = UUID(link.milestone_id)
    actor = service.Actor(
        user=session.owner_id, session=session.session_id, kind=session.actor_kind, on_behalf_of=session.on_behalf_of
    )
    if kind == LINK_PR:
        wg_id = _own_link(connection, session, link)
        outcome = service.link_pr(
            connection,
            actor,
            session.org_id,
            milestone_id,
            service.PrLink(wg_id, int(link.epoch or 0), str(link.tag)),
            now=now,
            own_task=session.task_id,
        )
        link_id = outcome.body["pr"]["id"]
    else:
        outcome = service.link_task(
            connection, actor, session.org_id, milestone_id, session.task_id, now=now, own_task=session.task_id
        )
        link_id = outcome.body["task"]["id"]
    answer = {
        "milestone_id": str(milestone_id),
        "link_id": link_id,
        "created": outcome.body["created"],
        "state": outcome.body["milestone"]["state"],
    }
    return answer, outcome.notices


def keep(connection: Connection, operation: UUID, link: MilestoneLink, answer: dict[str, Any], now: datetime) -> None:
    """Keep the answer of an accepted link (module docstring): the link and its state, or the error of a refusal."""
    connection.execute(
        "INSERT INTO hub.milestone_operation (operation_id, milestone_id, link_id, created, state, error, reason, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            operation,
            link.milestone_id,
            answer.get("link_id"),
            answer.get("created"),
            answer.get("state"),
            answer.get("error"),
            answer.get("reason"),
            now,
        ),
    )


def kept(connection: Connection, operation: UUID) -> dict[str, Any]:
    """The answer `keep` kept for the operation, as `perform` answered it."""
    milestone, link_id, created, state, error, reason = cast(
        tuple[Any, ...],
        connection.execute(
            "SELECT milestone_id, link_id, created, state, error, reason FROM hub.milestone_operation"
            " WHERE operation_id = %s",
            (operation,),
        ).fetchone(),
    )
    if error is not None:
        return _error(error, reason)
    return {"milestone_id": str(milestone), "link_id": str(link_id), "created": created, "state": state}


def _own_link(connection: Connection, session: Session, link: MilestoneLink) -> UUID:
    """The workgroup of the session's task when its link row `(epoch, tag)` exists there and belongs to the task;
    `pr_not_linked` otherwise (the task has no such link row)."""
    found = connection.execute(
        "SELECT l.wg_id FROM hub.pr_link l JOIN hub.task t ON t.wg_id = l.wg_id"
        " WHERE t.id = %s AND l.epoch = %s AND l.tag = %s AND l.task_id = %s",
        (session.task_id, link.epoch, link.tag, session.task_id),
    ).fetchone()
    if found is None:
        raise _Refused("pr_not_linked")
    wg_id: UUID = found[0]
    return wg_id
