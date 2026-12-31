"""U-HUB-opssources (timing, rule E-87, ADR-1191, ADR-4755): passes of the job `ops.probe` over as many live
environments as the hub takes (`store.MAX_LIVE`) beside the rows of retired ones. The slowest statement of the job is
the row `WORK opssources.probe` of the list of the response times, which holds it to its bound; the test judges no time
(ADR-3753)."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from agent_hub.http import timing
from agent_hub.opssources import jobs, store
from tests.platform.hub.measured import measured
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.opssources.test_ops_sources import PATH, add, healthy

JOB = "opssources.probe"
RETIRED = 60
"""Retired environments, whose rows stay (E-66)."""


@pytest.mark.timing
@pytest.mark.timeout(300)
def test_the_statements_of_a_pass_over_every_environment_are_measured(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, network: Callable[[Callable[[httpx.Request], httpx.Response]], None]
) -> None:
    operator = admin(watch)
    for number in range(RETIRED):
        source = add(operator, f"hub-env-old-{number}")
        assert operator.browser.post(f"{PATH}/{source['id']}/retire", json={}).status_code == 200
    for number in range(store.MAX_LIVE):
        add(operator, f"hub-env-{number}")
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    changed = []
    # every result changes, none does, every result changes again, and every result of the pass before is out of date
    for answer in (healthy, healthy, lambda request: httpx.Response(502), healthy):
        network(answer)
        with timing.attributed(JOB):
            changed.append(jobs.run(watch.hub.app.state.hub))
        watch.hub.clock.advance(60)
    assert changed == [True, False, True, True]
    statements = [kept for kept in figures.snapshot().statements if kept.owner.endswith(JOB)]
    assert any("UPDATE hub.ops_report" in kept.shape.text for kept in statements)
    slowest = max(statements, key=lambda kept: kept.largest)
    measured(JOB, slowest.largest, slowest.shape.text[:120])
