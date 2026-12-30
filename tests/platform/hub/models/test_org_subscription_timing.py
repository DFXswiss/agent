"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 section 6), ADR-1892: the hub's verdict of the subscriptions an
organization owns reads the readers of the organization's own key from its verified log (`agent_hub.subscriptions.
verdict`), once per read. With `COUNT` such subscriptions released for the organization's sessions, "My subscriptions"
of a member (`GET /v1/me/subscriptions/summary`, which judges each of them) and the decision of a session's access
(`agent_hub.models.access.decide`, which ranks them) stay within the maximum for every single call, the first one
included (`_slowest`: the test client's contract checks run after the timer stops), and so does every database statement
of them (`agent_hub.http.timing`, fresh figures for the measured calls). The volume is above the 77 subscriptions DFX's
organization owns since 2026-12-21; no production row was read."""

from __future__ import annotations

from datetime import timedelta
from itertools import count
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.models.access import SHARED
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _decide, _session, _settings, org_further
from tests.platform.hub.models.test_program_limits_timing import BOUND, _slowest

COUNT = 120
"""Subscriptions the organization owns, each released for its sessions with a reading."""
SUMMARY = "/v1/me/subscriptions/summary"


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_summary_and_the_decision_over_an_organizations_subscriptions_answer_within_the_maximum(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = keys.bill.scene
    records = {org_further(keys, scene.admin, 5 + index % 60) for index in range(COUNT)}
    session = _session(keys)
    _settings(keys, "subscription")
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    answers: list[Any] = []
    orders: list[Any] = []
    seconds = count()

    def summary() -> None:
        response = scene.writer.browser.get(SUMMARY)
        assert response.status_code == 200, response.text
        answers.append(response.json())

    calls = {
        f"GET {SUMMARY}": _slowest(summary),
        "access.decide (start)": _slowest(
            lambda: orders.append(_decide(keys, session, T0 + timedelta(seconds=next(seconds))))
        ),
    }
    statements = figures.snapshot().statements
    # every subscription of the organization verifies and is a candidate, in the page and in the decision alike
    listed = {item["key"]: item["verdict"] for item in answers[0]["general"]["subscriptions"]}
    assert {key: listed.get(key) for key in records} == dict.fromkeys(records, "verified")
    assert all(order is not None and (order.source, order.key in records) == (SHARED, True) for order in orders)
    slowest = max(statements, key=lambda kept: kept.largest)
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in calls.items()
        )
        + f"\nE-87 slowest statement of {sum(kept.count for kept in statements)}: {slowest.largest * 1000:.1f} ms"
        f" ({slowest.owner}: {slowest.shape.text!r})"
    )
    assert all(max(found) < BOUND for found in calls.values()), calls
    assert slowest.largest < BOUND, slowest
