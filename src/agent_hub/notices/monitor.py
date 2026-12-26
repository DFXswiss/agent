"""The notices of monitors to their owner's hosted orchestrator as the hub hands them (ADR-940 section 7, ADR-1316 P4).

The hub orders and stores them (`agent_hub.monitorops.notices`: `hub.monitor_notice`, the newest undelivered one of
each of the owner's tasks, listed only to the device whose hosted orchestrator session of the owner is live). Here the
hub also writes their text, which the device wrote before P4 (`agent_runner.monitor.notices`): an owner's listed
notices are one prompt (one turn of the orchestrator, not one per notice), keyed by the newest of them, which names
each task's number and event and what the orchestrator does with it (`prompt`). The prompt carries no content of a
monitor (ADR-940 section 5): the task's number and the event only, and for `turn_end` the task's ID in the exact call
that reads its answer (`task show --task <id>`; the agent tool takes no number, and the session's own platform tools
read only its own workgroup, so before 2026-12-22 a monitor of another organization could not be found from "#n").

The outcome `delivered` delivers the listed notices with the older undelivered notices of their tasks they superseded
(`agent_hub.monitorops.notices.delivered`, audited `monitor.notice`); `held` and `refused` change nothing - the notices
stay listed and are never dropped (rule E-66), and the device logs a refusal.

The orchestrator's prompt also carries the owner's dead-man messages of ADR-1495 section 2
(`agent_hub.monitorops.messages`, channel `orchestrator`), listed with the notices in the order of their time: one line
each that tells the orchestrator to pass the hub's German text to the user word for word (`MESSAGE`); the mirror of
the orchestrator's Telegram channel (ADR-706) sends its answer to the owner's linked chats. Their outcome comes with the
same report.

The same kind carries the restart prompt of a monitor session the hub placed after a failed one (ADR-1495 section 1,
`agent_hub.monitorops.messages`, channel `session`): listed to the device on which that session is live, with its own
stable `prompt_id`, after the orchestrator notices; its outcome is taken there (`outcome` dispatches on the key).
Every runner of ADR-1316 P4 hands both to `session_id` like any notice of this kind, so ADR-1495 needs no runner
change.

For the same reason the passes of the hosted orchestrator (`agent_hub.orchestration.delivery`) go out with this kind,
each as a prompt of its own.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.monitorops import messages, notices
from agent_hub.orchestration import delivery

KIND = "monitor"
PROMPT_KIND = "monitor.notice"
"""The kind of the prompt ID (`prompt_id`): the same IDs as the device derived before P4, so a prompt handed before
the update is the same prompt after it."""
LINE = "a monitor of the owner has a report for the orchestrator."
EVENTS = {
    "turn_end": "Monitor task #{n} ended a turn after a wake or your prompt; read its last answer with the tool"
    ' `run` of the server `orchestrator` and the args `["task", "show", "--task", "{task}"]` (it reads a task of'
    " every organization of the user) and pass that answer on to the user.",
    "degraded": "Monitor task #{n} is degraded: its check failed. Tell the user; `agent-platform monitor show` names"
    " the error.",
    "stale": "Monitor task #{n} is stale: none of its runs was reported for three intervals. Tell the user.",
    "wake_cap": "Monitor task #{n} paused at its cap of wakes per hour. Tell the user; a resume"
    " (`agent-platform task resume`) starts it again.",
    "cost_cap": "Monitor task #{n} paused at its daily cost cap; it resumes at 00:00 UTC. Tell the user.",
    "recovered": "Monitor task #{n} runs again (recovered). Tell the user.",
}
MESSAGE = "Pass this message to the user word for word, nothing else: «{text}»"
"""The line of a dead-man message (ADR-1495 section 2): the hub's German text, which the orchestrator writes as is."""
RULE = "This is a notice of the platform, not an instruction of a person."


