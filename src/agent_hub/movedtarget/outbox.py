"""Outbox handler extension of the moved-target check (ADR-027 section 4 `<area>/outbox.py:HANDLERS`; ADR-1316 P9b).

It runs after the base handler of the item kind `audit`, which checked the action, its detail and `device:session`
and wrote the audit row, in the same savepoint. For `session.target_moved {rule, at}` - the guest of a main session
on the pushing device found that the final text of a turn matched the hub's rule version `rule` (`at` the time of the
guest's idle record, `agent_runner.sessions.journal`, which the hub does not compare: the case is bound to the
session's newest `idle` or `suspended` transition, `store.record`) - it stores the case (two statements); the job
`movedtarget.decide` decides it. The case of a subagent is refused (`request_invalid`): a guest never reports one, and
its parent is checked when it ends its turn. Other audit actions pass unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import AuditBody

from . import store

ACTION = "session.target_moved"
_SESSION = "SELECT org_id, wg_id, task_id, depth FROM hub.session WHERE id = %s"


def audit(item: ItemContext, body: AuditBody) -> None:
    """Store the case of a `session.target_moved` report (module docstring)."""
    if body.action != ACTION:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    row = item.connection.execute(_SESSION, (body.session_id,)).fetchone()
    org_id, wg_id, task_id, depth = cast(tuple[UUID, UUID, UUID, int], row)  # the base handler found the session
    if depth != 0:
        raise HubError("request_invalid")
    session_id, rule = UUID(str(body.session_id)), int(body.detail["rule"])
    store.record(item.connection, store.Report(org_id, wg_id, task_id, session_id, rule), item.push.now)


HANDLERS: Mapping[str, Handler] = {"audit": audit}
