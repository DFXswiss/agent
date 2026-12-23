"""The rule of the questions a session may put to a person (ADR-2194, the switch `work_through`).

The owner's order of 2026-12-23: sessions work their task through to the end. When a session is unsure which method is
right, it evaluates how the existing solutions of the repository and the platform look, decides by the principle
"consistent with what exists, and professional", records the decision with its reason and goes on; it asks a person
only for what a person alone can do.

The hub names the rule; the device applies it and has none of its own (rule E-76, ADR-538 section 4a as amended by
ADR-820), as for `test_rule` (`agent_hub.sessions.test_rule`). `rule` is the value of `question_rule` in the device
state: null while the switch is off, else

- `reasons`: the closed list of what only a person can do (`REASONS`, ADR-2194 decision 3). A `human.question`,
  `human.approval` or `person.request` of a main session whose parameter `reason` is not one of them is refused by the
  runner with `question_needs_reason` (`agent_runner.rules.questions`), and the guest refuses the tool
  `AskUserQuestion` of a main session, which carries no reason, with the same text instead of passing it on as a
  `human.question` (`agent_guest.questions`).

A subagent never asks a person whatever the switch (ADR-076 section 3, HOT-53: the hub's check H4 denies its
`human.question`, `human.approval`, `person.request` and `task.complete` with `rights_denied`), so the rule names
nothing for it.

A constant of the configuration: no statement reads it.
"""

from __future__ import annotations

from typing import Any

from agent_hub.features import WORK_THROUGH, Switches

FIELD = "question_rule"
"""The field of the device state."""
REASONS: tuple[str, ...] = ("sign_in", "missing_access", "reserved_approval", "order_conflict")
"""What only a person can do, in this order:

- `sign_in`: a login, a captcha or a second factor;
- `missing_access`: a missing right, connection or secret;
- `reserved_approval`: an approval the rules reserve for a person, such as a release to production;
- `order_conflict`: a contradiction to an explicit order of the person, or a change of the core the person decided."""


def rule(switches: Switches | None) -> dict[str, Any] | None:
    """The `question_rule` of the device state: the rule while the switch `work_through` is on, else None (the device
    then checks nothing and passes every question as before)."""
    if switches is None or not switches.enabled(WORK_THROUGH):
        return None
    return {"reasons": list(REASONS)}
