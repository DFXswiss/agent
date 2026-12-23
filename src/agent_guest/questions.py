"""The hub's question rule in the guest (ADR-2194, the switch `work_through`; guest change `WORK-THROUGH`).

The owner's order of 2026-12-23: sessions work their task through to the end and ask a person only for what a person
alone can do. The hub names the closed list of such reasons (`agent_hub.sessions.question_rule`); the runner hands it
with the start of a main session (`sessions-create.request.json#/properties/question_rule`, kept in the session's
meta). While a session holds it:

- `AskUserQuestion` carries no reason, so the control process refuses it with `ASK_REFUSED` (rule 2, `tool_forbidden`
  kind: audited as `hook.denied`) instead of passing it on as the operation `human.question` (rule 1a of
  `agent_guest.policy`), and nobody is asked;
- the runner refuses a `human.question`, `human.approval` or `person.request` of the session whose `reason` is none of
  the rule's with the operation error code `question_needs_reason` and `REFUSED` (`agent_runner.rules.questions`).

A session started without a rule (the switch off, a subagent, an older runner or hub) asks as before. A rule that does
not have the form of the contract counts as none (`reasons_of`): the guest never refuses a question by a rule it cannot
read. Both sentences are printable ASCII and stay within the 1024 characters of an operation error's message.

Standard library only: the runner imports the sentences from here, so both name the same text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

FIELD = "question_rule"
"""The field of the session's start request and meta that holds the hub's rule."""
ATTEMPT = "question_attempt"
"""The field of a main session's start request that names the runner's attempt of this start (guest change
`WORK-THROUGH-HANDOVER`, #2335): the guest only names it again in the `sandbox_ready` of the start it accepted, and the
runner takes the rule it stored with that attempt (`agent_runner.rules.questions`); the guest never names a rule
back that the runner then trusts."""
CODE = "question_needs_reason"
"""The operation error code of a refused question or approval."""
REASON_RE = re.compile(r"^[a-z][a-z_]{0,31}$")
"""`contracts/guest/objects.json#/$defs/question_reason`."""
REASONS_MAX = 16

_ONLY_A_PERSON = (
    "a person is asked only for what a person alone can do, named in reason: sign_in (a login, captcha or second"
    " factor), missing_access (a missing right, connection or secret), reserved_approval (an approval the rules reserve"
    " for a person, such as production) or order_conflict (a contradiction to an explicit order of the person or a"
    " change of the core the person decided). Decide everything else yourself: evaluate how the repository and the"
    " platform already solve the same kind of thing, decide by the principle 'consistent with what exists, and"
    " professional', record the decision with its reason (in the pull request text, or in your answer when there is"
    " no pull request) and go on."
)
REFUSED = "Not passed to a person (question_needs_reason): " + _ONLY_A_PERSON
"""The message of the operation error `question_needs_reason` (`agent_runner.rules.questions`)."""
ASK_REFUSED = (
    "AskUserQuestion was not passed to a person: "
    + _ONLY_A_PERSON
    + " When one of the four applies, ask with request_operation type human.question and its reason, for example"
    " params {question: '...', reason: 'sign_in'}."
)
"""The deny sentence of `AskUserQuestion` of a main session that holds the rule (`contracts/mcp/hook-deny-reasons.json`,
id `question_needs_reason`)."""


def reasons_of(rule: object) -> frozenset[str] | None:
    """The reasons of a rule `{reasons}` of the contract; None for a missing rule or one out of form (module
    docstring)."""
    if not isinstance(rule, Mapping) or set(rule) != {"reasons"}:
        return None
    reasons = rule["reasons"]
    if not isinstance(reasons, list) or not 1 <= len(reasons) <= REASONS_MAX:
        return None
    if not all(isinstance(item, str) and REASON_RE.fullmatch(item) for item in reasons):
        return None
    if len(set(reasons)) != len(reasons):
        return None
    return frozenset(reasons)


def rule_of(meta: Mapping[str, Any]) -> object:
    """The rule kept in a session's meta (None for a session started without one)."""
    return meta.get(FIELD)


def refuses_ask(meta: Mapping[str, Any]) -> bool:
    """Whether `AskUserQuestion` of the session is refused: its start held a rule of the contract."""
    return reasons_of(rule_of(meta)) is not None
