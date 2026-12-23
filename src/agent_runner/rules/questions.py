"""The hub's question rule on the device (ADR-2194, the switch `work_through`; rule E-76, ADR-820).

The owner's order of 2026-12-23: sessions work their task through to the end and ask a person only for what a person
alone can do. The hub names the closed list of such reasons in the device state (`question_rule`,
`agent_hub.sessions.question_rule`); the runner applies it and has none of its own:

- the rule with the start of every main session whose guest has the change `WORK-THROUGH` (`amend`, also a resumed
  session, whose guest keeps the rule of its newest start): its guest refuses `AskUserQuestion`, which carries no
  reason, instead of passing it on (`agent_guest.questions`); a subagent gets none (it never asks a person), an older
  guest neither (its contract is closed);
- the record of what that start handed the guest, in the runner's own store (`runner.session_question_rule`, migration
  `20261223111312_session_question_rule`): the reasons, or null when it handed none. The guest's `session.state
  sandbox_ready`, seen by the observer `rules.questions` (`observe`, `rules/session_state.py`), says it accepted a
  start. Every start the runner prepares is an attempt of its own (`runner.session_question_attempt`, migration
  `20261223203015_session_question_attempt`, #2335, Review 2 of #2310 finding 2): a new identity stored with the rule
  that start hands, and the form of acknowledgement it expects (`by_attempt`: its request named the attempt). The guest
  only acknowledges which start it accepted, and the runner promotes the rule it stored itself: a guest with the change
  `WORK-THROUGH-HANDOVER` names the attempt (`question_attempt`), which counts only for an attempt prepared with it; a
  guest with `WORK-THROUGH-ACCEPTED` alone names a rule (`question_rule`, null for none), which counts only when an
  outstanding attempt prepared without its identity handed exactly that rule, the newest such one (Review 2 of #2335,
  finding 5). Either way the attempt's rule becomes the record and that attempt and every older one go; an
  acknowledgement that matches no outstanding attempt in the form it expects - an attempt never issued or already
  acknowledged, a rule (also null) no outstanding attempt handed, an acknowledgement that names less than its start
  expects - changes nothing and is logged (`question_ack_unmatched`): the record stays as it was. So a start whose
  answer was lost and that the runner prepared again with another rule - the guest refuses the second request
  `id_conflict`, which the resume takes as accepted - leaves the record at the first request's rule, also when its
  `sandbox_ready` comes late. For an older guest, whose record names neither, the request's rule kept as `pending`
  while the start is prepared (`amend`) becomes the record on a `sandbox_ready`, as before, but only while the newest
  outstanding attempt was prepared without its identity; after one prepared with it such a record changes nothing. A
  start the older guest refused, or a retry with the same rule, never changes what the guest holds, but a retry with
  another rule can, in both directions (the honest limit of ADR-2194). It survives a restart of the daemon;
- the pre-check of `human.question`, `human.approval` and `person.request` (`check`, registered in
  `op_prechecks.py`): a main session whose newest start handed its guest the rule is refused with
  `question_needs_reason` and the guest's sentence (`agent_guest.questions.REFUSED`) unless its `reason` is one of the
  reasons that start carried - registered `rejected` at the hub like every local refusal, so the refusals are counted
  per type, state and error code (`list_workgroup_operations` with `group_by` `type`, the audit `operation.rejected`).

The pre-check and the guest therefore agree about a session whose guest acknowledges the start it accepted: the guest
passes `AskUserQuestion` on as a `human.question` without a reason exactly when its start held no rule, and exactly
then the pre-check checks nothing, so a question the guest passed on is never refused (no session believes it asked
while nobody sees the question). The guarantee holds for a start the runner recorded an attempt for; after an
acknowledgement that matches no outstanding attempt, for example for a start an older runner prepared, the previous
record stays until the next start: with a rule it refuses every question the guest passes on, without one (or without
a record) the session is unchecked until then.
For an older guest of `WORK-THROUGH` the record can also differ after a retried start that changed the rule (above).
Such a session is unchecked until its next start - the switch was off or went on later, the hub is older, the guest
lacks the change, the session started on a runner before this record, or the hub's rule was out of form.

Without the field (an older hub, which has no such decision) or with null (the switch off) nothing is handed and
nothing is checked: a `reason` a session sends is not checked, but it is not dropped either - it travels with the
operation, the situation view shows it with a `human.question` or `human.approval`, and the task a `person.request`
captures ends its description with it (`agent_runner.operations.register.described`), whatever the switch says. A
value in another form is no silent default: the start hands no rule, records none, and the runner logs it
(`runner.rules question_rule_unusable`, as for the early-stop rule) with every start it concerns, so the hub's defect
stays visible on the device.

A subagent is never checked here: the hub denies its `human.question`, `human.approval` and `person.request` with
`rights_denied` (check H4, ADR-076 section 3, HOT-53), whatever the switch, and that answer stays the one it gets.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from psycopg.types.json import Jsonb

from agent_guest import questions as guest_rule
from agent_runner.crypto.ids import uuid7
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import QUESTION_ATTEMPT, QUESTION_RULE, current_guest

FIELD = "question_rule"
"""The field of the device state that names the hub's rule."""
TYPES = ("human.question", "human.approval", "person.request")
"""The operation types the rule gates (ADR-2194 decision 3: `person.request` follows the same list)."""
UNUSABLE = "runner.rules question_rule_unusable reason=form"
"""The log line of a start for which the device state named a rule out of form (module docstring)."""
_PENDING = (
    "INSERT INTO runner.session_question_rule (session_id, reasons, pending, updated_at)"
    " VALUES (%s, NULL, %s, now())"
    " ON CONFLICT (session_id) DO UPDATE SET pending = EXCLUDED.pending, updated_at = EXCLUDED.updated_at"
)
"""What a prepared start hands (`amend`): `{reasons}`, the list or null; what the guest holds is not changed yet."""
_ACCEPTED = (
    "UPDATE runner.session_question_rule SET reasons = CASE WHEN jsonb_typeof(pending->'reasons') = 'array'"
    " THEN pending->'reasons' END, pending = NULL, updated_at = now() WHERE session_id = %s AND pending IS NOT NULL"
)
"""The guest accepted the prepared start (`observe`, a guest before `WORK-THROUGH-ACCEPTED`): what it handed is what
the guest holds from now on."""
_ATTEMPT = (
    "INSERT INTO runner.session_question_attempt (attempt_id, session_id, reasons, by_attempt, created_at)"
    " VALUES (%s, %s, %s, %s, clock_timestamp())"
)
"""A start being prepared (`amend`): its own identity with the reasons it hands, null for none, and the form of the
acknowledgement it expects (`by_attempt`: the request named the attempt, module docstring)."""
_BY_ID = (
    "SELECT attempt_id::text, reasons FROM runner.session_question_attempt WHERE attempt_id = %(attempt)s::uuid"
    " AND session_id = %(session)s AND by_attempt"
)
"""The outstanding attempt a guest of `WORK-THROUGH-HANDOVER` acknowledged by its identity, only one whose request
named it (at most one row, the primary key)."""
_BY_RULE = (
    "SELECT attempt_id::text, reasons FROM runner.session_question_attempt WHERE session_id = %(session)s"
    " AND reasons IS NOT DISTINCT FROM %(reasons)s AND NOT by_attempt"
    " ORDER BY created_at DESC, attempt_id DESC LIMIT 1"
)
"""The newest outstanding attempt prepared without its identity that handed exactly the rule a guest of
`WORK-THROUGH-ACCEPTED` named (at most one row, index `session_question_attempt_session`): an attempt whose request
named its identity is acknowledged only by it, never by a rule alone."""
_NEWEST = (
    "SELECT by_attempt FROM runner.session_question_attempt WHERE session_id = %s"
    " ORDER BY created_at DESC, attempt_id DESC LIMIT 1"
)
"""Whether the newest outstanding attempt of the session expects its identity back (at most one row, index
`session_question_attempt_session`): an acknowledgement that names neither field counts only when it does not."""
_SETTLED = (
    "DELETE FROM runner.session_question_attempt WHERE session_id = %(session)s AND (created_at, attempt_id) <="
    " (SELECT created_at, attempt_id FROM runner.session_question_attempt WHERE attempt_id = %(attempt)s::uuid)"
)
"""The acknowledged attempt and every older one of the session go (index `session_question_attempt_session`)."""
_NEWER = "SELECT EXISTS (SELECT 1 FROM runner.session_question_attempt WHERE session_id = %s)"
"""After `_SETTLED`: whether a start prepared later is still outstanding."""
_TAKEN = (
    "INSERT INTO runner.session_question_rule (session_id, reasons, pending, updated_at)"
    " VALUES (%(session)s, %(reasons)s, NULL, now())"
    " ON CONFLICT (session_id) DO UPDATE SET reasons = EXCLUDED.reasons, updated_at = now(),"
    " pending = CASE WHEN %(newer)s THEN runner.session_question_rule.pending END"
)
"""The guest acknowledged an attempt: the reasons the runner stored with it are what the guest holds from now on.
`pending` stays only while a start prepared later is outstanding (`_NEWER`)."""
_FORGOTTEN = "DELETE FROM runner.session_question_attempt WHERE session_id = %s"
"""An older guest accepted a start (`_ACCEPTED`): no outstanding attempt of the session can be told apart any more."""
UNMATCHED = "runner.rules question_ack_unmatched"
"""The log line of an acknowledgement no outstanding attempt matches (module docstring)."""
_CARRIED = "SELECT reasons FROM runner.session_question_rule WHERE session_id = %s"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
ACCEPTED_STATE = "sandbox_ready"
"""The guest's `session.state` with which it accepted a start (`agent_guest.sessions`, the create and the resume)."""


