"""U-HUB-centralbuilds (timing, ADR-1191 section 6; V18 and V44 of docs/platform/hub-call-inventory/): the reports of
the central image builds and the job's check for kept builds, measured at V18's volume, far above production's.

The volume is the fixture `seeded` of `test_routes_timing.py`: 200 rules of 10 versions with 10,000 builds in 60,000
rows, 1,000,000 audit rows, and 100 builds for each kind of report. The routes take every kind of report the executor
and the device send. Then the job's pass runs with the switch `central_builds` off while no build of a rule runs
(`agent_hub.centralbuilds.jobs.run`): it is the check for kept builds alone (`store.unfinished`), the read of the rules
and the newest row of each rule. With the switch on and no rule in force the pass runs the same two statements.

The test asserts what the calls answer, and no time (ADR-3753): it hands the slowest request (at the hub, `HubTime`) or
pass and the slowest statement of each kind to `measured`, for the row `WORK centralbuilds.at_volume`, and prints the
plans of the check's statements at this volume (`pytest -s`).
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Sequence
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.central import build_rules
from agent_hub.centralbuilds import jobs, store
from agent_hub.features import CENTRAL_BUILDS
from agent_hub.http import timing
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_placed_run_lock_volume import _statements
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measured import measured

from .test_routes_timing import REPORTS, RULES, RUNS, STEPS, HubTime, Seeded, seeded

__all__ = ["seeded"]

WORK = "centralbuilds.at_volume"
Statements = list[tuple[float, str, str]]


def _figures(name: str, seconds: Sequence[float], statements: Statements) -> None:
    """Print the median, and hand the slowest call and the slowest statement of `name` to the list."""
    print(f"{name}: {len(seconds)} calls, median {statistics.median(seconds) * 1000:.2f} ms")
    measured(WORK, max(seconds), name)
    slowest, _owner, text = max(statements)
    measured(WORK, slowest, f"slowest statement of {name}: {text}")


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_reports_and_the_check_for_kept_builds_at_production_volume(
    desk: Desk, seeded: Seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor, device, (judged, built, publishing, refusing) = seeded
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    statements = _statements(monkeypatch)

    def report(name: str, path: str, bodies: list[dict[str, Any]], state: str) -> None:
        client = desk.client(executor if path == STEPS else device)
        hub_time.seconds[path].clear()
        statements.clear()
        for body in bodies:
            answer = client.post(path, json=body)
            assert answer.json() == {"state": state}, answer.text
        assert len(hub_time.seconds[path]) == RUNS
        _figures(f"POST {path} {name}", hub_time.seconds[path], statements)

    judge = [{"build_id": build, "step": "judge", "outcome": "build"} for build in judged]
    report("judge build", STEPS, judge, "fetch")
    images = [{"digest": f"sha256:{number:064x}", "tag": f"0.28.3-a2732768-r{number + 1}"} for number in range(RUNS)]
    published = [
        {"build_id": build, "step": "publish", "outcome": "published", **image}
        for build, image in zip(publishing, images, strict=True)
    ]
    report("publish published", STEPS, published, "published")
    report("started", REPORTS, [{"build_id": build, "outcome": "started"} for build in built], "building")
    archive = {"outcome": "built", "size": 9, "sha256": "c" * 64}
    report("built", REPORTS, [{"build_id": build, **archive} for build in built], "upload")
    refusal = {"outcome": "failed", "reason": "refused", "placement": 1}
    refused = [{"build_id": build, **refusal} for build in refusing]
    report("refused", REPORTS, refused, "placing")
    report("refused again", REPORTS, refused, "placing")

    off = replace(desk.hub.config, features=feature_switches.without(CENTRAL_BUILDS))
    context = SimpleNamespace(pool=desk.hub.pool, config=off, clock=desk.hub.clock)
    passes: list[float] = []
    statements.clear()
    for _ in range(RUNS):
        begun = time.perf_counter()
        assert jobs.run(context) == 0
        passes.append(time.perf_counter() - begun)
    ran = {text for _seconds, _owner, text in statements}
    assert {timing.shape_of(query).text for query in (build_rules.NEWEST, store.NEWEST)} <= ran
    _figures("centralbuilds.loop with nothing running", passes, statements)
    with desk.hub.pool.connection() as connection:
        rules = sorted(store.views(connection))
        assert len(rules) == RULES + RUNS  # the seeded rules and the one of each published build
        for query, params in ((build_rules.NEWEST, None), (store.NEWEST, (rules,))):
            rows = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {query}", params).fetchall()
            print("\n".join(str(row[0]) for row in rows))
