"""A runner's client of `POST /v1/device/work-start` on the running hub's own path (the fixture `work_starts_left`): no
request judges its start, the hub's worker does after the answer, and the next poll tells what it decided
(`agent_hub.capacity.later`, V23 of docs/platform/hub-call-inventory/)."""

from __future__ import annotations

from typing import Any

from agent_hub.capacity import later
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

ROUNDS = 3
"""The most polls after the first one: the worker judges at its first try unless a lock is held, so one tells it."""


class Told:
    """`client`, whose polls of a work start are repeated until the hub names no `poll_after_ms`: the answer is the last
    one's, `first` the body of the first. Where `hub_time` measures the hub, the requests of one such call leave one
    figure there, the slowest single request of them - never their sum, and never less than any of them."""

    def __init__(self, client: Any, hub_time: HubTime | None = None) -> None:
        self.client = client
        self.hub_time = hub_time
        self.first: dict[str, Any] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)

    def post(self, path: str, *, json: dict[str, Any]) -> Any:
        before = 0 if self.hub_time is None else len(self.hub_time.seconds)
        response = self.client.post(path, json=json)
        if not path.endswith("/work-start") or response.status_code != 200:
            return response
        self.first = response.json()
        for _ in range(ROUNDS):
            if json.get("action") != "poll" or later.POLL_AFTER not in response.json():
                break
            later.wait()
            response = self.client.post(path, json=json)
        if self.hub_time is not None:
            self.hub_time.seconds[before:] = [max(self.hub_time.seconds[before:])]
        return response