class RuleMissing(Exception):
    """The device state names `question_rule` in a form the runner cannot apply (rule E-76, ADR-820 §4 and §5): no
    rule is handed, and the runner logs it (`UNUSABLE`) instead of applying a rule of its own."""


def of(desired: Mapping[str, object] | None) -> dict[str, Any] | None:
    """The rule the device state names (`question_rule`): None when the hub names none - null, the switch `work_through`
    off, or absent, a hub older than the rule -, then nothing is handed or checked. `RuleMissing` for a value in another
    form."""
    found = (desired or {}).get(FIELD)
    if found is None:
        return None
    reasons = guest_rule.reasons_of(found)
    if reasons is None or not isinstance(found, Mapping):
        raise RuleMissing("question_rule is not {reasons} with one to 16 distinct reason names")
    return {"reasons": list(found["reasons"])}


def _desired(context: Any) -> Mapping[str, object] | None:
    """The device state of the last reconcile (`SessionEnv.desired`); None before the first one."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports this area

    service = running_service(context)
    return None if service is None else service.env.desired


def _log(context: Any, line: str) -> None:
    """A line of the daemon's log, as `agent_runner.rules.early_stop` writes its `early_stop_unusable`."""
    context.log.write(line + "\n")
    context.log.flush()


async def _prepared(pool: Any, session_id: str, reasons: list[str] | None, *, acknowledges: bool) -> str:
    """What the start being prepared hands its guest, kept until the guest accepts it (module docstring): `pending`, and
    the attempt of this start with its reasons and whether its request names it (`acknowledges`); its identity."""
    attempt = str(uuid7())
    held = None if reasons is None else Jsonb(reasons)
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(_PENDING, (session_id, Jsonb({"reasons": reasons})))
        await conn.execute(_ATTEMPT, (attempt, session_id, held, acknowledges))
    return attempt


