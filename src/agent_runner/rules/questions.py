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
  start. A guest with the change `WORK-THROUGH-ACCEPTED` names in that record the rule of the very start it accepted,
  and exactly that rule becomes the record (#2310, Review 2 of #2194 finding 2): a start whose answer was lost and
  that the runner prepared again with another rule - the guest refuses the second request `id_conflict`, which the
  resume takes as accepted - leaves the record at the first request's rule, also when its `sandbox_ready` comes late.
  For an older guest, whose record names none, the request's rule kept as `pending` while the start is prepared
  (`amend`) becomes the record on any `sandbox_ready`, as before: a start the guest refused, or a retry with the same
  rule, never changes what the guest holds, but a retry with another rule can (the honest limit of ADR-2194). It
  survives a restart of the daemon;
- the pre-check of `human.question`, `human.approval` and `person.request` (`check`, registered in
  `op_prechecks.py`): a main session whose newest start handed its guest the rule is refused with
  `question_needs_reason` and the guest's sentence (`agent_guest.questions.REFUSED`) unless its `reason` is one of the
  reasons that start carried - registered `rejected` at the hub like every local refusal, so the refusals are counted
  per type, state and error code (`list_workgroup_operations` with `group_by` `type`, the audit `operation.rejected`).

The pre-check and the guest therefore agree about a session whose guest names the accepted rule: the guest passes
`AskUserQuestion` on as a `human.question` without a reason exactly when its start held no rule, and exactly then the
pre-check checks nothing, so a question the guest passed on is never refused (no session believes it asked while
nobody sees the question). For an older guest of `WORK-THROUGH` they agree unless a retried start changed the rule
(above). Such a session is unchecked until its next start - the switch was off or went on later, the hub is older,
the guest lacks the change, the session started on a runner before this record, or the hub's rule was out of form.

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

from collections.abc import Mapping
from typing import Any

from psycopg.types.json import Jsonb

from agent_guest import questions as guest_rule
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import QUESTION_RULE, current_guest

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
_NAMED = (
    "INSERT INTO runner.session_question_rule (session_id, reasons, pending, updated_at)"
    " VALUES (%(session)s, %(reasons)s, NULL, now())"
    " ON CONFLICT (session_id) DO UPDATE SET reasons = EXCLUDED.reasons, updated_at = now(),"
    " pending = CASE WHEN runner.session_question_rule.pending IS NOT DISTINCT FROM"
    " jsonb_build_object('reasons', EXCLUDED.reasons) THEN NULL ELSE runner.session_question_rule.pending END"
)
"""The guest accepted a start and named its rule (`observe`, a guest with `WORK-THROUGH-ACCEPTED`): that rule is what
the guest holds from now on. `pending` is cleared only when it is this very rule; a start prepared later and not yet
accepted keeps its `pending`, which such a guest's records never promote."""
_CARRIED = "SELECT reasons FROM runner.session_question_rule WHERE session_id = %s"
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


async def _prepared(pool: Any, session_id: str, reasons: list[str] | None) -> None:
    """What the start being prepared hands its guest, kept until the guest accepts it (module docstring)."""
    async with pool.connection() as conn:
        await conn.execute(_PENDING, (session_id, Jsonb({"reasons": reasons})))


async def observe(_journal: Any, conn: Any, session: LocalSession, body: Mapping[str, Any]) -> None:
    """The guest's `session.state` of a main session: with `ACCEPTED_STATE` it accepted a start, whose rule is from now
    on what it holds (module docstring), in the transaction of the journal's record. A guest with the change
    `WORK-THROUGH-ACCEPTED` names that start's rule in the record (`question_rule`, null for none): exactly that rule
    becomes the record (`_NAMED`), whichever start the runner prepared last. A record of an older guest names none:
    the prepared start's rule (`pending`) becomes the record, as before (#2310)."""
    if session.depth != 0 or body.get("state") != ACCEPTED_STATE:
        return
    if guest_rule.FIELD not in body:
        await conn.execute(_ACCEPTED, (session.id,))
        return
    named = body[guest_rule.FIELD]
    reasons = guest_rule.reasons_of(named)
    if named is not None and reasons is None:
        return  # out of the contract's form: the guest journaled what its schema refuses; nothing is taken from it
    held = None if named is None else list(named["reasons"])
    await conn.execute(_NAMED, {"session": session.id, "reasons": None if held is None else Jsonb(held)})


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
    if await current_guest(context.pool, session.vm_id, QUESTION_RULE):
        try:
            rule = of(_desired(context))
        except RuleMissing:
            _log(context, f"{UNUSABLE} session={session.id}")
    await _prepared(context.pool, session.id, None if rule is None else rule["reasons"])
    if rule is not None:
        request[guest_rule.FIELD] = rule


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
