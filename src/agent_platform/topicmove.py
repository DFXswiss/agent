"""The move of a topic's tasks after a change of its workflow, in the agent tool (ADR-906 section 1; inventory
V-PR2190-b): `topic move` and `topic move-retry`.

A change of a topic's workflow (`topic workflow`) and the archive of a status (`workflow save`) answer once the change
is stored; the hub's job moves the tasks to their new statuses after the request. `topic move` (`GET
/v1/orgs/{org}/topics/{topic}/workflow/move`) shows that move: `running`, `done` or `failed` with its reason, when the
last change or retry was made and when the move ended, how many steps failed in a row, the tasks the job moved and
those still to move (counted up to `PENDING_MAX`, `pending_more` beyond), and whether the job's round over every topic
has looked at the topic since the move's last change (`reconciled`); `outcome` says what that means now.
`--wait SECONDS` (0 to `WAIT_MAX`) asks again every `POLL_SECONDS` while the move runs, until it ended or the seconds
passed (`timed_out`: it still runs then). A topic that never had a move answers `move` null, and so does every topic
for an account that is no admin of the organization (invariant 2 of ADR-906: a move exists only when a change left a
task to move; an admin alone changes a workflow or retries a move, and reads every workgroup).

`topic move-retry` (`POST …/workflow/move/retry`) takes a move that ended `failed` up again for the job, under the
person of the account (an admin of the organization); it answers as `topic move` does, with `retried` true, and takes
`--wait` the same way. A move that is running or done is refused (`move_not_failed`), a topic that never had a move
like an unknown topic. It is a command of its own because it writes, while `topic move` only reads.

Both are commands of work management (`agent_platform.work.command`): a hub that has the feature off ends them with
`work_management_off` before any request to the route.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, cast

from agent_platform import work
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

COMMAND, RETRY_COMMAND = "move", "move-retry"
"""The names of the read and of the retry in the group `topic`."""
NOT_FAILED = "move_not_failed"
"""The reason of the hub's `409 conflict` for a retry of a move that is running or done."""
STATES = ("running", "done", "failed")
REASONS = (None, "attempts_exhausted")
"""Why a move ended `failed` (`org-topic-move.response.json`), None for any other state."""
FIELDS = (
    "state",
    "requested_at",
    "finished_at",
    "attempts",
    "reason",
    "moved",
    "pending",
    "pending_more",
    "reconciled",
)
PENDING_MAX = 100
"""The tasks still to move the hub counts at most; `pending_more` says that more are left."""
ATTEMPTS_MAX = 5
"""The failed steps of a move in a row at which the hub ends it `failed` (`attempts_exhausted`); no answer names
more."""
WAIT_MAX = 600
"""The most seconds `--wait` waits, as the other waits of the tool."""
POLL_SECONDS = 1.0
"""The time between two reads while `--wait` waits: the hub's job takes a move every second."""


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _checked(found: object) -> dict[str, Any] | None:
    """The hub's move in its form (`response_invalid` otherwise)."""
    if found is None:
        return None
    if not isinstance(found, dict) or set(found) != set(FIELDS):
        raise unverified("response_invalid")
    if (
        found["state"] not in STATES
        or found["reason"] not in REASONS
        or (found["state"] == "failed") != (found["reason"] is not None)
        or not _count(found["attempts"])
        or found["attempts"] > ATTEMPTS_MAX
        or not isinstance(found["requested_at"], str)
        or not (found["finished_at"] is None or isinstance(found["finished_at"], str))
        or not _count(found["moved"])
        or not _count(found["pending"])
        or found["pending"] > PENDING_MAX
        or not isinstance(found["pending_more"], bool)
        or not isinstance(found["reconciled"], bool)
    ):
        raise unverified("response_invalid")
    return {name: found[name] for name in FIELDS}


def _path(org: str, topic: str) -> str:
    return f"/v1/orgs/{segment(org)}/topics/{segment(topic)}/workflow/move"


