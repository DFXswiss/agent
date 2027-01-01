"""U-HUB-automerge (timing, ADR-1153, amendment of 2026-12-26; ADR-1191 sections 1 and 2, rule E-87): `GET` and `PUT
/v1/orgs/{org}/merge-rules` answer every single call within the maximum in the hub's process, and every database
statement of them stays within the maximum, for an organization at both bounds - `STORED_MAX` rules and `REPOS_MAX`
listed repositories - beside 50,000 rules of other organizations; the saves also while another transaction holds the
global audit lock again and again.

Each call is measured by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`), each
statement by the hub's own figures (`agent_hub.http.timing.TIMINGS`, a fresh instance for the test): its largest single
duration under its owner. Every figure is printed before it is checked. Synthetic data only."""

from __future__ import annotations

import gc
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import mergerules
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pull_overview_lock_timing import Holder
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS = 100
HELD_CALLS = 20
"""Saves of each kind while the audit lock is held."""
WARM = 10
OTHERS = 50_000
REPOS = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at)
SELECT {V7}, %(org)s, 'example-org/repo-' || i, %(now)s FROM generate_series(1, {mergerules.REPOS_MAX}) i
"""
RULES = f"""
INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)
SELECT %(org)s, 'example-org/repo-' || i, 'develop', 'review1', 'all', %(admin)s, %(now)s
  FROM generate_series(1, {mergerules.STORED_MAX}) i
"""
"""The most rules an organization can hold: `RULES_MAX` an admin saves and `SEEDED_MAX` the migrations seeded."""
OTHER_RULES = f"""
INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)
SELECT gen_random_uuid(), 'example-org/repo-' || i, 'develop', 'review1', 'admins', %(admin)s, %(now)s
  FROM generate_series(1, {OTHERS}) i
"""


@pytest.mark.timing
def test_the_routes_of_the_merge_rules_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    scene, hub = checkpoints.scene, checkpoints.outbox.desk.hub
    values = {"org": scene.org, "admin": scene.admin.id, "now": hub.clock()}
    for statement in (REPOS, RULES, OTHER_RULES, "ANALYZE hub.core_repo, hub.core_merge_rule"):
        owner.execute(statement, values)  # the seed, outside the hub's figures
    quiet(migrated_db, "hub.core_repo", "hub.core_merge_rule")
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    path = f"/v1/orgs/{scene.org}/merge-rules"
    measured: dict[str, list[float]] = {}

    def read(_index: int) -> None:
        response = scene.reader.browser.get(path)
        assert response.status_code == 200, response.text
        assert len(response.json()["rules"]) == mergerules.STORED_MAX  # every stored rule (finding 5 of #3884)

    def save(pulls: str) -> None:
        body = {"repo": "example-org/repo-50", "base": "develop", "merge_after": "review1", "pulls": pulls}
        response = scene.admin.browser.put(path, json=body)
        assert response.status_code == 200, response.text

    def changing(index: int) -> None:
        save("admins" if index % 2 == 0 else "all")

    def unchanged(_index: int) -> None:
        save("all")  # `changing` ends with it: its count is even

    def measure(name: str, call: Callable[[int], None], count: int) -> None:
        durations = []
        for index in range(count):
            before = len(timer.seen)
            call(index)
            assert len(timer.seen) == before + 1
            durations.append(timer.seen[-1])
        measured[name] = durations

    for index in range(WARM):
        read(index)
        changing(index)
    gc.collect()
    measure("read", read, CALLS)
    measure("changing", changing, CALLS)
    measure("unchanged", unchanged, CALLS)
    with Holder(migrated_db, AUDIT_LOCK).holds_running():
        measure("changing, audit lock held", changing, HELD_CALLS)
        measure("unchanged, audit lock held", unchanged, HELD_CALLS)
    # two changing saves last (the rule holds `all`: `admins`, then `all` again; two, as `figures` needs two values):
    # the newest successful answer of the route is a change, so its row (`scripts/measure_response_time.py`) is never
    # the unchanged path
    measure("changing, last", changing, 2)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    statements = [item for item in found.snapshot().statements if "merge-rules" in item.owner]
    assert statements, [item.owner for item in found.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), over
    slow = [
        (item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements if item.largest >= BOUND_SECONDS
    ]
    assert slow == []
