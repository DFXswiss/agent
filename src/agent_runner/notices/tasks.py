"""Daemon task of the hub's notices (ADR-027 section 4 `<area>/tasks.py:TASKS`): `notices` fetches and hands them
(`delivery.run`, ADR-1316 P4)."""

from __future__ import annotations

from agent_runner.notices import delivery
from agent_runner.registry import TaskSpec

TASKS = [TaskSpec("notices", delivery.run)]
