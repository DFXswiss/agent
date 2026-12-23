"""Outbox handler extension of the early-stop check (ADR-027 section 4 `<area>/outbox.py:HANDLERS`; pull request
#2194).

It runs after the base handler of the item kind `audit`, which checked the action, its detail and `device:session`
and wrote the audit row, in the same savepoint. For `session.stopped_early {rule, cause, at}` - the guest of a main
session on the pushing device found that the final text of a turn matched the hub's rule version `rule` with the kind
`cause` (`at` the time of the guest's idle record, which the hub does not compare: the case is bound to the session's
newest `idle` or `suspended` transition, `store.record`) - it stores the case with the pushing device, the one whose
runner sent the report and so carries this change (two statements); the job
`earlystop.decide` decides it while the switch `work_through` is on. The case of a subagent is refused
(`request_invalid`): a guest never reports one, and a subagent reports to its main agent. Other audit actions pass
unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import AuditBody

from . import store

ACTION = "session.stopped_early"
_SESSION = "SELECT org_id, wg_id, task_id, depth FROM hub.session WHERE id = %s"


def audit(item: ItemContext, body: AuditBody) -> None:
    """Store the case of a `session.stopped_early` report (module docstring)."""
    if body.action != ACTION:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    row = item.connection.execute(_SESSION, (body.session_id,)).fetchone()
    org_id, wg_id, task_id, depth = cast(tuple[UUID, UUID, UUID, int], row)  # the base handler found the session
    if depth != 0:
        raise HubError("request_invalid")
    session_id, rule, cause = UUID(str(body.session_id)), int(body.detail["rule"]), str(body.detail["cause"])
    report = store.Report(org_id, wg_id, task_id, session_id, rule, cause, item.device)
    store.record(item.connection, report, item.push.now)


HANDLERS: Mapping[str, Handler] = {"audit": audit}
