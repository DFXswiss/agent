"""Daemon task of the start-guard area: `agent_liveness` (HOT-51) - a session whose agent no longer runs in its VM
ends `failed`/`agent_exited` within about half a minute (`startguard.liveness`)."""

from __future__ import annotations

from agent_runner.registry import TaskSpec
from agent_runner.startguard import liveness

TASKS = [TaskSpec("agent_liveness", liveness.run)]
