"""The consumption route of the hub fake as the hub runs it (`agent_hub.consumption.routes`, ADR-477):
`GET /v1/tasks/{task}/consumption` (`task:read` on the task's workgroup, unknown or unreadable `404`) answers the
stored answer of the task (`Consumption.answers`), else that of a task without any consumption."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto.log.state import WG

from ..hubfake import HubFake, Json, Request, now_ms_text

AI = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")


@dataclass
class Consumption:
    answers: dict[str, Json] = field(default_factory=dict)


def consumption(hub: HubFake) -> Consumption:
    found = getattr(hub, "adr477_consumption", None)
    if found is None:
        found = Consumption()
        setattr(hub, "adr477_consumption", found)  # noqa: B010
    return cast(Consumption, found)


def empty(task: str) -> Json:
    """The answer for a task without any consumption."""
    return {
        "task_id": task,
        "at": now_ms_text(),
        "measured_at": None,
        "sample_seconds": 15,
        "total": {
            "sessions": 0,
            "workvms": 0,
            **dict.fromkeys(AI, 0),
            "tokens": 0,
            "value_micro_usd": 0,
            "value_bases": [],
            "charged_micro_usd": 0,
            "runtime_ms": 0,
            "workvm_measured_ms": 0,
            "cpu": None,
            "memory": None,
        },
        "models": [],
        "sessions": [],
        "workvms": [],
    }


def install(hub: HubFake) -> None:
    found = consumption(hub)

    def task_consumption(request: Request, body: Any, task: str) -> tuple[int, Any]:
        stored = hub.tasks.get(task)
        wg = None if stored is None else stored["task"]["wg_id"]
        org = None if wg is None else hub.org_of_wg(wg)
        state = None if org is None else hub.orgs[org].log.state
        if state is None or not state.can_read(cast(str, request.user), WG, cast(str, wg)):
            return 404, {"error": "not_found"}
        return 200, found.answers.get(task, empty(task))

    hub.add_route("GET", r"/v1/tasks/(?P<task>[0-9a-f-]+)/consumption", task_consumption)