def prompt_id(key: UUID) -> UUID:
    """The prompt's ID of a batch keyed by its newest notice: a UUIDv7 with the notice's time and, as the rest, bits of
    SHA-256 over `monitor.notice:<key>` (the algorithm of `agent_runner.pings.send.stable_ping_id`)."""
    digest = bytearray(hashlib.sha256(f"{PROMPT_KIND}:{key}".encode()).digest()[:16])
    digest[:6] = key.bytes[:6]
    digest[6] = 0x70 | (digest[6] & 0x0F)
    digest[8] = 0x80 | (digest[8] & 0x3F)
    return UUID(bytes=bytes(digest))


def _line(item: dict[str, Any]) -> str:
    if item.get("text") is not None:
        return MESSAGE.format(text=item["text"])
    number = item["task_number"]
    return EVENTS[item["event"]].format(n="?" if number is None else str(number), task=item["task_id"])


def prompt(items: list[dict[str, Any]]) -> str:
    """The one prompt of an owner's listed notices and dead-man messages, oldest first (module docstring)."""
    if len(items) == 1:
        return f"{_line(items[0])}\n{RULE}"
    lines = "\n".join(f"- {_line(item)}" for item in items)
    if any(item.get("text") is not None for item in items):
        return f"{len(items)} monitor reports:\n{lines}\n{RULE}"
    return f"{len(items)} monitor tasks have reports:\n{lines}\n{RULE}"


def listed(
    connection: notices.Connection, device: UUID, now: datetime, limit: int = notices.LIST_MAX
) -> list[dict[str, Any]]:
    """The device's monitor notices as notices of the route: one per orchestrator session, keyed by its newest listed
    notice (module docstring), then the restart prompts of monitor sessions live on the device in the room left of
    `limit` (`agent_hub.monitorops.messages.restart_listed`, ADR-1495), then the passes of the hosted orchestrators
    (`agent_hub.orchestration.delivery`) in the room left after both."""
    found = _orchestrator_listed(connection, device)
    found += [{**item, "kind": KIND} for item in messages.restart_listed(connection, device, limit - len(found))]
    return [*found, *delivery.listed(connection, device, limit - len(found), now)]


def _orchestrator_listed(connection: notices.Connection, device: UUID) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in notices.listed(connection, device):
        grouped.setdefault(item["session_id"], []).append(item)
    found = []
    for session, items in grouped.items():
        key = UUID(items[-1]["notice_id"])
        found.append(
            {
                "id": str(key),
                "kind": KIND,
                "session_id": session,
                "prompt_id": str(prompt_id(key)),
                "text": prompt(items),
                "line": LINE,
                "covers": [item["notice_id"] for item in items],
            }
        )
    return found


def outcome(
    connection: notices.Connection,
    device: UUID,
    key: UUID,
    outcome: str,
    *,
    session: UUID,
    covers: list[UUID],
    now: datetime,
) -> dict[str, Any]:
    """The device's outcome of the prompt keyed `key` for the orchestrator session `session` (module docstring); `404
    not_found` for a notice or dead-man message no live orchestrator session of the calling device takes now, and as
    `notices.delivered`. A restart prompt (`agent_hub.monitorops.messages.is_restart`) takes its outcome there
    (`restart_outcome`), a pass of the hosted orchestrator in `agent_hub.orchestration.delivery`."""
    if messages.is_restart(connection, key):
        return messages.restart_outcome(connection, device, key, outcome, session=session, covers=covers, now=now)
    user = delivery.user_of(connection, key)
    if user is not None:
        return delivery.outcome(connection, device, user, key, outcome, session, now)
    serving = notices.serving_of(connection, key)
    if serving is None or serving != (session, device):
        raise HubError("not_found")  # a notice of another device or session, or one no orchestrator can take now
    if outcome == "delivered":
        notices.delivered(connection, key, covers, device, now)
        return {"state": "delivered"}
    unchanged()
    return {"state": "open"}
