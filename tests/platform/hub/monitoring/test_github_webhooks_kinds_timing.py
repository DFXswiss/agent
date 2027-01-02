"""U-HUB-webhooks (rule E-87, ADR-1191 sections 2 and 6, ADR-2032 S2): the hook kinds keep the webhook route's
statements and time, and every other statement S2 changed stays within the maximum at production-like rows.

In every test run, on a few deliveries and without a seed, since a count of statements needs none:
`test_the_webhook_route_makes_the_same_statements_for_either_hook_kind` and
`test_the_relay_makes_no_hand_off_statement_for_an_app_hook` assert the statements. The three tests below, marked
`timing`, assert them again at production-like rows and hold the bound there (ADR-3753).

`test_the_webhook_route_keeps_its_statements_and_time_with_the_hook_kinds`: `POST /v1/github/webhooks` at 400 hooks,
20 of them active (`store.MAX_ACTIVE`; 2 `app` hooks), the signing hook the oldest active one, so it is compared last;
5,000 or 50,000 bindings of the hooks' App (`hub.github_app` on company GitHub records of an organization) and 5,000
of another App. The same number of deliveries is sent through an `owner` hook (the path of before) and through an
`app` hook for a bound installation, and `REFUSED` deliveries of an unbound installation through the `app` hook and
forged ones of 1 MiB with a wrong signature. The installation is checked after the signature, one lookup in the store
transaction's first statement with the order's lock (`store.BOUND_LOCK`), so its cost does not grow with the bindings
and a forged delivery is never parsed; printed per path the statements per request by shape and the plan of that
statement. Asserted: 5 statements per stored delivery through either kind, 5 per refusal of an unbound installation, 4
per forged delivery.

`test_the_relay_hands_on_with_the_hook_s_kind_from_its_one_read`: the job `webhooks.relay` over `RELAYED` deliveries
through each kind at 100,000 stored deliveries; the kind comes from the read of the row (`store.NEXT_RAW`), so an
`app` hook's delivery makes the statements of an `owner` hook's whose repository no organization lists without those of
the hand-off (`HANDED_ON`) and one more, the count of the skipped hand-off.

`test_the_other_statements_s2_changed_stay_within_the_bound`: `GET /v1/device/github-events` (`store.FEED_HOOKS`),
`POST /v1/device/github-budgets` and `GET /v1/platform/github-budgets` (`github_budgets.store.ACTIVE_HOOKS` and
`owners`) and `POST /v1/platform/github-hooks` (`store.ROTATES`, the insert) at 400 hooks and `FEED_ROWS` rows of the
feed spread over them, 200 owners' words of 5 devices. `GET /v1/platform/github-hooks` (`store.LISTED_HOOKS`, which
reads the kind and App of each hook's own row besides its kept figures) is measured with the figures it reads by key
in `test_github_hooks_list_timing.py`, whose seed fills them.

Each request is timed as ADR-1191 section 2 says (`Timer` around the app's whole stack), each statement by the hub's
own figures (`agent_hub.http.timing.TIMINGS`); the bound holds for every single request and statement."""

from __future__ import annotations

import gc
from collections import Counter
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.github_budgets import store as budget_store
from agent_hub.http import limits, timing
from agent_hub.webhooks import store
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import item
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
OTHER_BINDINGS = 5_000
RETIRED = 380
OTHER_ACTIVE = 16
RELAYED = 100
STORED = 100_000
FEED_ROWS = 1_000_000
CALLS = 50
ROUTE = "github/webhooks"
FORGED_BYTES = 1024 * 1024
"""A forged delivery of the largest body the route reads (`intake.MAX_BODY`)."""
HANDED_ON = (
    # the signs of the default branch's ancestry, kept also when the hand-off fails (`handoff.signs`, #4526)
    "savepoint of the signs",
    "read of the listed repositories the signs are for",
    # whether the pushed branch is there, kept for every push of a branch (`handoff.PLACE`, #4995)
    "place of the pushed branch",
    # the repositories listed before whose branch moved, counted for every push of a branch (`handoff.UNLISTED`, #4884)
    "read of the repositories listed before",
    "release of the signs",
    # the hand-off to the pull reader, rolled back alone when it fails (`handoff.hand_off_safely`)
    "savepoint of the hand-off",
    # a delivery of another repository of the name writes nothing into the rows of a listed one (`handoff.OTHER`)
    "read of the listed repositories whose GitHub ID is another one",
    "read of the listed repositories the hand-off is for",
    "release of the hand-off",
    # the covered repositories, rolled back alone when they fail; a push writes nothing there (ADR-4518, #4518)
    "savepoint of the covered repositories",
    "release of the covered repositories",
)
"""What the relay makes for a push through an `owner` hook whose repository no organization lists, and not through an
`app` hook: one statement each, in the job `webhooks.relay` and never in a request."""

