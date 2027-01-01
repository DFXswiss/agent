"""Outbox handler extension of the early-stop check (ADR-027 section 4 `<area>/outbox.py:HANDLERS`; pull request
#2194).

It runs after the base handler of the item kind `audit`, which checked the action, its detail and `device:session`
and wrote the audit row, in the same savepoint. For `session.stopped_early {rule, cause, at, turn}` - the guest of a
main session on the pushing device found that the final text of a turn matched the hub's rule version `rule` with the
kind `cause`; `at` is the device time of that turn end's `idle` transition, which the runner enqueued before the report
in the same transaction, and `turn` the number of that turn in the runner's count (#2310; absent from an older runner)
- it stores the case with the pushing device, the one whose runner sent the report and so carries this change, bound
to exactly that turn end (`store.record`, two statements; no case when two `idle` transitions carry that time) and
with its `turn`, which the continuation carries back to the device; the job `earlystop.decide` decides it
while the switch `work_through` is on. A report that names a version of the rule the hub never wrote
(`rule.VERSIONS`), an unknown kind, or the case of a subagent is refused (`request_invalid`): a guest never reports
one, and a subagent reports to its main agent. A report whose turn end the hub does not hold, or whose turn end has its
case already (a replay under a new outbox sequence, a duplicate), stores nothing. Other audit actions pass unchanged.

`session.turn_checked {rule, scope}` (ADR-4681 section 7) is the other answer of the same check: the guest applied the
rule to the final text of the turn and found nothing. The runner enqueues it after the `idle` transition of that turn
end and before anything that follows, so it proves the session's newest transition: its `seq` goes to
`hub.session.checked_turn_seq`, and nothing is stored when that transition is no `idle` (the hub refused the turn's end
or ended the session meanwhile). With `scope` `work` it goes to `hub.session.worked_turn_seq` as well: only the end of
such a turn settles an earlier early stop (`agent_hub.tasks.pending.ended_early_sql`), never the answer to a mere
question (`only`) nor a report that names no scope (an older guest or runner). A version the hub never wrote and a
subagent's session are refused here as well.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.outbox.base import Handler, ItemContext, moment
from agent_hub.outbox.bodies import AuditBody

from . import rule, store

ACTION = "session.stopped_early"
CHECKED = "session.turn_checked"
WORK = "work"
"""The `scope` of a checked turn whose last instruction of a person asked for work (`agent_guest.early_stop.WORK`)."""
_SESSION = "SELECT org_id, wg_id, task_id, depth FROM hub.session WHERE id = %s"
_CHECKED = (
    "UPDATE hub.session s SET checked_turn_seq = t.seq,"
    " worked_turn_seq = CASE WHEN %(work)s::boolean THEN t.seq ELSE s.worked_turn_seq END"
    " FROM (SELECT seq, state FROM hub.session_transition WHERE session_id = %(session)s ORDER BY seq DESC LIMIT 1) t"
    " WHERE s.id = %(session)s AND t.state = 'idle'"
)
"""The session's newest transition is the turn end the report proves (module docstring)."""


def checked(item: ItemContext, body: AuditBody) -> None:
    """Keep that the end of the session's turn was checked (module docstring)."""
    if body.session_id is None or body.detail.get("rule") not in rule.VERSIONS:
        raise HubError("request_invalid")
    row = item.connection.execute(_SESSION, (body.session_id,)).fetchone()
    if row is None or row[3] != 0:
        raise HubError("request_invalid")
    work = body.detail.get("scope") == WORK
    item.connection.execute(_CHECKED, {"session": body.session_id, "work": work})


def audit(item: ItemContext, body: AuditBody) -> None:
    """Store the case of a `session.stopped_early` report or the proof of a `session.turn_checked` one (module
    docstring)."""
    if body.action == CHECKED:
        checked(item, body)
    if body.action != ACTION:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    version, cause = body.detail.get("rule"), body.detail.get("cause")
    if type(version) is not int or version not in rule.VERSIONS or cause not in store.CAUSES:
        raise HubError("request_invalid")
    row = item.connection.execute(_SESSION, (body.session_id,)).fetchone()
    org_id, wg_id, task_id, depth = cast(tuple[UUID, UUID, UUID, int], row)  # the base handler found the session
    if depth != 0:
        raise HubError("request_invalid")
    turn_at = moment(str(body.detail["at"]))
    named = body.detail.get("turn")  # the audit detail schema checked it: a positive integer, or absent (#2310)
    turn = named if type(named) is int else None
    session_id = UUID(str(body.session_id))
    report = store.Report(org_id, wg_id, task_id, session_id, version, str(cause), item.device, turn_at, turn)
    store.record(item.connection, report, item.push.now)


HANDLERS: Mapping[str, Handler] = {"audit": audit}
