"""Revocation of agents (11-agent-access.md section 5.3, ADR-056 section 5): `DELETE /v1/me/agents/{id}`,
`DELETE /v1/me/agents` and `POST /v1/session/end` signed by an agent (it ends its own access, decisions KOR-24).

In one transaction the agents are revoked (state, time, sealed identity deleted, audit `agent.revoke`) and, when an
agent did it, the user is notified once per revoked agent (`agent_revoked:<acting agent>:<revoked agent>`). After the
commit the notifications are published, the open streams and screens of the revoked keys are ended in every hub
process and the device of a revoked session orchestrator gets the hint `session.orchestrator` (the guest ends it).

The same transaction ends what the agents have open (ADR-4880): the sealed device requests they signed become `failed`
(`key_revoked` in their audit rows), and their challenges and approvals nobody acted on are void (`store.revoke`). Every
other way an agent is revoked (the end of its session, a recovery) voids the latter as well, and its requests end by
themselves: no device is served a request of a revoked agent (`requests.store.serves`), and the job `requests.expire`
closes it. The rows of the requests are locked first, then the audit lock, then the agents (`agents.fullaccess`): a
device's answer holds its request's row when it takes the audit lock.
"""

from __future__ import annotations

from uuid import UUID

from agent_hub.agents import lineage, orchestrator, steps, store
from agent_hub.agents.keys import key_id_of
from agent_hub.agents.notify import account_changes
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, held
from agent_hub.auth.keys import Principal
from agent_hub.db.pool import transaction
from agent_hub.http.context import HubContext
from agent_hub.notifications.rules import publish_rows
from agent_hub.stream.publish import close_keys

_ACTIVE = (
    "SELECT id FROM hub.agent WHERE user_id = %(user)s AND state IN ('confirmed', 'active')"
    f" AND (%(agent)s::uuid IS NULL OR id IN ({lineage.BELOW}))"
)
"""The agents a revocation ends: the one it names and every agent that one confirmed (ADR-5003), or all of them."""


def revoke_agents(context: HubContext, user: UUID, agent_id: UUID | None, by: Principal | None = None) -> list[UUID]:
    """Revoke the agent `agent_id` of the user (`404 not_found` for an unknown or foreign one) and with it the agents it
    confirmed (`agents.lineage`), or every confirmed or active agent of the user for None; the IDs revoked now (an agent
    revoked before is not repeated). `by` is who asked for it: the person's agent with full access takes the step with
    its own proof, decided before the revocation, which may end that agent itself (`agents.steps`, ADR-5003)."""
    from agent_hub.requests import store as requests  # noqa: PLC0415 - the requests module imports the agents' store

    now = context.clock()
    with transaction(context.pool) as connection:
        ending = [row[0] for row in connection.execute(_ACTIVE, {"user": user, "agent": agent_id}).fetchall()]
        ended = requests.fail_agents(connection, user, ending) if ending else []
        # before the agents' rows: the end of a session takes the row of its orchestrator behind the audit lock
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        if by is not None:
            # each agent revoked below tells the person by itself (`agent_revoked`)
            act = "agents_revoke" if agent_id is None else "agent_revoke"
            steps.taken(connection, by, act, agent_id or user, now, told=True)
        if agent_id is None:
            revoked = store.revoke_all(connection, user, now)
        else:
            revoked = store.revoke_tree(connection, user, agent_id, now)
        with held(connection):  # one append however many requests ended (ADR-1191)
            for row in ended:
                requests.audit_state(
                    connection,
                    row,
                    requests.FAILED,
                    now=now,
                    actor=requests.Actor("user", user),
                    error_code="key_revoked",
                )
        notices = account_changes(connection, user, "agent_revoked", now, targets=revoked)
        hints = orchestrator.session_hints(connection, revoked)
    publish_rows(notices, context.pool)
    close_keys(user, [key_id_of(agent) for agent in revoked])
    orchestrator.publish_hints(hints)
    return revoked
