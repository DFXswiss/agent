"""The sections `capacity_move`, `queue_move` and `ci_retry` of `GET /v1/device/state` (ADR-631, ADR-953,
contracts/changes/ADR-631.md, ADR-953.md and CI-RETRY.md; ADR-027 section 4).

`capacity_move: {api: 1}` always (ADR-631; the former gate `AGENT_HUB_CAPACITY_MOVE` is gone, ADR-1284: a bug fix
never sits behind a switch): a runner answers release requests with the outbox item `session_release` and takes the
children the hub places on it.

`queue_move: {api: 1}` always (ADR-953): the hub moves a task whose work VM start is stuck on its device
(`agent_hub.capacity.stuck`) and lists the release request of such a move with the session; a runner answers it as it
answers one of ADR-631. The release request of a session is listed with the session by the sessions area, which owns
`sessions`.

`ci_retry` always: the hub's retry schedule of the CI controller's checks that ended in a fault of the infrastructure
- no CI VM, a lost VM, a failed transfer or start (`agent_hub.capacity.ci_retry`, contracts/changes/CI-RETRY.md); the
device's CI area hands it to the controller, which carries it out and repeats nothing without it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.capacity import ci_retry
from agent_hub.device.state import Section, StateRequest

API = 1


def provide(request: StateRequest) -> Mapping[str, Any]:
    """`capacity_move`, `queue_move` and `ci_retry`, always (module docstring)."""
    del request
    return {
        "capacity_move": {"api": API},
        "queue_move": {"api": API},
        "ci_retry": ci_retry.policy(),
    }


SECTION = Section(fields=("capacity_move", "queue_move", "ci_retry"), provide=provide)
