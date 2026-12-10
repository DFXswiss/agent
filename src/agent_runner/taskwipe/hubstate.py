"""The state of a task the device still holds rows of, from the hub (ADR-776, the sweep of `taskwipe.wipe`).

`task_state(client, task_id)` reads the existing `GET /v1/device/tasks/{task}` (right `device:wg`, 03-api.md section
6.1; the answer is verified against the pinned hub key by the client) and answers:

- `closed` for a task whose row says `state: "closed"`, `open` for any other state;
- `gone` for `404 not_found`: the hub does not let this device read the task - the device is no longer assigned to its
  workgroup, or the task does not exist;
- None for anything else (another refusal, an unreachable hub, an answer about another task): nothing is decided.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.sync.http import HubRefusal, HubTransportError


async def task_state(client: Any, task_id: str) -> str | None:
    """`closed`, `open`, `gone` or None (module docstring)."""
    try:
        answer = await client.request("GET", f"/v1/device/tasks/{task_id}")
    except HubRefusal as refusal:
        return "gone" if refusal.status == 404 else None
    except HubTransportError:
        return None
    task = answer.get("task") if isinstance(answer, Mapping) else None
    if not isinstance(task, Mapping) or task.get("task_id") != task_id:
        return None
    return "closed" if task.get("state") == "closed" else "open"
