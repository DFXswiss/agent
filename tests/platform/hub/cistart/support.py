"""Helpers of the starts of heavy checks: a pull request the hub's reader keeps, linked to a task of the scene's
workgroup, with a defect-free Review 1 of its head; the routes."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, pull, set_pull

REPO = "DFXswiss/agent"
"""The scene's kept repository, in another case: the hub stores it in lower case."""
DEVICE = "/v1/device/ci-starts"


def starts_path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/ci-starts"


def reviewed(checkpoints: Checkpoints, number: int, *, head: str = HEAD) -> str:
    """Pull request `number` open at `head` with a defect-free Review 1 of that head; the linked task."""
    task = pull(checkpoints, number, head=head)
    set_pull(checkpoints, number, review1_result="no_defect", review1_head_sha=head, review1_count=1)
    return task


def ask(checkpoints: Checkpoints, actor: Any, number: int, **extra: Any) -> tuple[int, Any]:
    """`POST .../ci-starts` by `actor` (an actor of the scene or an agent client) for the head `HEAD`."""
    checkpoints.outbox.hub.clock.advance(1)  # no two signed requests carry the same time
    body = {"repo": REPO, "number": number, "head_sha": HEAD, "checks": [], **extra}
    client = getattr(actor, "browser", actor)
    return error(client.post(starts_path(checkpoints), json=body))


def listed(checkpoints: Checkpoints, actor: Any, number: int) -> tuple[int, Any]:
    """`GET .../ci-starts?repo=&number=` by `actor`."""
    checkpoints.outbox.hub.clock.advance(1)
    client = getattr(actor, "browser", actor)
    return error(client.get(starts_path(checkpoints), params={"repo": REPO, "number": str(number)}))


def device_open(checkpoints: Checkpoints) -> tuple[int, Any]:
    """`GET /v1/device/ci-starts` by the scene's device."""
    checkpoints.outbox.hub.clock.advance(1)
    return error(checkpoints.client().get(DEVICE))


def device_end(checkpoints: Checkpoints, start: str, outcome: str, reason: str | None = None) -> tuple[int, Any]:
    """`POST /v1/device/ci-starts/{start}` by the scene's device."""
    checkpoints.outbox.hub.clock.advance(1)
    return error(checkpoints.client().post(f"{DEVICE}/{start}", json={"outcome": outcome, "reason": reason}))
