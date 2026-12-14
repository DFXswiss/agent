"""Whether a session may read production logs (ADR-775 section 3: Anthropic only).

Production logs may carry personal data, and the exception that admits them to a model covers Anthropic's models only.
A session reads them only while it runs on an access to Anthropic: the runner's record of the session's model access
(`runner.session.model_access`, set when the session starts and on every switch) is one of the owner's own Anthropic
accesses (`model.provision.CREDENTIAL_KINDS`: `api_key` and `subscription`, whose upstream is the Anthropic API; the
operator's pool is recorded as `subscription`) **of the first agent program**: the second program's family has access
kinds of the same names (owner decision of 2026-12-14), so the program each session was provisioned for is part of
the rule (`runner.session.agent_program`, `reads.task_outside`, which covers the asking session's own row as well; a
session whose program is not recorded yet counts as outside - fail closed). The platform access (OpenRouter) or an
access not yet known is refused with `rights_denied`. The lines may reach every session of the task (an instruction
to a subagent, a subagent's answer), so the read is refused the same way (`TASK_NOT_ANTHROPIC`) while any session of
the task that has not ended runs outside Anthropic, on an access not yet known or is resuming
(`loki.reads.task_outside`). While a query executes and after it succeeded the task's sessions never start on, resume
on or move to such an access either (`loki.reads.task_read`; the hub orders none, and the runner's check refuses
one, `model.ordered.outside`).

The hub checks the same rule again over its own record of the task's sessions before it queries (`agent_hub.loki.
service`); the runner holds no login of the log store - the hub runs the query (ADR-538, ADR-775 section 1).
"""

from __future__ import annotations

from typing import Any

from agent_runner.loki import reads
from agent_runner.model.provision import CLAUDE, CREDENTIAL_KINDS
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session as store_session

ANTHROPIC_ACCESS = frozenset(CREDENTIAL_KINDS[CLAUDE])
"""The model accesses that run on Anthropic's models (the owner's `anthropic_api_key` and `claude_subscription`)."""
NOT_ANTHROPIC = (
    "Production logs may only be read by sessions that run on an Anthropic model (personal-data exception of the log"
    " store)."
)
TASK_NOT_ANTHROPIC = (
    "Production logs may only be read while every running session of this task runs on an Anthropic model"
    " (personal-data exception of the log store)."
)


def anthropic(session: Any) -> bool:
    """The session runs on an access to Anthropic's models (module docstring)."""
    return session.model_access in ANTHROPIC_ACCESS


async def check(context: Any, session: Any) -> None:
    """`CheckFailed` (`rights_denied`) unless the session and every running session of its task run on Anthropic."""
    if not anthropic(session):
        raise CheckFailed("rights_denied", message=NOT_ANTHROPIC)
    async with store_session(context.pool) as conn:
        outside = await reads.task_outside(conn, session.task_id, ANTHROPIC_ACCESS)
    if outside:
        raise CheckFailed("rights_denied", message=TASK_NOT_ANTHROPIC)