HOOKS = f"""
INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, retired_at, kind, app_id)
SELECT {V7}, 'seed-' || i, decode(md5(i::text) || md5(i::text || 'x'), 'hex'), %(now)s - interval '30 days',
  %(admin)s, %(now)s - interval '1 day', CASE WHEN i %% 10 = 0 THEN 'app' ELSE 'owner' END,
  CASE WHEN i %% 10 = 0 THEN 900000 + i END
  FROM generate_series(1, {RETIRED}) i;
INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, kind, app_id)
SELECT {V7}, 'active-' || i, decode(md5(i::text || 'a') || md5(i::text || 'b'), 'hex'), %(now)s - interval '1 day',
  %(admin)s, CASE WHEN i = 1 THEN 'app' ELSE 'owner' END, CASE WHEN i = 1 THEN %(app)s + 1 END
  FROM generate_series(1, {OTHER_ACTIVE}) i
"""
BINDINGS = """
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,
  created_at, is_primary)
SELECT {v7}, %(org)s, 'github', 1, 1, '{{}}', decode(repeat('00', 28), 'hex'), decode(repeat('00', 64), 'hex'), %(now)s,
  'org', %(now)s, false
  FROM generate_series(1, {total});
INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at, installation_id, account_id)
SELECT id, CASE WHEN row_number() OVER (ORDER BY id) <= {app} THEN %(app)s ELSE %(app)s + 2 END, 'seed',
  %(admin)s, %(now)s, 100000 + row_number() OVER (ORDER BY id), 200000 + row_number() OVER (ORDER BY id)
  FROM hub.credential WHERE owner_id = %(org)s AND id NOT IN (SELECT identity_id FROM hub.github_app);
ANALYZE hub.github_hook, hub.credential, hub.github_app
"""
STORED_ROWS = f"""
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body, size,
  digest, received_at)
SELECT i, 'seed-' || i, (SELECT id FROM hub.github_hook ORDER BY id LIMIT 1), 'push', NULL, 'seed-org', 'seed-org/r',
  '{{}}', '{{}}', 2, decode(md5(i::text) || md5(i::text), 'hex'), %(now)s - interval '1 day'
  FROM generate_series(1, {STORED}) i;
UPDATE hub.github_delivery_relay SET seq = {STORED} WHERE id = 1;
ANALYZE hub.github_delivery_raw
"""
FEED = f"""
INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, action, sent_at, received_at)
SELECT i, 'feed-' || i, h.id, 'push', NULL, %(now)s - interval '1 day', %(now)s - interval '1 day' + i * interval '1 ms'
  FROM generate_series(1, {FEED_ROWS}) i
  JOIN (SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM hub.github_hook) h ON h.n = i %% 400;
INSERT INTO hub.github_owner_word (device_id, owner, open_changes, received_at)
SELECT d.id, 'owner-' || o, 3, %(now)s FROM generate_series(1, 200) o
  CROSS JOIN (SELECT id FROM hub.device ORDER BY id LIMIT 5) d;
ANALYZE hub.github_delivery, hub.github_owner_word
"""


def seed(owner: psycopg.Connection[Any], text: str, values: dict[str, Any]) -> None:
    """The statements of `text` through the owner's own connection, outside the hub's figures."""
    for statement in text.split(";"):
        if statement.strip():
            owner.execute(statement, values)


