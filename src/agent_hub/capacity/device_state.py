"""The sections `capacity_move`, `queue_move` and `ci_retry` of `GET /v1/device/state` (ADR-631, ADR-953,
contracts/changes/ADR-631.md, ADR-953.md and CI-RETRY.md; ADR-027 section 4).

`capacity_move: {api: 1}` while the hub runs with `AGENT_HUB_CAPACITY_MOVE=1` (the gate of ADR-631): a runner then
answers release requests with the outbox item `session_release`. Without the gate the field is left out.

`queue_move: {api: 1}` always (ADR-953): the hub moves a task whose work VM start is stuck on its device (waited 600 s,
before the runner's time-out of 900 s; `agent_hub.capacity.stuck`), also without the gate, and lists the release
request of such a move with the session; a runner answers it as it answers one of ADR-631, and takes nothing else of
ADR-631 from this field. The release request of a session is listed with the session by the sessions area, which owns
`sessions`.

`ci_retry` always: the hub's retry schedule of the CI controller's checks that ended in a fault of the infrastructure
- no CI VM, a lost VM, a failed transfer or start (`agent_hub.capacity.ci_retry`, contracts/changes/CI-RETRY.md); the
device's CI area hands it to the controller, which carries it out and repeats nothing without it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.capacity import ci_retry
from agent_hub.device.state import OMIT, Section, StateRequest

API = 1


def provide(request: StateRequest) -> Mapping[str, Any]:
    """`capacity_move` behind the gate, `queue_move` and `ci_retry` always (module docstring)."""
    return {
        "capacity_move": {"api": API} if request.config.capacity_move else OMIT,
        "queue_move": {"api": API},
        "ci_retry": ci_retry.policy(),
    }


SECTION = Section(fields=("capacity_move", "queue_move", "ci_retry"), provide=provide)
