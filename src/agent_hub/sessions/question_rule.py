"""The rule of what a session may record as an open step of a person (ADR-2911, the successor of ADR-2194; the switch
`work_through`).

A session asks no question. When it is unsure which method is right, it evaluates how the existing solutions of the
repository and the platform look, decides by the principle "consistent with what exists, and professional", records the
decision with its reason and goes on. What only a person can do it records as an open step, a `person.request`.

`human.question` and `human.approval` are refused for every session whatever the switch, by the hub
(`agent_hub.operations.register`, check H4a) and by the runner before it (`agent_runner.rules.questions`), and the
guest refuses the tool `AskUserQuestion` (`agent_guest.questions`).

The hub names the rule of the open steps; the device applies it and has none of its own (rule E-76, ADR-538 section 4a
as amended by ADR-820), as for `test_rule` (`agent_hub.sessions.test_rule`). `rule` is the value of `question_rule` in
the device state: null while the switch is off, else

- `reasons`: the closed list of what only a person can do (`REASONS`). A `person.request` of a main session whose
  parameter `reason` is not one of them is refused by the runner with `question_needs_reason`.

A subagent never turns to a person whatever the switch (ADR-076 section 3, HOT-53: the hub's check H4 denies its
`human.question`, `human.approval`, `person.request` and `task.complete` with `rights_denied`), so the rule names
nothing for it.

A constant of the configuration: no statement reads it.
"""

from __future__ import annotations

from typing import Any

from agent_hub.features import WORK_THROUGH, Switches

FIELD = "question_rule"
"""The field of the device state."""
REASONS: tuple[str, ...] = ("sign_in", "missing_access", "reserved_approval", "order_conflict", "security")
"""What only a person can do, in this order:

- `sign_in`: a login, a captcha or a second factor;
- `missing_access`: a missing right, connection or secret;
- `reserved_approval`: an approval the rules reserve for a person, such as a merge into `main`, spending money or an
  irreversible step;
- `order_conflict`: a contradiction to an explicit order of the person, or a change of the core the person decided;
- `security`: a security message the person has to see."""


def rule(switches: Switches | None) -> dict[str, Any] | None:
    """The `question_rule` of the device state: the rule while the switch `work_through` is on, else None (the device
    then does not check the reason of an open step)."""
    if switches is None or not switches.enabled(WORK_THROUGH):
        return None
    return {"reasons": list(REASONS)}