def shapes(found: timing.Timings, name: str) -> Counter[str]:
    """How often each statement shape ran under an owner whose name holds `name`, so far."""
    counted: Counter[str] = Counter()
    for entry in found.snapshot().statements:
        if name in entry.owner:
            counted[entry.shape.text[:70]] += entry.count
    return counted


def largest(found: timing.Timings, name: str) -> list[tuple[str, float]]:
    return [
        (entry.shape.text[:80], round(entry.largest * 1000, 1))
        for entry in found.snapshot().statements
        if name in entry.owner
    ]


def plan(owner: psycopg.Connection[Any], statement: str, params: Any) -> list[str]:
    """`EXPLAIN (ANALYZE)` of `statement`, the lines that name a scan or a join and the execution time."""
    rows = owner.execute("EXPLAIN (ANALYZE, COSTS OFF, TIMING ON) " + statement, params).fetchall()
    keep = ("Scan", "Join", "Nested", "Execution", "SubPlan", "Aggregate", "Limit", "Sort")
    return [str(row[0]).strip() for row in rows if any(word in str(row[0]) for word in keep)]


def within(found: timing.Timings, name: str, durations: dict[str, list[float]]) -> None:
    """Print and assert ADR-1191's bound for every measured request and every statement under `name`."""
    for label, values in durations.items():
        print("ms max/p99/median", label, [round(value, 1) for value in figures(values)])
    for text, ms in largest(found, name):
        print("statement ms largest", ms, text)
    over = {
        label: [round(value * 1000, 1) for value in values if value >= BOUND_SECONDS]
        for label, values in durations.items()
    }
    assert not any(over.values()), over
    assert [(text, ms) for text, ms in largest(found, name) if ms >= BOUND_SECONDS * 1000] == []


