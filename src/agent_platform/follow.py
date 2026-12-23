"""The sub-tasks that follow a task to another topic, in the agent tool (ADR-906 section 2; inventory V39): `task
subtasks-follow`.

A move of a task to another topic answers once the task is moved; its sub-tasks follow in a job of the hub.
`task subtasks-follow` (`GET /v1/tasks/{task}/follow`) shows that follow: `running`, `done` or `failed` with its
reason, when the task was moved and when the follow ended, how many steps failed in a row, and the sub-tasks of the
task - all of them and those still without its topic; `outcome` says what that means now (`outcome`).
`--wait SECONDS` (0 to `WAIT_MAX`) asks again every `POLL_SECONDS` while the follow runs, until it ended or the
seconds passed (`timed_out`: it still runs then). A task whose sub-tasks never followed it answers `follow` null.

`task subtasks-follow-retry` (`POST /v1/tasks/{task}/follow/retry`) takes a follow that ended `failed` up again for
the job, under the person of the account (the right of a move of the task); it answers as `task subtasks-follow` does,
with `retried` true, and takes `--wait` the same way. A follow that is running or done is refused
(`follow_not_failed`), a task whose sub-tasks never followed it like an unknown task. It is a command of its own
because it writes (`writes`, `agent_platform.commands`), while `task subtasks-follow` only reads.

It is a command of work management (`agent_platform.work.command`): a hub that has the feature off ends it with
`work_management_off` before any request to the route. The answer carries the task's link `url`
(`agent_platform.weblinks.of_task`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, cast

from agent_platform import weblinks, work
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

COMMAND = "subtasks-follow"
"""The command's name in the group `task` (`task follow` is the chat's live channel, `agent_platform.cli`)."""
RETRY_COMMAND = "subtasks-follow-retry"
"""The name of the retry in the group `task`."""
NOT_FAILED = "follow_not_failed"
"""The reason of the hub's `409 conflict` for a retry of a follow that is running or done."""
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


def _retried(account: Account, task: str) -> dict[str, Any]:
    """`POST /v1/tasks/{task}/follow/retry`: the follow as the hub answers it after the retry (`response_invalid`
    without one); its refusal of a follow that did not fail as `follow_not_failed`."""
    try:
        answer = account.call("POST", f"/v1/tasks/{segment(task)}/follow/retry", {})
    except PlatformError as error:
        if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == NOT_FAILED:
            raise PlatformError("hub_refused", hub_error="conflict", status=409, reason=NOT_FAILED) from None
        raise
    if answer.get("task_id") != task or answer.get("follow") is None:
        raise unverified("response_invalid")
    return cast(dict[str, Any], _checked(answer["follow"]))


def state(
    account: Account,
    task: str,
    *,
    wait: int = 0,
    retry: bool = False,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """`task subtasks-follow`, and with `retry` `task subtasks-follow-retry` (module docstring); `clock` and `sleep`
    are those of the test, else the process's. The retry is sent once, before the wait; the wait reads the follow."""
    uuid_argument(task)
    if not 0 <= wait <= WAIT_MAX:
        raise invalid("follow_wait")
    now, pause = clock or time.monotonic, sleep or time.sleep
    link = weblinks.of_task(account, task)
    until = now() + wait
    found = _retried(account, task) if retry else _read(account, task)
    while True:
        running = found is not None and found["state"] == "running"
        if not running or now() >= until:
            return {
                "task_id": task,
                **link,
                "follow": found,
                "outcome": outcome(found),
                "timed_out": wait > 0 and running,
                **({"retried": True} if retry else {}),
            }
        pause(POLL_SECONDS)
        found = _read(account, task)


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


def _retry(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return state(account, args.task, wait=args.wait, retry=True)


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
    again = tree.command(
        group,
        RETRY_COMMAND,
        work.command(_retry),
        "take a failed follow of a moved task's sub-tasks up again, with --wait until it ends",
        example=f"agent-platform task {RETRY_COMMAND} --task <task_id> [--wait 60]",
        words="unteraufgaben folgen erneut versuchen wiederholen sub-tasks follow retry again failed move topic",
        then=f"agent-platform task {COMMAND} --task <task_id>",
        writes=True,
    )
    again.add_argument("--task", required=True)
    again.add_argument("--wait", type=int, default=0, help="seconds to wait while the retried follow runs (0-600)")
