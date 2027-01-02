"""The one permission of a `github.request` and what the hub keeps of it (ADR-5867).

An agent with full access sends GitHub a request of its own choice through its person's own connected account. GitHub
decides whether that account may. The hub decides who asks and keeps that it happened; it never sees the body of the
request or GitHub's answer, which are sealed between the agent and the central executor.

`permit` is asked by the central executor directly before it sends, with the method, the path without its query and the
account of the record it opened. It permits exactly once, when

- the request is active and addressed to this executor (`requests.store.asked_write`, which locks it),
- it has no permission yet (`hub.device_request.permitted_at`, the once-marker),
- GitHub named exactly this account for exactly this record (`personacts.rights.proven`, ADR-3819), so the hub never
  attributes a request to an account that is not the person's,
- the agent that signed the request is still active and has full access (`agents.fullaccess.still_full`, ADR-4880).
  A revocation that came first ends the request here, one that comes after waits for the commit.

In the same transaction it writes the audit (`github.request`, event `permitted`: the person as the actor, the agent in
`agent_id`, the executor in `device_id`, method and path) and, for a request that may change something, the person's
notice. Informing happens after the commit and neither holds nor delays the request.

`record` keeps what came of it (event `ended`), the outcome the executor reports beside its sealed answer. Only a
permitted request has one. A permitted request without that row reported none, and nobody sends it again.

Locks in the order of `personacts.rights` ("Held"): the device request, the record, the account, then the audit lock and
the agent's row (`agents.fullaccess`, "Locks").
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.fullaccess import still_full
from agent_hub.agents.notify import account_change
from agent_hub.audit.chain import MAX_DETAIL_TEXT, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification
from agent_hub.personacts import rights
from agent_hub.requests import store as requests

Connection = psycopg.Connection[Any]
KIND = requests.GITHUB_REQUEST
AUDIT = "github.request"
NOTICE = "github_request"
READS = frozenset({"GET", "HEAD"})
"""The methods that change nothing: the person is told of every other one."""
SEND, ENDED = "send", "ended"
PERMITTED = "permitted"
"""Why a second question for the same request gets no permission."""


@dataclass(frozen=True)
class Sent:
    """What the executor is about to send, and with which account."""

    method: str
    path: str
    account: int
    record: bytes


@dataclass(frozen=True)
class Answer:
    """The hub's word on the request; `notices` are published after the commit."""

    state: str
    reason: str | None = None
    notices: tuple[Notification, ...] = ()


def _permitted(connection: Connection, request: UUID) -> bool:
    row = connection.execute("SELECT permitted_at FROM hub.device_request WHERE id = %s", (request,)).fetchone()
    return row is not None and row[0] is not None


def _ended(reason: str) -> Answer:
    unchanged()
    return Answer(ENDED, reason)


def _details(sent: Sent) -> Iterator[dict[str, Any]]:
    """The audit details of the permission: a path longer than one text of a detail goes on in the next row."""
    pieces = [sent.path[start : start + MAX_DETAIL_TEXT] for start in range(0, len(sent.path), MAX_DETAIL_TEXT)]
    for index, piece in enumerate(pieces, start=1):
        yield _detail(PERMITTED, method=sent.method, path=piece, part=index, parts=len(pieces))


def _detail(event: str, **named: Any) -> dict[str, Any]:
    return {"event": event, "method": None, "path": None, "part": 1, "parts": 1, "outcome": None, **named}


def _audit(connection: Connection, row: requests.RequestRow, detail: dict[str, Any], now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=row.user_id,
            action=AUDIT,
            result="ok",
            device_id=row.device_id,
            agent_id=row.sender,
            target_kind="device_request",
            target_id=str(row.id),
            detail=detail,
        ),
    )


def permit(connection: Connection, row: requests.RequestRow, sent: Sent, now: datetime) -> Answer:
    """Whether the executor may send the locked request now (module docstring); `403 forbidden` when the agent lost its
    access meanwhile."""
    if _permitted(connection, row.id):
        return _ended(PERMITTED)
    if rights.proven(connection, row.user_id, sent.record) != sent.account:
        return _ended(rights.UNCONFIRMED)
    try:
        agent = still_full(connection, row.sender, row.user_id)
    except HubError:
        # the device is no principal whose key was revoked: it only learns that the request is not to be sent
        raise HubError("forbidden") from None
    connection.execute("UPDATE hub.device_request SET permitted_at = %s WHERE id = %s", (now, row.id))
    for detail in _details(sent):
        _audit(connection, row, detail, now)
    if sent.method in READS:
        return Answer(SEND)
    told = account_change(connection, row.user_id, NOTICE, now, target=row.id, agent_id=agent.agent_id)
    return Answer(SEND, notices=tuple(told))


def admits(connection: Connection, row: requests.RequestRow) -> bool:
    """An outcome is taken for this request: the hub permitted it."""
    return _permitted(connection, row.id)


def record(connection: Connection, row: requests.RequestRow, outcome: str, now: datetime) -> None:
    """Keep what came of a permitted request (module docstring)."""
    _audit(connection, row, _detail(ENDED, outcome=outcome), now)