def measured(monkeypatch: pytest.MonkeyPatch, watch: Watch) -> tuple[timing.Timings, Timer]:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one source
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    timer = Timer(watch.hub.app.middleware_stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", timer)
    return found, timer


def route_requests(
    watch: Watch,
    found: timing.Timings,
    timer: Timer,
    hooks: tuple[dict[str, Any], dict[str, Any]],
    *,
    warm: int,
    deliveries: int,
    refused: int,
) -> dict[str, list[float]]:
    """`deliveries` through each of `hooks` (the `owner` hook, the `app` hook) and `refused` of each refused kind, after
    `warm` of every path: the statements per request are asserted, the duration of each request is returned."""
    owner_hook, app_hook = hooks

    def post(body: bytes, headers: dict[str, str], status: int) -> float:
        before = len(timer.seen)
        answer = watch.hub.anon.post(PATH, content=body, headers=headers, extensions={"contract": False})
        assert answer.status_code == status, answer.text
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    def deliver(payload: dict[str, Any], hook: dict[str, Any], status: int) -> float:
        delivery = gh.deliver("push", payload, secret_of(hook))
        return post(delivery.body, delivery.headers, status)

    def forged(n: int) -> float:
        """A forged delivery of `FORGED_BYTES`: no JSON, no valid signature; refused `401` after its HMACs only."""
        body = b"x" * FORGED_BYTES
        headers = {
            "Content-Type": "application/json",
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": f"forged-{n}",
            "X-Hub-Signature-256": gh.signature(b"0" * 64, body),
        }
        return post(body, headers, 401)

    for n in range(warm):
        deliver(app_push("warm-org", BOUND), app_hook, 200)
        deliver(app_push("dfx-org", None), owner_hook, 200)
        deliver(app_push("warm-org", 1), app_hook, 403)
        forged(n)
    relayed(watch)
    gc.collect()
    paths: dict[str, tuple[Callable[[int], float], int]] = {
        "owner hook, its owner": (lambda n: deliver(app_push("dfx-org", None), owner_hook, 200), deliveries),
        "app hook, a bound installation": (lambda n: deliver(app_push("u-org", BOUND), app_hook, 200), deliveries),
        "app hook, an unbound installation": (lambda n: deliver(app_push("u-org", 1), app_hook, 403), refused),
        "forged, 1 MiB": (lambda n: forged(warm + n), refused),
    }
    durations: dict[str, list[float]] = {}
    per_request: dict[str, float] = {}
    for name, (call, count) in paths.items():
        start = shapes(found, ROUTE)
        durations[name] = [call(n) for n in range(count)]
        made = shapes(found, ROUTE) - start
        per_request[name] = sum(made.values()) / count
        print("statements per request", name, per_request[name], {text: n / count for text, n in made.items()})
    # the hooks are read in autocommit (`routes._verified`): one statement. Then one transaction, its BEGIN and COMMIT
    # counted: the order's lock and the delivery stored with its count (`store.store_received`), the lock and the count
    # of an unbound installation, or a forged delivery's count alone. The two connections a request borrows add none:
    # the pool lends a quiet connection without a round trip (`pool.check`) and owns its return
    assert per_request == {
        "owner hook, its owner": 5,
        "app hook, a bound installation": 5,
        "app hook, an unbound installation": 5,
        "forged, 1 MiB": 4,
    }
    return durations


def test_the_webhook_route_makes_the_same_statements_for_either_hook_kind(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    operator = admin(watch)
    hooks = (create(operator, "dfx-org", watch), create_app(operator))
    bind(watch, BOUND)
    found, timer = measured(monkeypatch, watch)
    route_requests(watch, found, timer, hooks, warm=1, deliveries=2, refused=2)


@pytest.mark.timing
@pytest.mark.parametrize("app_bindings", [5_000, 50_000])
def test_the_webhook_route_keeps_its_statements_and_time_with_the_hook_kinds(
    watch: Watch,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    app_bindings: int,
) -> None:
    operator = admin(watch)
    owner_hook = create(operator, "dfx-org", watch)
    app_hook = create_app(operator)
    org = bind(watch, BOUND)
    now = watch.hub.clock()
    values = {"now": now, "admin": UUID(operator.id), "app": APP_ID, "org": org}
    seed(owner, HOOKS, values)
    seed(owner, BINDINGS.format(v7=V7, total=app_bindings + OTHER_BINDINGS, app=app_bindings), values)
    # the two signing hooks are the oldest active ones: every HMAC runs before theirs matches
    owner.execute(
        "UPDATE hub.github_hook SET created_at = %s WHERE id IN (%s, %s)",
        (now.replace(year=now.year - 1), UUID(owner_hook["id"]), UUID(app_hook["id"])),
    )
    quiet(migrated_db, "hub.github_hook", "hub.credential", "hub.github_app")
    found, timer = measured(monkeypatch, watch)
    durations = route_requests(
        watch, found, timer, (owner_hook, app_hook), warm=WARM, deliveries=DELIVERIES, refused=REFUSED
    )
    print("plan", app_bindings, plan(owner, store.BOUND_LOCK, (APP_ID, BOUND)))
    within(found, ROUTE, durations)


def relay_statements(
    watch: Watch, found: timing.Timings, hooks: tuple[dict[str, Any], dict[str, Any]], count: int
) -> None:
    """`count` deliveries relayed through each of `hooks` (the `owner` hook, the `app` hook): the statements per
    delivery of the one kind are asserted against the other's."""
    per_delivery: dict[str, float] = {}
    kinds: tuple[tuple[str, Callable[[], dict[str, Any]], dict[str, Any]], ...] = (
        ("owner hook", lambda: app_push("dfx-org", None), hooks[0]),
        ("app hook", lambda: app_push("unhooked-org", BOUND), hooks[1]),
    )
    for name, payload, hook in kinds:
        for _ in range(count):
            delivery = gh.deliver("push", payload(), secret_of(hook))
            answer = watch.hub.anon.post(PATH, content=delivery.body, headers=delivery.headers)
            assert answer.status_code == 200, answer.text
        start = shapes(found, "webhooks.relay")
        with timing.attributed("webhooks.relay"):
            assert relayed(watch) == count
        made = shapes(found, "webhooks.relay") - start
        per_delivery[name] = sum(made.values()) / count
        print("relay statements per delivery", name, per_delivery[name], {t: n / count for t, n in made.items()})
    # an `app` hook's delivery makes none of the hand-off's statements, and one more: the count of the skipped hand-off
    assert round(per_delivery["app hook"], 2) == round(per_delivery["owner hook"] - len(HANDED_ON) + 1, 2)


def test_the_relay_makes_no_hand_off_statement_for_an_app_hook(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    operator = admin(watch)
    hooks = (create(operator, "dfx-org", watch), create_app(operator))
    bind(watch, BOUND)
    found, _timer = measured(monkeypatch, watch)
    relay_statements(watch, found, hooks, 2)


@pytest.mark.timing
def test_the_relay_hands_on_with_the_hook_s_kind_from_its_one_read(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    operator = admin(watch)
    hooks = (create(operator, "dfx-org", watch), create_app(operator))
    bind(watch, BOUND)
    seed(owner, STORED_ROWS, {"now": watch.hub.clock()})
    quiet(migrated_db, "hub.github_delivery_raw")
    found, _timer = measured(monkeypatch, watch)
    relay_statements(watch, found, hooks, RELAYED)
    print("plan", plan(owner, store.NEXT_RAW, None))
    within(found, "webhooks.relay", {})


@pytest.mark.timing
def test_the_other_statements_s2_changed_stay_within_the_bound(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    operator = admin(watch)
    create(operator, "owner-1", watch)
    create_app(operator)
    now = watch.hub.clock()
    values = {"now": now, "admin": UUID(operator.id), "app": APP_ID}
    seed(owner, HOOKS.replace(f"generate_series(1, {OTHER_ACTIVE})", "generate_series(1, 8)"), values)
    seed(owner, FEED, values)
    quiet(migrated_db, "hub.github_hook", "hub.github_delivery", "hub.github_owner_word")
    platform = watch.fleet.client(watch.world.device("platform"))
    budgets = watch.fleet.client(watch.shared)
    found, timer = measured(monkeypatch, watch)
    report = {"budgets": [item(watch, 4000)], "owners": [{"owner": f"owner-{n}", "open": 3} for n in range(1, 51)]}
    seeded = {str(row[0]) for row in owner.execute("SELECT id FROM hub.github_hook").fetchall()}

    def made_hook(n: int) -> Any:
        body = {"owner": f"new-{n % 3}"} if n % 2 else {"owner": "app-account", "kind": "app", "app_id": APP_ID}
        answer = operator.browser.post("/v1/platform/github-hooks", json=body)
        assert answer.status_code == 200, answer.text
        # outside the measurement: end the new hook, so the quota of 20 active hooks never refuses the next call
        owner.execute("UPDATE hub.github_hook SET retired_at = %s WHERE NOT (id::text = ANY(%s))", (now, list(seeded)))
        return answer

    calls: dict[str, Callable[[int], Any]] = {
        "GET /v1/device/github-events": lambda n: platform.get("/v1/device/github-events", params={"after": "0"}),
        "POST /v1/device/github-budgets": lambda n: budgets.post("/v1/device/github-budgets", json=report),
        "GET /v1/platform/github-budgets": lambda n: operator.browser.get("/v1/platform/github-budgets"),
        "POST /v1/platform/github-hooks": made_hook,
    }
    durations: dict[str, list[float]] = {}
    for name, call in calls.items():
        for n in range(WARM):
            assert call(n).status_code == 200
        seen = []
        for n in range(CALLS):
            before = len(timer.seen)
            assert call(n).status_code == 200
            seen.append(timer.seen[before])
        durations[name] = seen
    where = "(h.retired_at IS NULL OR h.retired_at > %(now)s)"
    for name, statement, params in (
        ("FEED_HOOKS", store.FEED_HOOKS.format(where=where.replace("h.", "")), {"now": now}),
        (
            "owners",
            "SELECT w.owner, max(w.open_changes), (SELECT max(coalesce(last.received_at, h.created_at))"
            " FROM hub.github_hook h LEFT JOIN LATERAL (SELECT d.received_at FROM hub.github_delivery d"
            " WHERE d.hook_id = h.id ORDER BY d.seq DESC LIMIT 1) last ON true WHERE h.kind = 'owner'"
            " AND h.owner = w.owner AND " + where + ") FROM hub.github_owner_word w GROUP BY w.owner",
            {"now": now},
        ),
        ("ACTIVE_HOOKS", budget_store.ACTIVE_HOOKS, (now,)),
    ):
        print("plan", name, plan(owner, statement, params))
    within(found, "github-", durations)
