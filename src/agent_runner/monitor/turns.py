"""The end of the turn a monitor wake or the orchestrator's prompt started (ADR-940 section 7, P3; `turns` of the
section `monitor` of `GET /v1/device/state`).

The hub tells the owner's hosted orchestrator the end of exactly the turn a wake's prompt or the orchestrator's own
prompt started, but it never sees which prompt a turn of the guest started: a prompt can wait behind another one (an
instruction of a person is handed over first, `modes.drivers.deliver`), and the other turn ends first. This device
knows it: the guest's `prompt_accepted` marks a prompt accepted when its turn starts, and the observer
`agent_runner.monitor.session_state` marks every accepted prompt of the main session ended (`ended_at`, runner
migration `20261212065927_monitor_turn_end`) at the `idle` that ends the turn.

The hub lists the watched turns of the tasks whose main session this device serves (`section`: `{task_id, kind, ref}`,
`kind` `wake` with the wake's ID, whose prompt is `stable_ping_id(wakes.KIND, ref)`, or `asked` with the ID of the
orchestrator's prompt). For each one whose prompt's turn ended here, `report` tells the hub
(`PUT /v1/device/tasks/{task}/monitor/turns/{ref}`); one that has not ended, or whose report the hub did not take,
stays listed as long as the hub lists it and is reported at a later pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.monitor import parts, wakes
from agent_runner.orgs.db import session as store_session
from agent_runner.pings.send import stable_ping_id
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

SECTION = "monitor"
KINDS = frozenset({"wake", "asked"})
ENDED = (
    "SELECT EXISTS (SELECT 1 FROM runner.platform_prompt WHERE prompt_id = %s::uuid AND ended_at IS NOT NULL)"
    " OR EXISTS (SELECT 1 FROM runner.prompt_delivery WHERE event_id = %s::uuid AND ended_at IS NOT NULL)"
)
"""Whether the turn the prompt started ended on this device (a prompt of the runner or of a person or agent)."""


@dataclass(frozen=True)
class Turn:
    """One watched turn of the section."""

    task_id: str
    kind: str
    ref: str

    @property
    def prompt_id(self) -> str:
        """The prompt that started the turn: the wake's stable prompt, or the orchestrator's prompt itself."""
        return stable_ping_id(wakes.KIND, self.ref) if self.kind == "wake" else self.ref


def _turn(value: object) -> Turn:
    data = wire.obj(value, SECTION)
    kind = data.get("kind")
    if kind not in KINDS:
        raise wire.ResponseInvalid(SECTION)
    return Turn(
        task_id=wire.uuid_text(data.get("task_id"), SECTION),
        kind=str(kind),
        ref=wire.uuid_text(data.get("ref"), SECTION),
    )


def section(desired: dict[str, Any]) -> list[Turn]:
    """The watched turns of the section (none without it, or from a hub before them)."""
    data = wire.obj(desired.get(SECTION, {}), SECTION)
    return [_turn(item) for item in wire.array(data.get("turns", []), SECTION)]


async def ended(context: Any, turn: Turn) -> bool:
    """Whether the turn the watched prompt started ended on this device."""
    async with store_session(context.pool) as conn:
        cursor = await conn.execute(ENDED, (turn.prompt_id, turn.prompt_id))
        found = await cursor.fetchone()
    return bool(found and found[0])


async def report(context: Any, turn: Turn) -> bool:
    """Report the end of the watched turn once it ended here (module docstring); whether it is done here."""
    sync = runtime(context)
    if sync is None or not await ended(context, turn):
        return False
    try:
        await parts.put(sync, f"/v1/device/tasks/{turn.task_id}/monitor/turns/{turn.ref}", {})
    except (HubRefusal, HubTransportError):
        return False  # reported again while the hub lists the turn
    return True
