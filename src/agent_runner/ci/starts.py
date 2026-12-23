"""The hub's starts of heavy checks for the CI controller (docs/platform/pull-request-records.md, "The comments end";
the hub's side: `agent_hub.cistart`, switch `ci_start_action`).

A member with write rights asks the hub to start the heavy checks of a pull request head; the hub stores the start and
answers at once. The CI area relays the controller's two calls to the hub over the device's hub client
(`agent_runner.ci.area.Area`, ops `starts` and `start_end`):

- `HubStarts.open`: `GET /v1/device/ci-starts`, the open starts of the device's organizations, oldest first. While the
  hub answers `404 not_found` (the switch is off) the read rests for `OFF_S` and answers none, so a hub without the
  switch is asked once per `OFF_S`, not on every poll.
- `HubStarts.end`: `POST /v1/device/ci-starts/{start}` with `taken` or `refused` and the reason; the hub ends an open
  start once (a conditional update), answers the same end again with the same state, and refuses every other
  (`409 conflict`: `LinkRefused("ended")`; `404`: `LinkRefused("not_found")`).

Any other refusal or a transport failure is `LinkRefused("hub_unavailable")`: the controller asks again on its next
poll. Log lines carry IDs and codes only, never the repository.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent_runner.ci.link import LinkRefused
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/ci-starts"
OFF_S = 300.0
"""How long the read rests after the hub answered that the starts do not exist (the switch is off)."""
START_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
"""A start's ID, a UUIDv7 (the area refuses another one before it asks the hub)."""
OUTCOMES = frozenset({"taken", "refused"})
REASONS = frozenset({"unknown_check", "not_the_head", "not_open"})


class Hub(Protocol):
    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]: ...


def _start(item: object) -> dict[str, Any] | None:
    """One start of the hub's answer as the controller reads it, None when it does not fit."""
    if not isinstance(item, Mapping):
        return None
    ident, repo, number, sha, checks = (item.get(name) for name in ("id", "repo", "number", "head_sha", "checks"))
    if not isinstance(ident, str) or not isinstance(repo, str) or not isinstance(sha, str):
        return None
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        return None
    if not isinstance(checks, list) or not all(isinstance(name, str) for name in checks):
        return None
    return {"id": ident, "repo": repo.lower(), "number": number, "head_sha": sha, "checks": list(checks)}


@dataclass
class HubStarts:
    """The hub's starts of the device's organizations (module docstring)."""

    hub: Hub
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    off_until: float = field(default=0.0)

    async def open(self) -> list[dict[str, Any]]:
        """The open starts (module docstring); none while the hub has the switch off."""
        if self.clock() < self.off_until:
            return []
        try:
            answer = await self.hub.request("GET", TARGET)
        except HubRefusal as refused:
            if refused.code == "not_found":
                self.off_until = self.clock() + OFF_S
                return []
            self.log(f"runner.ci starts_failed code={refused.code}")
            raise LinkRefused("hub_unavailable") from None
        except HubTransportError as failed:
            self.log(f"runner.ci starts_failed {failed.describe()}")
            raise LinkRefused("hub_unavailable") from None
        self.off_until = 0.0
        found = answer.get("starts")
        if not isinstance(found, list):
            return []
        return [start for start in (_start(item) for item in found) if start is not None]

    async def end(self, start_id: str, outcome: str, reason: str | None) -> str:
        """End one start at the hub (module docstring); its state after the end."""
        try:
            body = {"outcome": outcome, "reason": reason}
            answer = await self.hub.request("POST", f"/v1/device/ci-starts/{start_id}", body)
        except HubRefusal as refused:
            if refused.code in ("conflict", "not_found"):
                self.log(f"runner.ci start_end_refused start_id={start_id} code={refused.code}")
                raise LinkRefused("ended" if refused.code == "conflict" else "not_found") from None
            self.log(f"runner.ci start_end_failed start_id={start_id} code={refused.code}")
            raise LinkRefused("hub_unavailable") from None
        except HubTransportError as failed:
            self.log(f"runner.ci start_end_failed start_id={start_id} {failed.describe()}")
            raise LinkRefused("hub_unavailable") from None
        state = answer.get("state")
        return state if isinstance(state, str) else outcome
