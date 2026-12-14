"""`task create` whose answer is lost and whose repeat the hub refuses for the rate, against the real hub (production
2026-12-07: `task create` answered `429 rate_limited`, yet the task was created and started; the retry created a second
one, and two sessions worked the same order).

The signed client sends a request once more when it failed on a reused connection before its answer began
(`agent_runner.sync.http`): the first send may have reached the hub and created the task. When the key's bucket is
empty by then (other commands of the same agent), the hub refuses the repeat with `429` - which has no effect of its
own (`agent_hub.http.pipeline`) - and the tool reported that refusal as the outcome of the command. The tool now waits
the refusal out and sends the same body again; the hub answers the repeat of an identical body as a repeat
(`agent_hub.tasks.service`, idempotency over `task_id`), so the command answers the one task. `--id` makes a
repetition of the command itself safe the same way."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_hub.http import limits
from agent_platform import hub as hub_client
from agent_platform import relay

from .support import RealHub, pair, person, run_ok


class LostAnswer(httpx.AsyncHTTPTransport):
    """The network of the tool: the first `POST /v1/tasks` reaches the hub on a pooled connection, then the connection
    breaks before the first byte of the answer (as a proxy or a closing connection does); `on_lost` runs then."""

    def __init__(self, on_lost: Any) -> None:
        super().__init__()
        self.on_lost = on_lost
        self.lost = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or request.url.path != "/v1/tasks" or self.lost:
            return await super().handle_async_request(request)
        self.lost += 1
        trace = request.extensions["trace"]

        async def unseen(_name: str, _info: Any) -> None:
            return None

        request.extensions["trace"] = unseen
        response = await super().handle_async_request(request)
        await response.aread()  # the hub processed it
        await response.aclose()
        await trace("http11.send_request_headers.started", {})  # written on a pooled connection, no answer yet
        self.on_lost()
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")


def test_a_create_whose_answer_is_lost_and_whose_repeat_is_refused_creates_one_task(
    real: RealHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    empty = {"agent": 0}
    hit = limits.RateLimiter.hit

    def bucket(self: limits.RateLimiter, kind: str, identity: str) -> int | None:
        if kind == "agent" and empty["agent"]:
            empty["agent"] -= 1
            return 1
        return hit(self, kind, identity)

    def drained() -> None:
        empty["agent"] = 1  # the bucket of the agent's key is empty when the repeat arrives

    monkeypatch.setattr(limits.RateLimiter, "hit", bucket)
    transport = LostAnswer(drained)
    monkeypatch.setattr(relay, "transport", lambda: transport)
    slept: list[float] = []
    monkeypatch.setattr(hub_client, "time", SimpleNamespace(sleep=slept.append))
    created = run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Hosted orchestrator: exactly one per user")
    assert (transport.lost, empty["agent"], slept) == (1, 0, [1.0])
    listed = run_ok(ada.tool, "task", "list", "--wg", wg)["tasks"]
    assert [row["task_id"] for row in listed] == [created["task_id"]]
    # the command again with the task's ID (a caller that never got the answer): the hub refuses the new sealing under
    # the known ID, and the answer is the task that exists - no second one
    text = "Hosted orchestrator: exactly one per user"
    again = run_ok(ada.tool, "task", "create", "--wg", wg, "--text", text, "--id", created["task_id"])
    assert (again["task_id"], again["existing"]) == (created["task_id"], True)
    assert [row["task_id"] for row in run_ok(ada.tool, "task", "list", "--wg", wg)["tasks"]] == [created["task_id"]]
