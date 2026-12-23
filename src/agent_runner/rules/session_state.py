"""Observer of the guest's `session.state` records of the rules area (`sessions.extensions` `OBSERVERS`, ADR-032;
ADR-2194): the guest accepted a prepared start of a main session (`sandbox_ready`), so the question rule that start
handed is what its guest holds from now on (`agent_runner.rules.questions.observe`)."""

from __future__ import annotations

from agent_runner.rules import questions
from agent_runner.sessions.extensions import StateObserver

OBSERVERS = [StateObserver("rules.questions", questions.observe)]