def _read(account: Account, org: str, topic: str) -> dict[str, Any] | None:
    answer = account.call("GET", _path(org, topic))
    if not isinstance(answer, dict) or answer.get("topic_id") != topic or "move" not in answer:
        raise unverified("response_invalid")
    return _checked(answer["move"])


def _retried(account: Account, org: str, topic: str) -> dict[str, Any]:
    """`POST …/workflow/move/retry`: the move as the hub answers it after the retry (`response_invalid` without one);
    its refusal of a move that did not fail as `move_not_failed`."""
    try:
        answer = account.call("POST", f"{_path(org, topic)}/retry", {})
    except PlatformError as error:
        if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == NOT_FAILED:
            raise PlatformError("hub_refused", hub_error="conflict", status=409, reason=NOT_FAILED) from None
        raise
    if not isinstance(answer, dict) or answer.get("topic_id") != topic or answer.get("move") is None:
        raise unverified("response_invalid")
    return cast(dict[str, Any], _checked(answer["move"]))


def outcome(found: dict[str, Any] | None) -> str | None:
    """What the move means for the topic's tasks now: None (the topic never had one), `running`, `failed` while a
    failed move left tasks to move, `pending` while tasks are left whatever else the state says, `reconciling` while no
    task it names is left but the job's round over every topic has not looked at the topic since the move's last change
    (`reconciled` false: a task may still hold a status no move names, a write of the previous hub code), else `done` -
    also a failed move whose tasks were all moved by now (a person moved them, or a later change)."""
    if found is None:
        return None
    if found["state"] == "running" or (found["state"] == "failed" and found["pending"]):
        return str(found["state"])
    if found["pending"]:
        return "pending"
    return "done" if found["reconciled"] else "reconciling"


def state(
    account: Account,
    org: str,
    topic: str,
    *,
    wait: int = 0,
    retry: bool = False,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """`topic move`, and with `retry` `topic move-retry` (module docstring); `clock` and `sleep` are those of the
    test, else the process's. The retry is sent once, before the wait; the wait reads the move."""
    uuid_argument(org)
    uuid_argument(topic)
    if not 0 <= wait <= WAIT_MAX:
        raise invalid("move_wait")
    now, pause = clock or time.monotonic, sleep or time.sleep
    until = now() + wait
    found = _retried(account, org, topic) if retry else _read(account, org, topic)
    while True:
        running = found is not None and found["state"] == "running"
        if not running or now() >= until:
            return {
                "org_id": org,
                "topic_id": topic,
                "move": found,
                "outcome": outcome(found),
                "timed_out": wait > 0 and running,
                **({"retried": True} if retry else {}),
            }
        pause(POLL_SECONDS)
        found = _read(account, org, topic)


# --- commands ---


def _move(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return state(account, args.org, args.topic, wait=args.wait)


def _retry(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return state(account, args.org, args.topic, wait=args.wait, retry=True)


def register(tree: Tree) -> None:
    group = tree.group("topic", "topics of captured tasks")
    sub = tree.command(
        group,
        COMMAND,
        work.command(_move),
        "whether the tasks of a topic have their new statuses yet after a change of its workflow, with --wait",
        example=f"agent-platform topic {COMMAND} --org <org_id> --topic <topic_id> [--wait 60]",
        words="thema workflow status verschieben fortschritt topic move statuses progress archive wait",
        then="agent-platform topic work --org <org_id> --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True)
    sub.add_argument("--wait", type=int, default=0, help="seconds to wait while the move runs (0-600)")
    again = tree.command(
        group,
        RETRY_COMMAND,
        work.command(_retry),
        "take a failed move of a topic's tasks up again, with --wait until it ends (admins)",
        example=f"agent-platform topic {RETRY_COMMAND} --org <org_id> --topic <topic_id> [--wait 60]",
        words="thema verschieben erneut versuchen wiederholen topic move retry again failed statuses",
        then=f"agent-platform topic {COMMAND} --org <org_id> --topic <topic_id>",
        writes=True,
    )
    again.add_argument("--org", required=True)
    again.add_argument("--topic", required=True)
    again.add_argument("--wait", type=int, default=0, help="seconds to wait while the retried move runs (0-600)")
