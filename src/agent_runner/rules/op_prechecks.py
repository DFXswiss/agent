"""Pre-checks of the rules area (`<area>/op_prechecks.py:PRECHECKS`, ADR-041): the refusal of
`human.question` and `human.approval` and the hub's question rule of `person.request` (ADR-2911,
`agent_runner.rules.questions.check`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.rules import questions

PRECHECKS: dict[str, Callable[..., Any]] = dict.fromkeys(questions.TYPES, questions.check)
