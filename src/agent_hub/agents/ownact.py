"""An act an agent with full access takes in the place of its person, where no gesture is asked (ADR-4749, ADR-5429).

Some steps were kept for the person without asking a passkey: the hub refused every agent there, or admitted the key
that signed and nobody else. An agent to which its person gave full access takes such a step as itself. Its proof is
the request it signed with its own key; no challenge is issued, because the person proves nothing there either.

`acted` is the one way in. It decides inside the act's transaction (`agent_hub.agents.fullaccess.require_active_full`),
so an agent revoked after the request gate took the request does nothing. It writes the audit row `agent.proof` with
`proof: agent_key` and the step `acted`, whose actor is the person and whose `agent_id` is the agent, never a gesture
of the person, and it returns the notice for the person (`agent_act`), which the caller publishes after the commit.

**Locks.** The caller locks the rows of its act first and calls `acted` afterwards: the check takes the hub's global
audit lock and then the agent's row (ADR-4880 section 2). An act whose writes lock rows step by step therefore writes
first and calls `acted` last; a refusal rolls all of it back.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from agent_hub.agents.fullaccess import require_active_full
from agent_hub.agents.notify import agent_act
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.keys import Principal
from agent_hub.notifications.rules import Notification

AUDIT = "agent.proof"
SCREEN_PASS = "screen_pass"
"""A pass to a screen the person opened (`POST /v1/vnc/{request}/passes`)."""
SCREEN_KEY = "screen_key"
"""The key of a screen the person opened, asked of its device (a follow-up of the person's `vnc.open`)."""
SCREEN_JOIN = "screen_join"
"""The client end of a screen the person opened (`GET /v1/vnc/{request}`)."""
HOST_SWITCH = "host_switch"
"""The switch of the person's laptop bridge (`PUT /v1/me/host`) by the hosted orchestrator."""
HOST_RELEASE = "host_release"
"""The release of the person's laptop bridge to a workgroup (`PUT /v1/workgroups/{wg}/host`) by the hosted
orchestrator."""
HOST_TAKE = "host_take"
"""A request of the person's bridge taken by the hosted orchestrator (`POST /v1/me/host/poll`, ADR-5552); the target
is the operation."""
HOST_ANSWER = "host_answer"
"""The hosted orchestrator's recorded answer to a request it took (`POST /v1/me/host/answer`, ADR-5552)."""
HOST_GATE = "host_gate"
"""An order of the hosted orchestrator for the gate of the person's laptop (`PUT /v1/me/host` with `gate`, ADR-5576);
the target is the order."""
ACTS = frozenset({SCREEN_PASS, SCREEN_KEY, SCREEN_JOIN, HOST_SWITCH, HOST_RELEASE, HOST_TAKE, HOST_ANSWER, HOST_GATE})


def acted(
    connection: psycopg.Connection[Any], principal: Principal, act: str, target: object, now: datetime
) -> list[Notification]:
    """The agent that signed the request takes `act` on `target` for its person (module docstring): `401 key_revoked`
    for a revoked agent, `403 forbidden` for everybody without full access; else the audit row and the rows of the
    notice for the person, to publish after the commit."""
    if act not in ACTS:
        raise ValueError("unknown act")
    agent = require_active_full(connection, principal)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=agent.user_id,
            action=AUDIT,
            result="ok",
            target_kind="agent_proof",
            target_id=str(target),
            detail={"proof": "agent_key", "agent": str(agent.agent_id), "act": act, "step": "acted"},
            agent_id=agent.agent_id,
        ),
    )
    return agent_act(connection, agent.user_id, agent.agent_id, act, str(target), now)
