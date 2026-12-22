"""U-HUB-webhooks (timing, rule E-87, ADR-1191 sections 2 and 6, ADR-2032 S2): `POST /v1/github/webhooks` with the
hook kinds keeps its statements and its time.

The kinds add no statement to the route: the installations of an `app` hook are read in the one statement that reads
the active hooks (`agent_hub.webhooks.store.ACTIVE_SECRETS`). Measured here at a volume far above production's: 400
hooks, 20 of them active (`store.MAX_ACTIVE`; 2 `app` hooks), the signing hook the oldest active one, so it is compared
last; `BINDINGS` company GitHub records of an organization with a chosen installation, `APP_BINDINGS` of them of the
hooks' App (so an `app` hook's statement reads that many installations) and the others of other Apps. The same number
of deliveries is sent through an `owner` hook (the path of before) and through an `app` hook, and `REFUSED` deliveries
of an unbound installation through the `app` hook.

Each request is timed as ADR-1191 section 2 says (`Timer` around the app's whole stack); each statement of the route by
the hub's own figures (`agent_hub.http.timing.TIMINGS`). Printed: per path the slowest request, its 99th percentile and
median, and the statements per request; per statement shape its slowest run. The bound holds for every single request
and statement, and both accepted paths make the same number of statements per request."""

from __future__ import annotations

import gc
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import (
    APP_ID,
    BOUND,
    PATH,
    app_push,
    bind,
    create,
    create_app,
    relayed,
    secret_of,
)
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

DELIVERIES = 150
"""Deliveries per accepted path (each its own delivery ID)."""
REFUSED = 50
WARM = 10
BINDINGS = 50_000
APP_BINDINGS = 5_000
RETIRED = 380
OTHER_ACTIVE = 16

SEED = f"""
INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, retired_at, kind, app_id)
SELECT {V7}, 'seed-' || i, decode(md5(i::text) || md5(i::text || 'x'), 'hex'), %(now)s - interval '30 days',
  %(admin)s, %(now)s - interval '1 day', CASE WHEN i %% 10 = 0 THEN 'app' ELSE 'owner' END,
  CASE WHEN i %% 10 = 0 THEN 900000 + i END
  FROM generate_series(1, {RETIRED}) i;
INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, kind, app_id)
SELECT {V7}, 'active-' || i, decode(md5(i::text || 'a') || md5(i::text || 'b'), 'hex'), %(now)s - interval '1 day',
  %(admin)s, CASE WHEN i = 1 THEN 'app' ELSE 'owner' END, CASE WHEN i = 1 THEN %(app)s + 1 END
  FROM generate_series(1, {OTHER_ACTIVE}) i;
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,
  created_at, is_primary)
SELECT {V7}, %(org)s, 'github', 1, 1, '{{}}', decode(repeat('00', 28), 'hex'), decode(repeat('00', 64), 'hex'), %(now)s,
  'org', %(now)s, false
  FROM generate_series(1, {BINDINGS});
INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at, installation_id, account_id)
SELECT id, CASE WHEN row_number() OVER (ORDER BY id) <= {APP_BINDINGS} THEN %(app)s ELSE %(app)s + 2 END, 'seed',
  %(admin)s, %(now)s, 100000 + row_number() OVER (ORDER BY id), 200000 + row_number() OVER (ORDER BY id)
  FROM hub.credential WHERE owner_id = %(org)s AND id NOT IN (SELECT identity_id FROM hub.github_app);
ANALYZE hub.github_hook, hub.credential, hub.github_app
"""


@pytest.mark.timing
def test_the_webhook_route_keeps_its_statements_and_time_with_the_hook_kinds(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one source
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    operator = admin(watch)
    owner_hook = create(operator, "dfx-org", watch)
    app_hook = create_app(operator)
    org = bind(watch, BOUND)
    hub = watch.hub
    now = hub.clock()
    values = {"now": now, "admin": UUID(operator.id), "app": APP_ID, "org": org}
    for statement in SEED.split(";"):  # through the owner's own connection, outside the hub's figures
        if statement.strip():
            owner.execute(statement, values)
    # the two signing hooks are the oldest active ones: every HMAC runs before theirs matches
    owner.execute(
        "UPDATE hub.github_hook SET created_at = %s WHERE id IN (%s, %s)",
        (now.replace(year=now.year - 1), UUID(owner_hook["id"]), UUID(app_hook["id"])),
    )
    quiet(migrated_db, "hub.github_hook", "hub.credential", "hub.github_app")
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)

    def deliver(payload: dict[str, Any], hook: dict[str, Any], status: int) -> float:
        before = len(timer.seen)
        delivery = gh.deliver("push", payload, secret_of(hook))
        answer = hub.anon.post(PATH, content=delivery.body, headers=delivery.headers, extensions={"contract": False})
        assert answer.status_code == status, answer.text
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for _ in range(WARM):
        deliver(app_push("warm-org", BOUND), app_hook, 200)
        deliver(app_push("dfx-org", None), owner_hook, 200)
    relayed(watch)
    gc.collect()
    paths: dict[str, tuple[Callable[[], dict[str, Any]], dict[str, Any], int, int]] = {
        "owner hook, its owner": (lambda: app_push("dfx-org", None), owner_hook, 200, DELIVERIES),
        "app hook, a bound installation": (lambda: app_push("unhooked-org", BOUND), app_hook, 200, DELIVERIES),
        "app hook, an unbound installation": (lambda: app_push("unhooked-org", 1), app_hook, 403, REFUSED),
    }
    measured: dict[str, list[float]] = {}
    per_request: dict[str, float] = {}
    for name, (payload, hook, status, count) in paths.items():
        start = sum(item.count for item in found.snapshot().statements if "github/webhooks" in item.owner)
        measured[name] = [deliver(payload(), hook, status) for _ in range(count)]
        made = sum(item.count for item in found.snapshot().statements if "github/webhooks" in item.owner) - start
        per_request[name] = made / count
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)], per_request[name])
    statements = [item for item in found.snapshot().statements if "github/webhooks" in item.owner]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:100])
    assert per_request["owner hook, its owner"] == per_request["app hook, a bound installation"]
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), over
    slow = [
        (item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements if item.largest >= BOUND_SECONDS
    ]
    assert slow == []
