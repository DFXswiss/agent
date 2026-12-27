"""Shutdown hook of placed runs (PR 3021): the attempts of other devices' runs this device carries are left to the next
daemon, or brought to their results, while the hub client still works (`agent_runner.runplace.target.Target.stop`). The
hooks run in the order of their areas, so before the sync area closes the client. A daemon that never carried one has
no target and nothing to do."""

from __future__ import annotations

from typing import Any

from agent_runner.registry import ShutdownHook
from agent_runner.runplace.target import Target
from agent_runner.runplace.wiring import TARGET_ATTRIBUTE


async def leave(context: Any) -> None:
    target = getattr(context, TARGET_ATTRIBUTE, None)
    if isinstance(target, Target):
        await target.stop()


HOOKS = [ShutdownHook("placed-runs", leave)]
