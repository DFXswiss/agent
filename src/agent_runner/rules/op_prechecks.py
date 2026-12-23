"""Pre-checks of the rules area (`<area>/op_prechecks.py:PRECHECKS`, ADR-041): the hub's question rule of
`human.question`, `human.approval` and `person.request` (ADR-2194, `agent_runner.rules.questions.check`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.rules import questions

PRECHECKS: dict[str, Callable[..., Any]] = dict.fromkeys(questions.TYPES, questions.check)
