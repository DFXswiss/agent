"""The notices of monitors to the owner's hosted orchestrator (ADR-940 section 7, P3; `notices` of the section
`monitor` of `GET /v1/device/state`).

The hub ordered each notice and lists it for the device that serves the owner's hosted orchestrator session. This
device hands the session a platform prompt through the wake of working modes (`agent_runner.modes.drivers.deliver`:
an instruction of a person goes first, a paused session is resumed as every wake and the Telegram inbound resume it,
the prompt is stored with the cause `monitor` for nobody - a notice is the platform's, never a person's instruction -
under a stable ID per notice), then reports it delivered (`PUT /v1/device/monitor/notices/{notice}`). A notice that
cannot go out now stays listed and goes out at a later pass.

**The prompt** (`prompt`) carries no content: the task's number and the event, and what the orchestrator does with it
(read the task with its own tool and pass it on to the user, whose Telegram chat its answers reach, ADR-706).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.modes import drivers
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import speaker
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

SECTION = "monitor"
KIND = "monitor.notice"
CAUSE = "monitor"
LINE = speaker.check(speaker.PLATFORM + "a monitor of the owner has a report for the orchestrator.")
EVENTS = {
    "turn_end": "Monitor task #{n} ended a turn after a wake or your prompt; read its last answer"
    " (`agent-platform task show`) and pass it on to the user.",
    "degraded": "Monitor task #{n} is degraded: its check failed. Tell the user; `agent-platform monitor show` names"
    " the error.",
    "stale": "Monitor task #{n} is stale: none of its runs was reported for three intervals. Tell the user.",
    "wake_cap": "Monitor task #{n} paused at its cap of wakes per hour. Tell the user; a resume"
    " (`agent-platform task resume`) starts it again.",
    "cost_cap": "Monitor task #{n} paused at its daily cost cap; it resumes at 00:00 UTC. Tell the user.",
    "recovered": "Monitor task #{n} runs again (recovered). Tell the user.",
}
RULE = "This is a notice of the platform, not an instruction of a person."


@dataclass(frozen=True)
class Notice:
    """One notice of the section."""

    notice_id: str
    task_id: str
    task_number: int | None
    event: str
    session_id: str


def _notice(value: object) -> Notice:
    data = wire.obj(value, SECTION)
    number, event = data.get("task_number"), data.get("event")
    if event not in EVENTS or (number is not None and (isinstance(number, bool) or not isinstance(number, int))):
        raise wire.ResponseInvalid(SECTION)
    return Notice(
        notice_id=wire.uuid_text(data.get("notice_id"), SECTION),
        task_id=wire.uuid_text(data.get("task_id"), SECTION),
        task_number=number,
        event=str(event),
        session_id=wire.uuid_text(data.get("session_id"), SECTION),
    )


def section(desired: dict[str, Any]) -> list[Notice]:
    """The notices of the section (none without it, or from a hub before P3)."""
    data = wire.obj(desired.get(SECTION, {}), SECTION)
    return [_notice(item) for item in wire.array(data.get("notices", []), SECTION)]


def prompt(notice: Notice) -> str:
    """The platform's prompt of the notice (module docstring)."""
    number = "?" if notice.task_number is None else str(notice.task_number)
    return f"{EVENTS[notice.event].format(n=number)}\n{RULE}"


async def deliver(context: Any, notice: Notice) -> bool:
    """Hand the notice to the orchestrator's session and report it delivered (module docstring)."""
    sync = runtime(context)
    if sync is None:
        return False
    prompt_id = stable_ping_id(KIND, notice.notice_id)
    if not await drivers.deliver(context, notice.session_id, prompt_id, prompt(notice), line=LINE, cause=CAUSE):
        return False
    try:
        await sync.client.request("PUT", f"/v1/device/monitor/notices/{notice.notice_id}", {})
    except (HubRefusal, HubTransportError):
        return False  # listed again: the prompt's ID is stable, the guest keeps it once
    return True