async def _acknowledged(conn: Any, session: LocalSession, body: Mapping[str, Any]) -> tuple[str, Any] | None:
    """The outstanding attempt the guest's record acknowledges, `(attempt_id, reasons)`: by its identity
    (`question_attempt`), else the newest that handed exactly the rule it names (`question_rule`); None when none
    matches. The caller has checked that the record names one of them."""
    if guest_rule.ATTEMPT in body:
        named = body[guest_rule.ATTEMPT]
        if not isinstance(named, str) or not _UUID_RE.fullmatch(named):
            return None
        found = {"attempt": named, "session": session.id}
        row = await (await conn.execute(_BY_ID, found)).fetchone()
    else:
        rule = body[guest_rule.FIELD]
        if rule is not None and guest_rule.reasons_of(rule) is None:
            return None  # out of the contract's form: the guest journaled what its schema refuses
        reasons = None if rule is None else Jsonb(list(rule["reasons"]))
        row = await (await conn.execute(_BY_RULE, {"session": session.id, "reasons": reasons})).fetchone()
    return None if row is None else (str(row[0]), row[1])


async def observe(journal: Any, conn: Any, session: LocalSession, body: Mapping[str, Any]) -> None:
    """The guest's `session.state` of a main session: with `ACCEPTED_STATE` it accepted a start, whose rule is from now
    on what it holds (module docstring), in the transaction of the journal's record. A guest with the change
    `WORK-THROUGH-HANDOVER` names that start's attempt, a guest with `WORK-THROUGH-ACCEPTED` its rule: the rule the
    runner stored with the attempt acknowledged becomes the record (`_TAKEN`), whichever start it prepared last; an
    acknowledgement no outstanding attempt matches changes nothing and is logged (`UNMATCHED`). A record of an older
    guest names neither: the prepared start's rule (`pending`) becomes the record, as before (#2310, #2335), but only
    while the newest outstanding attempt was prepared without its identity (`_NEWEST`); after a start whose request
    named it, such a record is a downgraded acknowledgement and changes nothing either (Review 2 of #2335,
    finding 5)."""
    if session.depth != 0 or body.get("state") != ACCEPTED_STATE:
        return
    if guest_rule.ATTEMPT not in body and guest_rule.FIELD not in body:
        newest = await (await conn.execute(_NEWEST, (session.id,))).fetchone()
        if newest is not None and newest[0]:
            journal.env.log(f"{UNMATCHED} session={session.id} attempt=")
            return
        await conn.execute(_ACCEPTED, (session.id,))
        await conn.execute(_FORGOTTEN, (session.id,))
        return
    found = await _acknowledged(conn, session, body)
    if found is None:
        named = body.get(guest_rule.ATTEMPT)
        shown = named if isinstance(named, str) and _UUID_RE.fullmatch(named) else ""
        journal.env.log(f"{UNMATCHED} session={session.id} attempt={shown}")
        return
    attempt, reasons = found
    await conn.execute(_SETTLED, {"session": session.id, "attempt": attempt})
    newer = await (await conn.execute(_NEWER, (session.id,))).fetchone()
    held = None if reasons is None else Jsonb(reasons)
    await conn.execute(_TAKEN, {"session": session.id, "reasons": held, "newer": bool(newer and newer[0])})


