"""The sub-tasks that follow a task to another topic, in the agent tool (ADR-906 section 2; inventory V39): `task
subtasks-follow`.

A move of a task to another topic answers once the task is moved; its sub-tasks follow in a job of the hub.
`task subtasks-follow` (`GET /v1/tasks/{task}/follow`) shows that follow: `running`, `done` or `failed` with its
reason, when the task was moved and when the follow ended, how many steps failed in a row, and the sub-tasks of the
task - all of them and those still without its topic; `outcome` says what that means now (`outcome`).
`--wait SECONDS` (0 to `WAIT_MAX`) asks again every `POLL_SECONDS` while the follow runs, until it ended or the
seconds passed (`timed_out`: it still runs then). A task whose sub-tasks never followed it answers `follow` null.

It is a command of work management (`agent_platform.work.command`): a hub that has the feature off ends it with
`work_management_off` before any request to the route. The answer carries the task's link `url`
(`agent_platform.weblinks.of_task`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from agent_platform import weblinks, work
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

COMMAND = "subtasks-follow"
"""The command's name in the group `task` (`task follow` is the chat's live channel, `agent_platform.cli`)."""
STATES = ("running", "done", "failed")
REASONS = (None, "keys_exhausted", "attempts_exhausted")
"""Why a follow ended `failed` (`task-follow.response.json`), None for any other state."""
FIELDS = ("state", "topic_id", "requested_at", "finished_at", "attempts", "reason", "subtasks", "pending")
WAIT_MAX = 600
"""The most seconds `--wait` waits, as the other waits of the tool."""
POLL_SECONDS = 1.0
"""The time between two reads while `--wait` waits: the hub's job takes a follow every second."""


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _checked(found: object) -> dict[str, Any] | None:
    """The hub's follow in its form (`response_invalid` otherwise)."""
    if found is None:
        return None
    if not isinstance(found, dict) or set(found) != set(FIELDS):
        raise unverified("response_invalid")
    if (
        found["state"] not in STATES
        or found["reason"] not in REASONS
        or (found["state"] == "failed") != (found["reason"] is not None)
        or not all(_count(found[name]) for name in ("attempts", "subtasks", "pending"))
        or not isinstance(found["requested_at"], str)
        or not (found["finished_at"] is None or isinstance(found["finished_at"], str))
        or not (found["topic_id"] is None or isinstance(found["topic_id"], str))
    ):
        raise unverified("response_invalid")
    return {name: found[name] for name in FIELDS}


def _read(account: Account, task: str) -> dict[str, Any] | None:
    answer = account.call("GET", f"/v1/tasks/{segment(task)}/follow")
    if answer.get("task_id") != task or "follow" not in answer:
        raise unverified("response_invalid")
    return _checked(answer["follow"])


def state(
    account: Account,
    task: str,
    *,
    wait: int = 0,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """`task subtasks-follow` (module docstring); `clock` and `sleep` are those of the test, else the process's."""
    uuid_argument(task)
    if not 0 <= wait <= WAIT_MAX:
        raise invalid("follow_wait")
    now, pause = clock or time.monotonic, sleep or time.sleep
    link = weblinks.of_task(account, task)
    until = now() + wait
    while True:
        found = _read(account, task)
        running = found is not None and found["state"] == "running"
        if not running or now() >= until:
            return {
                "task_id": task,
                **link,
                "follow": found,
                "outcome": outcome(found),
                "timed_out": wait > 0 and running,
            }
        pause(POLL_SECONDS)


def outcome(found: dict[str, Any] | None) -> str | None:
    """What the follow means for the sub-tasks now, as the task page shows it: None (they never followed a move),
    `running`, `failed` while a failed follow left sub-tasks without the task's topic, `pending` while sub-tasks are
    without it whatever else the state says (a `done` follow with some pending), else `done` - also a failed follow
    whose sub-tasks all have the task's topic by now (each written to it)."""
    if found is None:
        return None
    if found["state"] == "running" or (found["state"] == "failed" and found["pending"]):
        return str(found["state"])
    return "pending" if found["pending"] else "done"


# --- commands ---


def _follow(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return state(account, args.task, wait=args.wait)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        COMMAND,
        work.command(_follow),
        "whether the sub-tasks of a moved task have its topic yet: running, done or failed, with --wait until it ends",
        example=f"agent-platform task {COMMAND} --task <task_id> [--wait 60]",
        words="unteraufgaben folgen verschieben thema status sub-tasks follow move topic progress wait",
        then="agent-platform task show --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--wait", type=int, default=0, help="seconds to wait while the follow runs (0-600)")
