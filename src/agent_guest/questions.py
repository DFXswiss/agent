"""No session asks a question (ADR-2911, the successor of ADR-2194): the sentences that say so, and the hub's list of
what only a person can do.

A session decides itself by the principle "consistent with what exists, and professional" and records the decision.
What only a person can do is an open step: a `person.request` for that person, the task owner included. So

- the control process refuses `AskUserQuestion` of every main session with `ASK_REFUSED` (rule 2 of
  `agent_guest.policy`, audited as `hook.denied`) and requests nothing, whatever its start held;
- the runner refuses every `human.question` and `human.approval` of a main session with the operation error code
  `question_needs_reason` and `REFUSED` (`agent_runner.rules.questions`), and the hub does so for every runner
  (`agent_hub.operations.register`, check H4a);
- while a session holds the hub's rule (`agent_hub.sessions.question_rule`, the switch `work_through`; handed with the
  start of a main session, `sessions-create.request.json#/properties/question_rule`, kept in the session's meta) the
  runner also refuses a `person.request` whose `reason` is none of the rule's, with the same code and `NEEDS_REASON`.

A rule that does not have the form of the contract counts as none (`reasons_of`). The sentences are printable ASCII and
stay within the 1024 characters of an operation error's message.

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
"""The operation error code of a refused question, and of an open step without a reason of the hub's list."""
REASON_RE = re.compile(r"^[a-z][a-z_]{0,31}$")
"""`contracts/guest/objects.json#/$defs/question_reason`."""
REASONS_MAX = 16

_DECIDE = (
    "Decide it yourself: evaluate how the repository and the platform already solve the same kind of thing, decide by"
    " the principle 'consistent with what exists, and professional' - your recommendation is the decision -, record it"
    " with its reason (in the pull request text, or in your answer when there is no pull request) and go on."
)
_NO_QUESTION = (
    "a session asks no question. "
    + _DECIDE
    + " What only a person can do (a login, a missing right or secret, a reserved approval, spending money, an"
    " irreversible step, a contradiction to an explicit order, a security message) is an open step: do everything"
    " else first, then record it with request_operation type person.request for that person (the task owner is"
    " task.owner.id of get_context), naming what to do, why only a person can do it and the link or command."
)
REFUSED = "Not passed to a person (question_needs_reason): " + _NO_QUESTION
"""The message of the operation error `question_needs_reason` of a question (`agent_runner.rules.questions`)."""
NEEDS_REASON = (
    "Not passed to a person (question_needs_reason): person.request names in reason what only a person can do: sign_in"
    " (a login, captcha or second factor), missing_access (a missing right, connection or secret), reserved_approval"
    " (an approval the rules reserve for a person, spending money or an irreversible step), order_conflict (a"
    " contradiction to an explicit order of the person or a change of the core the person decided) or security (a"
    " security message). Everything else is no step of a person. " + _DECIDE
)
"""The message of the same code for a `person.request` without a reason of the hub's list."""
ASK_REFUSED = "AskUserQuestion was not passed to a person: " + _NO_QUESTION
"""The deny sentence of `AskUserQuestion` of a main session (`contracts/mcp/hook-deny-reasons.json`, id
`question_needs_reason`)."""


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
