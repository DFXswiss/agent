"""The hub's question rule on the device (ADR-2194, the switch `work_through`; rule E-76, ADR-820).

The owner's order of 2026-12-23: sessions work their task through to the end and ask a person only for what a person
alone can do. The hub names the closed list of such reasons in the device state (`question_rule`,
`agent_hub.sessions.question_rule`); the runner applies it and has none of its own:

- the rule with the start of every main session whose guest has the change `WORK-THROUGH` (`amend`, also a resumed
  session, whose guest keeps the rule of its newest start): its guest refuses `AskUserQuestion`, which carries no
  reason, instead of passing it on (`agent_guest.questions`); a subagent gets none (it never asks a person), an older
  guest neither (its contract is closed);
- the pre-check of `human.question`, `human.approval` and `person.request` (`check`, registered in
  `op_prechecks.py`): a main session whose guest has the change and whose start carried the rule is refused with
  `question_needs_reason` and the guest's sentence (`agent_guest.questions.REFUSED`) unless its `reason` is one of the
  rule's - registered `rejected` at the hub like every local refusal, so the refusals are counted per type, state and
  error code (`list_workgroup_operations` with `group_by` `type`, the audit `operation.rejected`).

Without the field (an older hub, which has no such decision) or with null (the switch off) nothing is handed and
nothing is checked, and a `reason` a session sends is accepted and ignored. A value in another form is a visible
refusal (`RuleMissing`, `decision_missing question_rule`), never a silent default. A session whose start carried no
rule (it started before the switch went on) is not checked until its next start, so the question its guest passed on
from `AskUserQuestion` reaches the person as that guest told the session; after a restart of the daemon, which forgets
what each start carried (`_STARTED`), the device state decides alone.

A subagent is never checked here: the hub denies its `human.question`, `human.approval` and `person.request` with
`rights_denied` (check H4, ADR-076 section 3, HOT-53), whatever the switch, and that answer stays the one it gets.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_guest import questions as guest_rule
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import QUESTION_RULE, current_guest

FIELD = "question_rule"
"""The field of the device state that names the hub's rule."""
TYPES = ("human.question", "human.approval", "person.request")
"""The operation types the rule gates (ADR-2194 decision 3: `person.request` follows the same list)."""
MISSING = (
    "decision_missing question_rule: the platform's rule of the questions to a person is unreadable on this device,"
    " so the question was not passed on. Try again in a minute."
)
"""The sentence of the refusal for a malformed rule (printable ASCII)."""
_STARTED: dict[str, bool] = {}
"""Whether the newest start of a main session of a guest with `QUESTION_RULE` carried the rule (module docstring),
by session ID; forgotten with the daemon."""


class RuleMissing(Exception):
    """The device state names `question_rule` in a form the runner cannot apply (rule E-76, ADR-820 §4 and §5): the
    question is refused visibly (`decision_missing question_rule`), never passed without the check or with a rule of the
    device's own."""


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


def forget() -> None:
    """Back to no record of the starts (tests, a restart)."""
    _STARTED.clear()


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    """The rule with the start of a main session whose guest applies it (module docstring); a rule out of form is
    handed to no guest, and the start is not recorded as one without a rule: the pre-check then refuses the session's
    questions visibly (`upstream_error`), never passes them unchecked. Only a start for which the hub named no rule
    (null or absent) is recorded as unchecked."""
    if session.depth != 0 or not await current_guest(context.pool, session.vm_id, QUESTION_RULE):
        return
    try:
        rule = of(_desired(context))
    except RuleMissing:
        _STARTED.pop(session.id, None)  # the pre-check reads the device state again and refuses visibly
        return
    _STARTED[session.id] = rule is not None
    if rule is not None:
        request[guest_rule.FIELD] = rule


async def check(request: PrecheckRequest) -> PrecheckResult:
    """The pre-check of `human.question`, `human.approval` and `person.request` (module docstring)."""
    session = request.session
    if session.depth != 0 or _STARTED.get(session.id) is False:
        return PrecheckResult()
    try:
        rule = of(_desired(request.context))
    except RuleMissing:
        raise CheckFailed("upstream_error", message=MISSING) from None
    if rule is None or not await current_guest(request.context.pool, session.vm_id, QUESTION_RULE):
        return PrecheckResult()
    if request.params.get("reason") not in rule["reasons"]:
        raise CheckFailed(guest_rule.CODE, message=guest_rule.REFUSED)
    return PrecheckResult()
