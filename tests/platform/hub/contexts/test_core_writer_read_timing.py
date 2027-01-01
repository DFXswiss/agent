"""ADR-1191: `GET /v1/device/core-writer/{owner}/{name}` answers every single call within the maximum in the hub's
process, and every database statement of it stays within it, on a real PostgreSQL (`agent_hub.pulls.device_writer`).
No volume is seeded (owner's decision of 2026-12-23): every lookup of the statement finds one row.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a
fresh instance for the test): its largest single duration under the route's owner. The 99th percentile and the median
are printed only as an aid for reports (`docs/platform/hub-call-inventory.md`). Marked `timing`: it runs only in a
measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc

import pytest

from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
)
from tests.platform.hub.contexts.test_core_writer_read import LOGIN, core, path, pulled, record, wrote
from tests.platform.hub.operations.support import Ops

CALLS, WARM = 200, 20


@pytest.mark.timing
def test_the_account_that_writes_and_each_statement_stay_below_100_ms(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    repo_id = core(ops, core_org)
    writer = record(ops)
    pulled(ops, repo_id, fork=True, author=LOGIN)
    task, session = ops.session()
    wrote(ops, repo_id, task)
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)
    asked = [path(session, act="pull", branch="feature"), path(session, act="change", number=7)]

    def call(target: str) -> float:
        before = len(timer.seen)
        response = client.get(target)
        assert response.status_code == 200, response.text
        assert response.json()["writer"] == {"identity": writer, "login": LOGIN, "installed": True}
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for index in range(WARM):
        call(asked[index % 2])
    gc.collect()
    durations = [call(asked[index % 2]) for index in range(CALLS)]
    print("ms max/p99/median", [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "core-writer" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS] == []
    slow = [(item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements]
    assert [found for found, item in zip(slow, statements, strict=True) if item.largest >= BOUND_SECONDS] == []
