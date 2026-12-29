"""Whether a session may read production logs (ADR-775 section 3 as amended on 2026-12-23: the permitted provider
families only).

Production logs may carry personal data, and the exception that admits them to a model covers the permitted provider
families only (`model.provision.LOG_PROVIDERS`): the first program's family `claude` and the second program's family
`openai`: the first and the second agent program's provider families are treated alike. A session reads
them only while it runs on an own
access of such a family: the runner's record of the session's model access (`runner.session.model_access`, set when
the session starts and on every switch) is one of the owner's own accesses (`PERMITTED_ACCESS`: `api_key` and
`subscription`; the operator's pool is recorded as `subscription`) **of a program whose family is permitted**: every
family has access kinds of the same names, so the program each session was provisioned for is part of the rule
(`runner.session.agent_program`, `reads.task_outside` with `model.provision.LOG_PROGRAMS`, which covers the asking
session's own row as well; a session whose program is not recorded yet counts as outside - fail closed). The platform
access (OpenRouter), a program of another family or an access not yet known is refused with `rights_denied`. The lines
may reach every session of the task (an instruction to a subagent, a subagent's answer), so the read is refused the
same way (`TASK_NOT_PERMITTED`) while any session of the task that has not ended runs outside the permitted families,
on an access not yet known or is resuming (`loki.reads.task_outside`). While a query executes and after it succeeded
the task's sessions never start on, resume on or move to such an access either (`loki.reads.task_read`; the hub orders
none, and the runner's check refuses one, `model.ordered.outside`).

The hub checks the same rule again over its own record of the task's sessions before it queries (`agent_hub.loki.
service`); the runner holds no login of the log store - the hub runs the query (ADR-538, ADR-775 section 1).
"""

from __future__ import annotations

from typing import Any

from agent_runner.loki import reads
from agent_runner.model.provision import ACCESS_KINDS, LOG_PROGRAMS, LOG_PROVIDERS
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session as store_session
from agent_runner.subscription_kinds import SUBSCRIPTIONS

PERMITTED_ACCESS = ACCESS_KINDS
"""The model accesses of a permitted provider family that may read production logs: the owner's own `api_key` and
`subscription` of its family (and the organization's subscriptions, recorded as `subscription`) - never `platform`."""
PROVIDER_NAMES = " and ".join(entry.company for entry in SUBSCRIPTIONS if entry.family in LOG_PROVIDERS)
"""The permitted providers as a person reads them (the registry of the subscription kinds)."""
NOT_PERMITTED = (
    f"Production logs may only be read by sessions that run on an own model access of the providers {PROVIDER_NAMES},"
    " not on DFX access or another provider (personal-data exception of the log store)."
)
TASK_NOT_PERMITTED = (
    "Production logs may only be read while every running session of this task runs on an own model access of the"
    f" providers {PROVIDER_NAMES}, not on DFX access or another provider (personal-data exception of the log store)."
)


def permitted(session: Any) -> bool:
    """The session runs on an own access kind of a permitted family (module docstring); its program is checked with
    the task's sessions (`reads.task_outside`)."""
    return session.model_access in PERMITTED_ACCESS


async def check(context: Any, session: Any) -> None:
    """`CheckFailed` (`rights_denied`) unless the session and every running session of its task run on an access of a
    permitted provider family."""
    if not permitted(session):
        raise CheckFailed("rights_denied", message=NOT_PERMITTED)
    async with store_session(context.pool) as conn:
        outside = await reads.task_outside(conn, session.task_id, PERMITTED_ACCESS, LOG_PROGRAMS)
    if outside:
        raise CheckFailed("rights_denied", message=TASK_NOT_PERMITTED)
