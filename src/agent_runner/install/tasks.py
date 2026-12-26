"""Daemon task of the runner's own release (ADR-027 section 4 `<area>/tasks.py:TASKS`): `release_update` carries the
approved release and its result between the hub and the update service (`release_order.run`, ADR-1821 section 14)."""

from __future__ import annotations

from agent_runner.install import release_order
from agent_runner.registry import TaskSpec

TASKS = [TaskSpec("release_update", release_order.run)]
