"""The stand-in operation of the GitHub identity resolution for a read no task operation makes (ADR-078, ADR-636): the
background reads of a task - the conflict watch (`github.watch`) and the auto-merge facts (`github.automerge`) -
resolve the identity the task's operations use with `Stand`, an operation of the task in its workgroup with the nil ID
(`NIL`), acting for the task owner (`client_data`). The branch keeper, whose stand-in this was (`github.keeper.Stand`),
left the runner with ADR-1316 work package P9a, the moved-target check (`github.moved_target`) with P9b. The
stand-ins of a person's own read of pull requests (`Reader`, `Scope`) went with the device's pull status (ADR-1316 work
package P2) and the repository overview (P1), and with them the path of a person's own read (`own_read`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.github import identity
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubTransportError

NIL = "00000000-0000-0000-0000-000000000000"
STAND_IN_TYPE = "github.push"
"""The operation type of the stand-in operation of the identity resolution: a write to a branch."""


@dataclass(frozen=True)
class Stand:
    """The stand-in operation of the identity resolution: an operation of the task in its workgroup
    (`credentials.acting.Acting`)."""

    owner_id: str
    wg_id: str
    type: str = STAND_IN_TYPE
    id: str = NIL
    params: Mapping[str, Any] = field(default_factory=dict)
    task_id: str | None = None
    session_id: str | None = None
    """The session the round reads for (named by the alarm line, `identity.foreign`)."""


class Skip(Exception):
    """The round does nothing for the pull request; the reason (`identity`, or the caller's own) is logged."""


async def client_data(
    env: SessionEnv, session: LocalSession, owner: str
) -> tuple[Any, dict[str, Any], WorkgroupSettings]:
    """The stand-in for the task owner `owner`, the data of the identity the task's operations use
    (`identity.resolve`) and the workgroup's settings; `Skip("identity")` when no identity resolves."""
    async with env.transaction() as conn:
        settings = await workgroup_settings.load(conn, env.storage_key, session.wg_id)
    operation = cast(Any, Stand(owner, session.wg_id, task_id=session.task_id, session_id=session.id))
    try:
        found = await identity.resolve(PrecheckRequest(env.context, operation, session, settings, {}))
    except (CheckFailed, HubTransportError):
        raise Skip("identity") from None
    if found is None:
        raise Skip("identity")
    return operation, found.data(), settings
