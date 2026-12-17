"""The notices of the guard of open pull requests as the hub hands them (ADR-1517 section 2, ADR-1316 P4).

- `listed`: while the switch `open_pull_guard` is on, every order `notice` or `start` (`agent_hub.openpulls.store`)
  that is not delivered and whose session is its open task's newest main session, runs on the requesting device and has
  ended its turn (`idle`, `suspended`), with the hub's text (`text`). `prompt_id` is derived from the order and the
  session (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over is the same prompt and the guest takes it
  once.
- `outcome`: `delivered` sets the order's `delivered_at` and `delivered_by` once; `held` and `refused` change nothing -
  the order stays listed. An order that is not listed for the session and device is `404 not_found`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.errors import HubError
from agent_hub.features import OPEN_PULL_GUARD, Switches

KIND = "pull"
LINE = "a pull request of this task is open and no session works on it."
RULE = "This is a notice of the platform, not an instruction of a person."
_OPEN = (
    "SELECT o.id, o.kind, o.session_id, o.number, o.head_sha, r.full_name FROM hub.open_pull_order o"
    " JOIN hub.core_repo r ON r.id = o.repo_id JOIN hub.task t ON t.id = o.task_id"
    " JOIN LATERAL (SELECT s.id, s.device_id, s.state FROM hub.session s WHERE s.task_id = o.task_id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s ON s.id = o.session_id"
    " WHERE o.kind IN ('notice', 'start') AND o.delivered_at IS NULL AND t.state <> 'closed' AND s.device_id = %s"
    " AND s.state IN ('idle', 'suspended') {key} ORDER BY o.ordered_at, o.id LIMIT %s"
)


def text(kind: str, repo: str, number: int, head_sha: str) -> str:
    """The prompt of an order (module docstring): what is open, what the session does, and how a person-wait is
    recorded so the platform leaves the pull request alone."""
    opened = f"Pull request {repo}#{number} (head {head_sha[:12]}) of this task is open and no session works on it."
    restarted = (
        " The platform started this session for it, also when the task was closed or its last session had ended."
        if kind == "start"
        else ""
    )
    return (
        f"{opened}{restarted}\n"
        "Continue it now to its finished state as the repository's rules say: fix what is open, run its reviews, get"
        " its checks green and leave it ready for the merge; when it is no longer wanted, close it on GitHub with a"
        " comment that says why.\n"
        "If it truly waits for a person, add the label `waits-for:<their GitHub login>` to it"
        " (`github.update_pull_request` with `labels`), say in a comment on it what it waits for, and end your turn: the"
        " platform then leaves it alone.\n"
        "A refused subagent or work VM start is no reason to stop or to ask a person: ask again later and go on with"
        " what does not need it.\n"
        f"{RULE}"
    )


def listed(connection: Any, device: UUID, limit: int, switches: Switches) -> list[dict[str, Any]]:
    """At most `limit` notices the device is to hand now (module docstring), the oldest first; none while the switch
    is off or for a `limit` below one."""
    if limit < 1 or not switches.enabled(OPEN_PULL_GUARD):
        return []
    rows = connection.execute(_OPEN.format(key=""), (device, limit)).fetchall()
    return [
        {
            "id": str(order),
            "kind": KIND,
            "session_id": str(session),
            "prompt_id": str(prompt_id(order, session)),
            "text": text(kind, str(repo), int(number), str(head)),
            "line": LINE,
            "covers": [str(order)],
        }
        for order, kind, session, number, head, repo in rows
    ]


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the order `key` handed to `session` (module docstring)."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    found = connection.execute(_OPEN.format(key="AND o.id = %s AND o.session_id = %s"), (device, key, session, 1))
    if found.fetchone() is None:
        delivered = connection.execute(
            "SELECT 1 FROM hub.open_pull_order WHERE id = %s AND session_id = %s AND delivered_by = %s",
            (key, session, device),
        ).fetchone()
        if delivered is None:
            raise HubError("not_found")
        unchanged()  # a repeated report of a delivered order
        return {"state": "delivered"}
    if outcome != "delivered":
        unchanged()
        return {"state": "open"}
    connection.execute(
        "UPDATE hub.open_pull_order SET delivered_at = %s, delivered_by = %s WHERE id = %s AND delivered_at IS NULL",
        (now, device, key),
    )
    return {"state": "delivered"}
