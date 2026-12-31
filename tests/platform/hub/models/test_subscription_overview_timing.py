"""U-HUB-subscriptions (timing, rule E-87, ADR-1191, ADR-4570): a pass of the job `subscriptions.overview` over `PEOPLE`
people of an organization with `COUNT` subscriptions, each used in every five minutes of the last eight days, and `GET
/v1/me/subscriptions/summary` with the kept row. Every person is an admin with a private organization the subscriptions
serve, and each organization has a kept figure of both programs, that of the first one below the threshold of `low`: so
the job reads who is served, what is released for the private organization itself, and when `low` runs again.

The slowest statement of the job is the row `WORK subscriptions.overview` of the list of the response times, which holds
it to 100 ms as the route's row does the answer; the test judges no time (ADR-3753). The volume is above the 77
subscriptions DFX's organization owns since 2026-12-21; no production row was read."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.subscriptions import overview
from tests.platform.hub import statement_budget
from tests.platform.hub.measured import measured
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _private_org, org_further
from tests.platform.hub.models.test_access_urgency import OPENAI
from tests.platform.hub.models.test_admin_private_access import _admits, _role
from tests.platform.hub.models.test_program_limits_timing import _slowest
from tests.platform.hub.models.test_subscription_overview import _kept
from tests.platform.hub.orgs.support import new_id

COUNT = 120
"""Subscriptions the organization owns, each released for its sessions with a reading."""
SLOTS = 8 * 24 * 12
"""The five minutes of eight days."""
FREE, PRIVATE_FREE = 8.0, 5.0
"""The kept figure of the organization, below the 10 % of `low`, and the lower one of each private organization, which
judges no session: nothing is released for a private organization itself."""
SUMMARY = "/v1/me/subscriptions/summary"
JOB = "subscriptions.overview"
USED = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " SELECT r.id, %(org)s, %(user)s, %(org)s, %(session)s, date_bin('5 minutes', %(now)s, 'epoch')"
    " - i * interval '5 minutes', 1, 10, 10, 10, 10"
    " FROM unnest(%(records)s::uuid[]) r(id), generate_series(1, %(slots)s) i"
)


@pytest.fixture
def volume(keys: Keys) -> list[str]:
    """The subscriptions with their use, summed per hour, and `PEOPLE` further admins, they and the writer each with a
    private organization; the subscriptions."""
    scene, meter = keys.bill.scene, keys.bill.meter
    with statement_budget.fixture_setup("overview_volume"):
        records = [org_further(keys, scene.admin, 5 + index % 60) for index in range(COUNT)]
        values = {
            "org": keys.org,
            "user": scene.writer.id,
            "session": new_id(),
            "now": keys.hub.clock(),
            "records": records,
            "slots": SLOTS,
        }
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(USED, values)
        meter.sum_hours()
        people = [new_id() for _ in range(overview.PEOPLE)]
        keys.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
            " SELECT %s, value::uuid, 'user', 'admin', 0 FROM jsonb_array_elements_text(%s::jsonb)",
            keys.org,
            json.dumps(people),
        )
        _role(keys, keys.org, scene.writer.id, "admin")
        _admits(keys, keys.device)
        private = {person: _private_org(keys, keys.device) for person in (scene.writer.id, *people)}
        for person, org in private.items():
            keys.execute(
                "UPDATE hub.org_member SET principal_id = %s WHERE org_id = %s AND kind = 'user'", person, org
            )
        for variant in ("general", OPENAI):
            for org in private.values():
                _kept(keys, org, PRIVATE_FREE, variant)
            _kept(keys, keys.org, FREE if variant == "general" else 80.0, variant)
        keys.execute(
            "ANALYZE hub.subscription_usage, hub.credential, hub.org, hub.org_member, hub.wg, hub.wg_device,"
            " hub.urgency_figure"
        )
    return records


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_pass_of_the_job_and_the_answer_with_its_row_are_measured_at_volume(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, volume: list[str]
) -> None:
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    people: list[float] = []
    real: Callable[..., overview.Overview] = overview.compute

    def compute(*args: Any) -> overview.Overview:
        begun = time.perf_counter()
        found = real(*args)
        people.append(time.perf_counter() - begun)
        return found

    monkeypatch.setattr(overview, "compute", compute)
    job, passes = overview.Pass(), []
    for _ in range(4):
        with timing.attributed(JOB):
            begun = time.perf_counter()
            assert job(keys.hub, sleep=lambda _seconds: None) > 0
            passes.append(time.perf_counter() - begun)
        keys.hub.clock.advance(timedelta(minutes=1).total_seconds())
    answers: list[Any] = []

    def summary() -> None:
        response = keys.bill.scene.writer.browser.get(SUMMARY)
        assert response.status_code == 200, response.text
        answers.append(response.json())

    calls = _slowest(summary)
    assert all(sum(answer["overview"]["tenths"]) == len(volume) for answer in answers)
    # its private organization was read and left out: its own figure is the lower one
    assert all(answer["overview"]["urgency"]["lowest_free_percent"] == pytest.approx(FREE) for answer in answers)
    [whole, *_] = answers[0]["overview"]["tokens"]["providers"]
    assert whole["average"] == 40 * 24 * 12 * len(volume)
    statements = figures.snapshot().statements
    slowest = max((kept for kept in statements if kept.owner.endswith(JOB)), key=lambda kept: kept.largest)
    print(
        f"\nE-87 {JOB}: {len(people)} people, ms per person {[round(value * 1000, 1) for value in people]};"
        f" passes of up to {overview.PEOPLE} people, ms {[round(value * 1000) for value in passes]}"
        f"\nE-87 GET {SUMMARY}: {max(calls) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in calls]}"
    )
    measured(JOB, slowest.largest, slowest.shape.text[:120])
