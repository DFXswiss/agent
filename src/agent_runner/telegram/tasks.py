"""Daemon task `telegram` (05-runner.md section 1.1): the Telegram bridge of the hosted orchestrator
(`telegram.bridge`) until the daemon stops."""

from __future__ import annotations

from typing import Any

from agent_runner.registry import TaskSpec
from agent_runner.telegram.bridge import bridge_for


async def run_bridge(context: Any) -> None:
    await bridge_for(context).run()


TASKS = [TaskSpec("telegram", run_bridge)]