async def carried(pool: Any, session_id: str) -> list[str] | None:
    """The reasons the newest start of the session handed its guest; None when it handed none or no start of this
    runner recorded one."""
    async with pool.connection() as conn:
        row = await (await conn.execute(_CARRIED, (session_id,))).fetchone()
    if row is None or not isinstance(row[0], list):
        return None
    return [str(item) for item in row[0]]


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    """The rule with the start of a main session whose guest applies it, and what the start hands, kept until the guest
    accepts it (module docstring): none for a guest without the change and for a rule out of form, which is logged."""
    if session.depth != 0:
        return
    rule: dict[str, Any] | None = None
    acknowledges = False
    if await current_guest(context.pool, session.vm_id, QUESTION_RULE):
        try:
            rule = of(_desired(context))
        except RuleMissing:
            _log(context, f"{UNUSABLE} session={session.id}")
        acknowledges = await current_guest(context.pool, session.vm_id, QUESTION_ATTEMPT)
    reasons = None if rule is None else rule["reasons"]
    attempt = await _prepared(context.pool, session.id, reasons, acknowledges=acknowledges)
    if rule is not None:
        request[guest_rule.FIELD] = rule
    if acknowledges:
        request[guest_rule.ATTEMPT] = attempt


async def check(request: PrecheckRequest) -> PrecheckResult:
    """The pre-check of `human.question`, `human.approval` and `person.request` (module docstring): against the reasons
    the session's newest start handed its guest, nothing when it handed none."""
    session = request.session
    if session.depth != 0:
        return PrecheckResult()
    reasons = await carried(request.context.pool, session.id)
    if reasons is None:
        return PrecheckResult()
    if request.params.get("reason") not in reasons:
        raise CheckFailed(guest_rule.CODE, message=guest_rule.REFUSED)
    return PrecheckResult()
