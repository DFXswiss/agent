"""U-RUN-sync (hub lanes, c92f3ca0): the daemon's report of the hub client's self-healing (`sync.runtime`).

The runtime is built like the daemon builds it, against the fake hub of these suites. A transport in front of the fake
hub plays the exhausted pool of 2026-12-08: while it is stuck, every request of the device fails with `PoolTimeout`
before it leaves; the probe on its own connection reaches the hub. The rebuilt lane is reported as the fact line
`runner.alert hub_client_rebuilt` and as the audit `runner.alert` that the next push brings to the hub; a failed probe
only as `runner.sync hub_probe_failed`; a store that cannot take the audit leaves the line `..._unrecorded`.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from types import SimpleNamespace

import httpx
import pytest

from agent_runner.store.pool import open_pool
from agent_runner.sync import http
from agent_runner.sync.http import CONTROL, HubEvent, HubTransportError
from agent_runner.sync.runtime import REBUILT_ALERT, SyncRuntime, hub_lanes, report_event

from .conftest import Harness, run


@dataclass
class Stuck(httpx.AsyncBaseTransport):
    """The fake hub behind a pool that is full while `stuck`: only the probe gets through, and its answer ends it."""

    inner: httpx.AsyncBaseTransport
    stuck: bool = True

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.stuck and request.url.path != http.PROBE_TARGET:
            raise httpx.PoolTimeout("no connection")
        if request.url.path == http.PROBE_TARGET:
            self.stuck = False
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def test_a_rebuilt_lane_is_logged_and_audited_at_the_hub(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env(options={"client_settings": {"heal_failures": 2, "heal_after_s": 0.0}}) as env:
            transport = env.context.sync_options.transport
            assert transport is not None
            stuck = Stuck(transport)
            env.context.sync_options.transport = stuck
            client = env.sync.client
            for _ in range(2):
                with pytest.raises(HubTransportError):
                    await client.request("GET", "/v1/device/state?wait=0")
            assert not stuck.stuck
            line = f"runner.alert {REBUILT_ALERT} lane=control failures=2 seconds=0 cause=PoolTimeout"
            assert line in env.log()
            (control, bulk) = hub_lanes(env.context)
            assert (control.lane, control.rebuilds, control.pool_timeouts, bulk.rebuilds) == (CONTROL, 1, 2, 0)
            await env.sync.pusher.drain()
            audits = [item["body"] for item in env.hub.items() if item["item_kind"] == "audit"]
            assert [
                (audit["action"], audit["result"], audit["target_kind"], audit["target_id"], audit["detail"])
                for audit in audits
            ] == [("runner.alert", "failed", "hub_client", "control", {"alert": REBUILT_ALERT, "value": 2})]

    run(body)


def test_a_failed_probe_is_a_fact_line_only(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await report_event(
                env.context, env.sync.storage_key, HubEvent("probe_failed", CONTROL, 12, 75.4, "ConnectError")
            )
            assert "runner.sync hub_probe_failed lane=control failures=12 seconds=75 cause=ConnectError" in env.log()
            assert "runner.alert" not in env.log()
            await env.sync.pusher.drain()
            assert [item for item in env.hub.items() if item["item_kind"] == "audit"] == []

    run(body)


def test_a_store_that_cannot_take_the_audit_leaves_the_line(store_dsn: str) -> None:
    async def body() -> None:
        pool = await open_pool(store_dsn, max_size=1)
        await pool.close()
        context = SimpleNamespace(log=io.StringIO(), pool=pool)
        await report_event(context, b"k" * 32, HubEvent("rebuilt", "bulk", 10, 61.0, "DeadlineExceeded"))
        lines = context.log.getvalue().splitlines()
        assert lines[0] == f"runner.alert {REBUILT_ALERT} lane=bulk failures=10 seconds=61 cause=DeadlineExceeded"
        assert lines[1].startswith(f"runner.alert {REBUILT_ALERT}_unrecorded error=")

    run(body)


def test_no_lanes_without_a_hub_client() -> None:
    assert hub_lanes(SimpleNamespace()) == ()
    runtime = SyncRuntime(client=None, pusher=None, ws=None, storage_key=b"", wall=lambda: 0.0)  # type: ignore[arg-type]
    assert hub_lanes(SimpleNamespace(sync_runtime=runtime)) == ()
