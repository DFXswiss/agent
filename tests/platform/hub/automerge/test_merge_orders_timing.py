"""U-HUB-automerge (timing, ADR-1433, ADR-1191): the routes of the merge orders and the pr-watch report and assignment
that read the orders with every candidate link (`orders.COVERING` in `store._LINKS`) answer each call within the maximum
in the hub's process, on a real PostgreSQL, over ADR-1137's real tables at the volume of the core pull requests' own
timing test (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50 repositories with 1,000 pull requests each,
500,000 changes, about 303,000 task links of 2,000 tasks) and 100,000 rows of `hub.auto_merge_order`: 98,000 ended
orders of other workgroups, 1,951 ended ones of the measured workgroup and its 49 open ones (one below
`orders.MAX_OPEN`), one of them covering the measured task's owner in a seeded repository, so the coverage subquery runs
its join for the link.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below the maximum (section 1); the 99th percentile
and the median are printed only as an aid for reports. `POST .../merge-orders` is measured on its two paths - a new
order (the measured repository's open order ended through the owner's connection before each call, outside the timer)
and the same open order again (unchanged), then a new order once more, so the route's newest answer is a new order -,
`POST .../end` on a fresh open order each call (inserted the same way)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, SEEDED_PULLS, Bench, Timer, figures, ok
from tests.platform.hub.automerge.test_decision import company, switch
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_watch import TARGET, item, scene
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, V7
from tests.platform.hub.quiet import quiet

TIMED = "invented-org/timed"
"""The repository of the order `POST .../merge-orders` sets anew on every call."""
VOLUME = f"""
INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at, ended_by, ended_at)
SELECT {V7}, {V7}, {V7}, {V7}, 'other/repo-' || n, 'develop',
  {V7}, %(now)s, {V7}, %(now)s FROM generate_series(1, 98000) n;
INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at, ended_by, ended_at)
SELECT {V7}, %(org)s, %(wg)s, %(person)s, 'dfxswiss/repo-' || (n %% 50 + 1), 'develop', %(admin)s, %(now)s,
  %(admin)s, %(now)s FROM generate_series(1, 1951) n;
INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at)
SELECT {V7}, %(org)s, %(wg)s, {V7}, 'dfxswiss/open-' || n, 'develop', %(admin)s, %(now)s
  FROM generate_series(1, 47) n;
INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at)
VALUES ({V7}, %(org)s, %(wg)s, %(person)s, 'dfxswiss/repo-25', 'develop', %(admin)s, %(now)s);
ANALYZE hub.auto_merge_order
"""
SEEDED = (*SEEDED_PULLS, "hub.auto_merge_order")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume, make the measured link a candidate and put the timer around the app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, wg, now = str(scene_.org), str(scene_.wg), hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": org, "user": scene_.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    task, _session = scene(checkpoints)
    assert switch(checkpoints, identity=company(checkpoints))[0] == 200
    [(person,)] = owner.execute("SELECT owner_id::text FROM hub.task WHERE id = %s", (task,)).fetchall()
    values = {"org": org, "wg": wg, "person": person, "admin": scene_.admin.id, "now": now}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)
    device = checkpoints.client()
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    admin, reader = scene_.admin.browser, scene_.reader.browser
    path = f"/v1/workgroups/{wg}/merge-orders"
    body = {"person_id": person, "repo": TIMED}
    fresh: list[str] = []

    def report() -> Any:
        hub.clock.advance(1)
        found = item("clean", auto_merge={"attempt": None})
        return ok(device.post(TARGET, json={"items": [found]}, extensions=NOT_CONTRACT))

    def end_timed() -> None:
        """The measured repository's open order ended, so the next call sets a new one (outside the timer)."""
        owner.execute(
            "UPDATE hub.auto_merge_order SET ended_by = %s, ended_at = %s WHERE wg_id = %s AND repo = %s"
            " AND ended_at IS NULL",
            (scene_.admin.id, hub.clock(), wg, TIMED),
        )

    def open_one() -> None:
        """A fresh open order whose end the next call measures (outside the timer)."""
        end_timed()
        ident = uuid7()
        owner.execute(
            "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at)"
            " VALUES (%s, %s, %s, %s, %s, 'develop', %s, %s)",
            (ident, org, wg, person, TIMED, scene_.admin.id, hub.clock()),
        )
        fresh.append(ident)

    def set_again() -> Callable[[], Any]:
        def call() -> Any:
            return ok(admin.post(path, json=body))

        return call

    def ticked(call: Callable[[], Any]) -> Callable[[], Any]:
        """The call one second later on the hub's clock, so no two signed requests carry the same time."""

        def run() -> Any:
            hub.clock.advance(1)
            return call()

        return run

    bench = Bench(checkpoints, timer, task=task)
    bench.routes = {
        "GET /v1/workgroups/{wg}/merge-orders": ticked(lambda: ok(reader.get(path))),
        "POST /v1/workgroups/{wg}/merge-orders (new)": ticked(set_again()),
        "POST /v1/workgroups/{wg}/merge-orders (unchanged)": ticked(set_again()),
        # a new order again, measured last of the route: its newest successful answer creates an order, so its row
        # (`scripts/measure_response_time.py`) is never the unchanged path
        "POST /v1/workgroups/{wg}/merge-orders (new, last)": ticked(set_again()),
        "POST /v1/workgroups/{wg}/merge-orders/{order}/end": ticked(
            lambda: ok(admin.post(f"{path}/{fresh[-1]}/end", json={}))
        ),
        "GET /v1/device/pr-watch": ticked(lambda: ok(device.get(TARGET, extensions=NOT_CONTRACT))),
        "POST /v1/device/pr-watch": report,
    }
    bench.resets = {
        "POST /v1/workgroups/{wg}/merge-orders (new)": end_timed,
        "POST /v1/workgroups/{wg}/merge-orders (new, last)": end_timed,
        "POST /v1/workgroups/{wg}/merge-orders/{order}/end": open_one,
    }
    assert "auto_merge" in ok(device.get(TARGET, extensions=NOT_CONTRACT))["items"][0]  # a candidate: the orders read
    return bench


@pytest.mark.timing
def test_every_route_of_the_merge_orders_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
