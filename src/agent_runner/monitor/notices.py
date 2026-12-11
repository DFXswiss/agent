"""The notices of monitors to the owner's hosted orchestrator (ADR-940 section 7, P3; `notices` of the section
`monitor` of `GET /v1/device/state`).

The hub ordered each notice and lists, for the device that serves the owner's hosted orchestrator session, the newest
undelivered notice of each of the owner's tasks. This device hands the session all of its listed notices as **one**
platform prompt (`batches`: one per session, so the orchestrator takes one turn, not one per notice) through the wake
of working modes (`agent_runner.modes.drivers.deliver`: an instruction of a person goes first, a paused session is
resumed as every wake and the Telegram inbound resume it, the prompt is stored with the cause `monitor` for nobody - a
notice is the platform's, never a person's instruction - under a stable ID per batch, the ID of its newest notice),
then reports them with one report (`PUT /v1/device/monitor/notices/{newest}` with every listed notice in the body; the
hub delivers each with the older notices of its task it superseded). A batch that cannot go out now stays listed and
goes out at a later pass.

**The prompt** (`prompt`) carries no content: per task its number and the event, and what the orchestrator does with
it (read the task with its own tool and pass it on to the user, whose Telegram chat its answers reach, ADR-706).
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


@dataclass(frozen=True)
class Batch:
    """The listed notices of one orchestrator session, oldest first: one prompt, one report."""

    session_id: str
    notices: tuple[Notice, ...]

    @property
    def key(self) -> str:
        """The newest notice: the path of the report and the stable ID of the prompt."""
        return self.notices[-1].notice_id


def batches(notices: list[Notice]) -> list[Batch]:
    """The section's notices grouped by their session, in the order of each session's first notice."""
    grouped: dict[str, list[Notice]] = {}
    for notice in notices:
        grouped.setdefault(notice.session_id, []).append(notice)
    return [Batch(session, tuple(items)) for session, items in grouped.items()]


def _line(notice: Notice) -> str:
    number = "?" if notice.task_number is None else str(notice.task_number)
    return EVENTS[notice.event].format(n=number)


def prompt(batch: Batch) -> str:
    """The platform's one prompt of the batch (module docstring)."""
    if len(batch.notices) == 1:
        return f"{_line(batch.notices[0])}\n{RULE}"
    lines = "\n".join(f"- {_line(notice)}" for notice in batch.notices)
    return f"{len(batch.notices)} monitor tasks have reports:\n{lines}\n{RULE}"


async def deliver(context: Any, batch: Batch) -> bool:
    """Hand the batch to the orchestrator's session as one prompt and report it with one report (module docstring)."""
    sync = runtime(context)
    if sync is None:
        return False
    prompt_id = stable_ping_id(KIND, batch.key)
    if not await drivers.deliver(context, batch.session_id, prompt_id, prompt(batch), line=LINE, cause=CAUSE):
        return False
    body = {"notices": [notice.notice_id for notice in batch.notices]}
    try:
        await sync.client.request("PUT", f"/v1/device/monitor/notices/{batch.key}", body)
    except (HubRefusal, HubTransportError):
        return False  # listed again: the prompt's ID is stable while the batch is the same, the guest keeps it once
    return True
