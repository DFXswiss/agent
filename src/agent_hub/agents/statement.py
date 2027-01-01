"""The statement of full access for the other agents of an account, made by an agent that holds the account's identity
(ADR-5003 section 9).

The kind of access of an agent is a log entry only the user's own key writes (`agent_access {subject, access}`,
ADR-4880). A person writes it in the web client. In an account without a passkey no person signs in: the identity is
held by the agent that registered or recovered the account (ADR-082 section 7), and that agent writes the entry for the
account's other agents through the same route, `POST /v1/orgs/{org}/log`. `taken` is the hub's decision for it, in the
transaction of the append and before it:

- the caller is an agent with full access (`agents.steps.taken`, so `agents.fullaccess.require_active_full`) that holds
  the identity: its row is not one of an agent with an identity of its own, and the account has no passkey. Every other
  agent is `403 forbidden`, with full access or without;
- the entry states `full` and nothing else. Taking full access away stays with the person's own client;
- every subject is named by its ID and is an active, confirmed agent of the same user to which the hub's row gives
  full access (`agents.fullaccess.kind_of`): a local agent or the hosted orchestrator. An agent made from a session of
  a task acts as a session and is never stated to be more. Everything else is `403 forbidden`;
- each subject is a step of its own: an audit row `agent.proof` with `proof: agent_key`, the user as actor and the
  acting agent beside them, and the notification `agent_act` for the user, published after the commit.

A browser session is not judged here: the log's own rules decide its entry, as before.

The batches of a confirmation or a conversion (`agents.identity.apply_batches`) take no such entry, so this is the one
way of an agent.

**Locks.** The caller holds the organization's row. `steps.taken` takes the audit lock and the acting agent's row, then
each subject's row is locked `FOR SHARE` in the order of the IDs: a revocation takes the audit lock before a row
(`agents.fullaccess`, **Locks**), so it either came first and the statement is refused, or it waits for the commit.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import fullaccess, steps, store
from agent_hub.auth.keys import Principal
from agent_hub.crypto.agent import ACCESS_FULL
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification

ACT = "agent_access"
"""The entry type, and the name of the act in its audit row and its notification."""
MAX_SUBJECTS = 16
"""The most agents one batch states: each is a step with rows of its own, and the request stays short."""
_SUBJECT = "SELECT state, user_id, confirmed_at IS NOT NULL FROM hub.agent WHERE id = %s FOR SHARE"


def states(body: object) -> bool:
    """Whether an entry's body states the kind of access of an agent (`agent_access`)."""
    return isinstance(body, dict) and body.get("type") == ACT


def subjects(entries: Sequence[object]) -> list[UUID]:
    """The agents the `agent_access` entries of `entries` state to have full access, in the order of their IDs: `403
    forbidden` for an entry that states another kind or names no agent, `400 request_invalid` for more than
    `MAX_SUBJECTS`."""
    found: set[UUID] = set()
    for entry in entries:
        body = entry.get("body") if isinstance(entry, dict) else None
        if not isinstance(body, dict) or body.get("type") != ACT:
            continue
        subject, access = body.get("subject"), body.get("access")
        if access != ACCESS_FULL or not isinstance(subject, str):
            raise HubError("forbidden")
        try:
            found.add(UUID(subject))
        except ValueError:
            raise HubError("forbidden") from None
    if len(found) > MAX_SUBJECTS:
        raise HubError("request_invalid", detail={"pointers": ["/entries"]})
    return sorted(found)


def _require_subject(connection: psycopg.Connection[Any], subject: UUID, user: UUID) -> None:
    """`subject` is an active, confirmed agent of `user` with full access by the hub's row, held until the commit."""
    row = connection.execute(_SUBJECT, (subject,)).fetchone()
    if row is None or row[0] != "active" or row[1] != user or not row[2]:
        raise HubError("forbidden")
    if fullaccess.kind_of(connection, subject) != ACCESS_FULL:
        raise HubError("forbidden")


def taken(
    connection: psycopg.Connection[Any], principal: Principal, entries: Sequence[object], now: datetime
) -> list[Notification]:
    """The caller states full access for the agents of `entries` in this transaction (module docstring); the
    notifications to publish after the commit. Nothing for a browser session."""
    if principal.kind != "agent":
        return []
    agent = fullaccess.require_active_full(connection, principal)
    held = connection.execute("SELECT NOT own_identity FROM hub.agent WHERE id = %s", (agent.agent_id,)).fetchone()
    if held is None or not held[0] or store.has_passkey(connection, agent.user_id):
        raise HubError("forbidden")
    told: list[Notification] = []
    for subject in subjects(entries):
        if subject == agent.agent_id:
            raise HubError("forbidden")
        _require_subject(connection, subject, agent.user_id)
        told += steps.taken(connection, principal, ACT, subject, now)
    return told
