"""What a task is doing right now, read from the rows of its sessions and operations."""

from __future__ import annotations

from dataclasses import dataclass, field

FINAL = frozenset({"succeeded", "failed", "rejected", "expired"})
QUIET = frozenset({"browser.close", "workvm.release", "subagent.stop"})


@dataclass(frozen=True)
class Operation:
    kind: str
    state: str
    head: str = ""


@dataclass(frozen=True)
class Task:
    head: str
    turn_running: bool = False
    operations: list[Operation] = field(default_factory=list)
    subagents_working: int = 0


def work_running(task: Task) -> bool:
    """Whether the task still works on its own change: a turn, a subagent or an operation without an end."""
    if task.turn_running or task.subagents_working:
        return True
    return any(op.state not in FINAL and op.kind not in QUIET for op in task.operations)
