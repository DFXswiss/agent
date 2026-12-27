"""No session turns to a person (ADR-2911 as amended by #3282, the successor of ADR-2194): the sentences that say so.

A session does the work: it decides itself by the principle "consistent with what exists, and professional", records the
decision and goes on. What is technically impossible for it (a merge into `main`, a passkey) it names in one plain
sentence of its last answer, a report nothing waits for. So

- the control process refuses `AskUserQuestion` of every main session with `ASK_REFUSED` (rule 2 of
  `agent_guest.policy`, audited as `hook.denied`) and requests nothing, whatever its start held;
- the runner refuses every `human.question`, `human.approval` and `person.request` of a main session with the operation
  error code `question_needs_reason` and `REFUSED` (`agent_runner.rules.questions`), and the hub does so for every
  runner (`agent_hub.operations.register`, check H4a).

A session still holds the hub's rule of the reasons (`agent_hub.sessions.question_rule`, the switch `work_through`;
handed with the start of a main session, `sessions-create.request.json#/properties/question_rule`, kept in the session's
meta), which only an older runner checks; one that does not have the form of the contract counts as none (`reasons_of`).
The sentences are printable ASCII and stay within the 1024 characters of an operation error's message.

Standard library only: the runner imports the sentences from here, so both name the same text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

FIELD = "question_rule"
"""The field of the session's start request and meta that holds the hub's rule."""
ATTEMPT = "question_attempt"
"""The field of a main session's start request that names the runner's attempt of this start (guest change
`WORK-THROUGH-HANDOVER`, #2335): the guest only names it again in the `sandbox_ready` of the start it accepted, and the
runner takes the rule it stored with that attempt (`agent_runner.rules.questions`); the guest never names a rule
back that the runner then trusts."""
CODE = "question_needs_reason"
"""The operation error code of a refused request to a person."""
REASON_RE = re.compile(r"^[a-z][a-z_]{0,31}$")
"""`contracts/guest/objects.json#/$defs/question_reason`."""
REASONS_MAX = 16

_DO_THE_WORK = (
    "a session asks no question, hands nothing to a person and waits for none. Do the work: evaluate how the repository"
    " and the platform already solve the same kind of thing, decide by the principle 'consistent with what exists, and"
    " professional' - your recommendation is the decision, so carry it out -, record it with its reason (in the pull"
    " request text, or in your answer when there is no pull request) and go on. What is technically impossible for you"
    " (a merge into main, a passkey, a right you lack) stays undone: finish everything else and say in your last answer"
    " in one plain sentence what you did not do and why. Never look for a way around a protection."
)
REFUSED = "Not passed to a person (question_needs_reason): " + _DO_THE_WORK
"""The message of the operation error `question_needs_reason` (`agent_runner.rules.questions`)."""
ASK_REFUSED = "AskUserQuestion was not passed to a person: " + _DO_THE_WORK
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
