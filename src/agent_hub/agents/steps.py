"""A step of the person on the account's agents, sign-in and keys that the person's agent with full access takes
(ADR-5003).

Such a step has no gesture of its own: the person takes it with a signed request of the browser session, and the agent
with the signed request of its own key, through the same route. The request's signature binds the act, its target and
its content, and its nonce is used once (`agent_hub.auth.gate`), so the agent's proof is that signature. What the
request gate cannot know is whether the person revoked the agent since. `taken` decides it in the transaction of the
step, and does the three things every such step owes the person:

- the one check of an agent with full access (`agents.fullaccess.require_active_full`), which holds the agent's row
  until the commit: a revocation waits for a step that runs, or came first and the step is refused,
- an audit row `agent.proof` with `proof: agent_key`, the person as actor and the agent beside them, so the step is
  never taken for a gesture of the person,
- the notification `agent_act`, which the caller publishes after its commit; `told` for a step that already tells the
  person with a notification of its own (`agent_revoked`, `passkey_removed`, ...).

For a browser session it does nothing. Every route of `agents.scope.FULL_ACCESS_STEPS` and every entry of an
organization that needs the person (`orgs.routes`) calls it; `tests/platform/hub/agents/test_steps.py` holds each of
them to it.

**Order.** The caller locks the rows of its step first, then calls this, as `agents.fullaccess` asks (**Locks**). A step
that may revoke the acting agent itself calls it before it does.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from agent_hub.agents.fullaccess import require_active_full
from agent_hub.agents.notify import agent_act
from agent_hub.agents.proof import AUDIT, DETAIL
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.keys import Principal
from agent_hub.notifications.rules import Notification

TARGET_KIND = "agent_step"
TARGET_LENGTH = 128
"""The longest target an audit row names (`agent_hub.audit.chain`)."""


def taken(
    connection: psycopg.Connection[Any],
    principal: Principal,
    act: str,
    target: object,
    now: datetime,
    *,
    told: bool = False,
) -> list[Notification]:
    """The caller `principal` takes the step `act` on `target` in this transaction (module docstring): `401
    key_revoked` for an agent revoked since the request came in, `403 forbidden` for one without full access. The
    notifications to publish after the commit."""
    if principal.kind != "agent":
        return []
    agent = require_active_full(connection, principal)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=agent.user_id,
            action=AUDIT,
            result="ok",
            target_kind=TARGET_KIND,
            target_id=str(target)[:TARGET_LENGTH],
            detail={**DETAIL, "agent": str(agent.agent_id), "act": act, "step": "acted"},
            agent_id=agent.agent_id,
        ),
    )
    return [] if told else agent_act(connection, agent.user_id, agent.agent_id, act, str(target), now)
