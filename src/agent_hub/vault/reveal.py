"""Showing a value of the personal vault to the person's agent with full access (ADR-4749 D7, ADR-5437 section 3;
ADR-101 decision 5 as amended).

A person sees a value of an item of their own personal collection in the web view: the browser opens the item and
shows one field on request. The hub is not asked and never holds a value. The person's agent with full access does the
same with the agent tool (`vault show`), and because no person watches it, the hub decides who may and keeps who did:

- `reveal` is asked before the tool gives out the value, with the item, the version the tool opened and the name of
  the field - never the value.
- The person's own identity is answered `{}` at once, as the web view shows a value without a record.
- An agent proves the act with its own key (`agent_hub.agents.proof`, ADR-4880): the first request answers the
  statement to sign for exactly this item, version and field (`ask`), the second carries the signature. The proof's
  audit rows (`agent.proof`, steps `issued`, `signed`, `acted`) name the agent, the person and the act, its row of
  `hub.agent_proof` the item, and the person is told at once (`agent_act`, published by the route after its commit).
- The agent of an ordinary session is `403 forbidden` `human_only`; an agent without full access as well
  (`credentials.orgkas.own_proof`); a revoked agent is `401 key_revoked`.

Only an item of the caller's own personal collection is known here: every other item, also one the caller reads in a
workgroup's or an organization's collection, is `404 not_found`, as the web view shows no value of those. Another
version than the stored one is `409 version_conflict` with the stored version, and nothing is recorded.

No row of the item is locked: the act changes no item, and the proof takes its own locks in the order of ADR-4880
section 2 (the audit lock, the agent's row, the row of the proof).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import proof as agent_proof
from agent_hub.agents.identity import actor
from agent_hub.agents.scope import orchestrator_agent, session_paired
from agent_hub.auth.keys import Principal
from agent_hub.credentials.orgkas import own_proof
from agent_hub.crypto.encoding import canonical
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification
from agent_hub.vault import store

Connection = psycopg.Connection[Any]
ACT = "vault_reveal"
"""The act an agent with full access proves with its own key before its tool gives out a value (`reveal`)."""
FIELD = r"^[a-z][a-z0-9_]{0,31}$"
"""The name of a field of an item (`contracts/vault/<kind>.json`); the hub never sees its value."""


@dataclass(frozen=True)
class Shown:
    """What a client shows: one field of the item `item_id` in the version it opened."""

    item_id: UUID
    version: int
    field: str


def ask(shown: Shown) -> agent_proof.Ask:
    """What an agent proves before its tool gives out the value: the act `ACT` on the item, over exactly the item, the
    version and the field it opened. The item is personal, so the target names no organization."""
    content = canonical({"field": shown.field, "item_id": str(shown.item_id), "version": shown.version})
    return agent_proof.Ask.of(ACT, str(shown.item_id), content)


def reveal(
    connection: Connection,
    *,
    user: UUID,
    caller: Principal,
    shown: Shown,
    signed: tuple[UUID, str] | None,
    now: datetime,
) -> tuple[dict[str, Any], list[Notification]]:
    """The answer of `POST /v1/vault/items/{id}/reveal` and the notifications to publish after the commit (module
    docstring). `signed`: the ID of the proof and the agent's signature of its statement, None on the first request."""
    item = store.readable(connection, user, shown.item_id)
    if item.collection.scope != store.CRED:
        raise HubError("not_found")
    paired = session_paired(caller)
    if paired and not orchestrator_agent(caller):
        raise HubError("forbidden", detail={"reason": "human_only"})
    if shown.version != item.version:
        raise HubError("version_conflict", detail={"expected": item.version})
    if actor(caller).kind == "user" and not paired:
        if signed is not None:  # a person proves nothing with a key of an agent
            raise HubError("request_invalid", detail={"pointers": ["/proof"]})
        return {}, []
    asked = ask(shown)
    if signed is None:
        return {"proof": own_proof(lambda: agent_proof.issue(connection, caller, asked, now))}, []
    ident, signature = signed
    agent = own_proof(lambda: agent_proof.prove(connection, caller, ident, asked, signature, now))
    return {}, agent_proof.act_on(connection, agent.agent_id, agent.user_id, ident, asked, now)
