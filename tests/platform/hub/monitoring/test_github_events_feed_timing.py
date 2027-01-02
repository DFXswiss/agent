"""U-HUB-github-events-feed (rule E-87, ADR-1191 sections 2 and 6): `GET /v1/device/github-events` answers in
one statement of its own.

Production on 2026-12-24 08:52 to 08:58 UTC: 1,874 reads of the feed in six minutes (about five a second, every
platform device after each hint of the relay), about ten statements each, 218 ms at the hub beside 25 ms of statements.
Each read held a thread and a connection of the device lane (`agent_hub.http.timing.TimedExecutor`,
`agent_hub.db.pool.HubPool`) for its route's transaction: develop's five statements - the device's row
(`models.dfx.platform_device`, a kind the key lookup had read already), the end of the feed, the epoch of the platform
key, the page and the hooks - with `BEGIN` and `COMMIT`. Since this change the kind comes from the principal (no
statement, as `GET /v1/device/state` takes it) and the rest is one statement (`store.FEED`).

`test_the_feed_answers_in_one_statement_at_production_volume`: about 975,000 rows of the feed, each sealed as the relay
seals it, over 390 hooks (8 active `owner` hooks), a certified platform key; `CALLS` reads of a platform device through
the hub's whole app (signature, nonce, rights, read log, statement, encoding) at each position a device reads: after its
last `seq` with two new deliveries (`steady`, what nearly every read after a hint is), a full page of `store.FEED_LIMIT`
(`page`), and the first read of a daemon without `after` (`start`). Measured in alternating rounds on the same seed:
develop's five statements (`develop_feed`, their text as on develop at a01838b1) and the one statement; printed per path
the statements per request by shape, the route's statement time per request (the time its transaction holds the device
lane's connection) and max / p99 / median per request. Asserted: the same answers, the route's own statements five
before (four at the start) and one now (`feed_shape`), and the maximum for every request of the one statement
and every statement under the route. It is marked `timing` (ADR-3753).

`test_the_feed_answers_in_one_statement` of `test_github_feed_writer.py` asserts the same answers and the same
statements in every test run, on two pages of the feed and one read per position. It does not stand here, because
`scripts/measure_response_time.py` measures a route by any test of this file that calls it."""

from __future__ import annotations

import gc
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device import row as device_row
from agent_hub.http import timing
from agent_hub.webhooks import store
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import APP_ID, create, create_app
from tests.platform.hub.monitoring.test_github_webhooks_kinds_timing import (
    HOOKS,
    OTHER_ACTIVE,
    measured,
    plan,
    seed,
    shapes,
    within,
)
from tests.platform.hub.quiet import quiet

CALLS = 100
WARM = 10
ROUNDS = 2
ROUTE = "github-events"
FEED_ROWS = 1_000_000
SEALED = "A" * 300
"""A sealed text of about the size the relay writes (`platformkey.seal_github_delivery`)."""
FEED = f"""
INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, action, epoch, sealed, sent_at, received_at)
SELECT i, 'feed-' || i, h.id, CASE WHEN i %% 3 = 0 THEN 'pull_request' ELSE 'check_run' END,
  CASE WHEN i %% 3 = 0 THEN 'synchronize' ELSE 'completed' END, 1, '{SEALED}', %(now)s - interval '1 day',
  %(now)s - interval '1 day' + i * interval '1 ms'
  FROM generate_series(1, %(rows)s) i
  JOIN (SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM hub.github_hook) h ON h.n = i %% 400;
INSERT INTO hub.github_hook_delivered (hook_id, deliveries, last_received_at)
SELECT hook_id, count(*), max(received_at) FROM hub.github_delivery GROUP BY hook_id
  ON CONFLICT (hook_id) DO UPDATE SET deliveries = EXCLUDED.deliveries, last_received_at = EXCLUDED.last_received_at;
ANALYZE hub.github_delivery;
ANALYZE hub.github_hook_delivered
"""


def develop_feed(device: UUID) -> Callable[..., dict[str, Any]]:
    """Develop's read of the feed at a01838b1 (`webhooks.routes.get_events` and `store.feed`), statement for statement:
    the device's row (`models.dfx.platform_device` through `device.row.read`), the end, the epoch, the page and the
    hooks - the "before" of this test."""

    def read(connection: Any, after: int | None, now: datetime, limit: int = store.FEED_LIMIT) -> dict[str, Any]:
        found = device_row.read(connection, device)
        assert found is not None
        assert found.kind == "platform"
        top = connection.execute("SELECT COALESCE(max(seq), 0) FROM hub.github_delivery").fetchone()
        newest = connection.execute("SELECT max(epoch) FROM hub.platform_key").fetchone()
        events: list[dict[str, Any]] = []
        if after is not None:
            rows = connection.execute(
                "SELECT seq, event, action, epoch, sealed, received_at FROM hub.github_delivery"
                " WHERE seq > %s ORDER BY seq LIMIT %s",
                (after, limit),
            ).fetchall()
            events = [store._item(row) for row in rows]
        following = events[-1]["seq"] if events else (int(top[0]) if after is None else max(after, 0))
        where, params = store._active(now)
        hooks = connection.execute(store.FEED_HOOKS.format(where=where), params).fetchall()
        return {
            "events": events,
            "next": following,
            "more": len(events) == limit,
            **({} if newest is None or newest[0] is None else {"epoch": int(newest[0])}),
            "hooks": [
                {"owner": str(owner), **({} if last is None else {"delivered_at": format_time(last)})}
                for owner, last in hooks
            ],
        }

    return read


FEED_MARKS = ("GITHUB_DELIVERY", "GITHUB_HOOK", "PLATFORM_KEY", "RUNNER_VERSION", "RECEIVED_AT")
"""What names a statement of the route's own transaction in its shape's first 70 characters (`shapes`): the feed's
tables, and the columns of the device's row (`device.row.READ`) and of the page."""


def feed_shape(text: str) -> bool:
    """Whether the shape `text` is one of the route's own statements (`FEED_MARKS`)."""
    return any(mark in text.upper() for mark in FEED_MARKS)


def route_seconds(found: timing.Timings) -> float:
    """The seconds of every statement under the feed's route so far."""
    return sum(entry.seconds for entry in found.snapshot().statements if ROUTE in entry.owner)


def feed_scene(watch: Watch, owner: psycopg.Connection[Any], rows: int) -> list[int]:
    """390 hooks, 8 of them active `owner` hooks, and about `rows` rows of the feed: the newest `seq`s, one more than a
    page."""
    operator = admin(watch)
    create(operator, "owner-1", watch)
    create_app(operator)
    values = {"now": watch.hub.clock(), "admin": UUID(operator.id), "app": APP_ID, "rows": rows}
    seed(owner, HOOKS.replace(f"generate_series(1, {OTHER_ACTIVE})", "generate_series(1, 8)"), values)
    seed(owner, FEED, values)
    found = owner.execute("SELECT seq FROM hub.github_delivery ORDER BY seq DESC LIMIT %s", (store.FEED_LIMIT + 1,))
    return [int(row[0]) for row in found]


def reads(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, newest: list[int], *, rounds: int, warm: int, calls: int
) -> tuple[timing.Timings, dict[str, list[float]]]:
    """`calls` reads at each position after `warm` ones, in `rounds` alternating rounds of develop's statements and the
    one statement: the answers and the route's own statements are asserted, the duration of each request is returned
    with the hub's figures."""
    device = watch.world.device("platform")
    platform = watch.fleet.client(device)
    top = newest[0]
    positions: dict[str, dict[str, str]] = {
        "steady": {"after": str(newest[2])},  # the two newest deliveries are new
        "page": {"after": str(newest[store.FEED_LIMIT])},
        "start": {},
    }
    variants: dict[str, Callable[..., dict[str, Any]]] = {"develop": develop_feed(UUID(device.id)), "one": store.feed}
    found, timer = measured(monkeypatch, watch)
    answers: dict[tuple[str, str], Any] = {}
    durations: dict[str, list[float]] = {}
    feed_statements: dict[str, float] = {}
    for round_ in range(rounds):
        for variant, read in variants.items():
            monkeypatch.setattr(store, "feed", read)
            for name, params in positions.items():
                for _ in range(warm):
                    assert platform.get("/v1/device/github-events", params=params).status_code == 200
                gc.collect()
                label = f"{variant} {name}"
                start, seconds = shapes(found, ROUTE), route_seconds(found)
                for _ in range(calls):
                    before = len(timer.seen)
                    answer = platform.get("/v1/device/github-events", params=params)
                    assert answer.status_code == 200, answer.text
                    durations.setdefault(f"{label} round {round_ + 1}", []).append(timer.seen[before])
                answers[(variant, name)] = answer.json()
                made = shapes(found, ROUTE) - start
                feed_statements[label] = sum(n for t, n in made.items() if feed_shape(t)) / calls
                held = (route_seconds(found) - seconds) / calls * 1000
                per_request = {text: n / calls for text, n in made.items()}
                print("statements per request", label, sum(per_request.values()), per_request)
                print("statement ms per request", label, round(held, 2))
    monkeypatch.undo()
    for name in positions:
        assert answers[("one", name)] == answers[("develop", name)], name
    assert len(answers[("one", "page")]["events"]) == store.FEED_LIMIT
    assert [item["seq"] for item in answers[("one", "steady")]["events"]] == [newest[1], top]
    assert answers[("one", "page")]["more"] is True
    assert (answers[("one", "start")]["events"], answers[("one", "start")]["next"]) == ([], top)
    assert answers[("one", "start")]["hooks"]  # the active `owner` hooks, as develop names them (above)
    # the route's own statements: develop's five (the device's row, the end, the epoch, the page, the hooks; four at
    # the start, which reads no page), now one; every other statement of a request (the key, the nonce, `COMMIT`) is
    # the same in both
    expected = {
        "develop steady": 5,
        "develop page": 5,
        "develop start": 4,
        "one steady": 1,
        "one page": 1,
        "one start": 1,
    }
    assert {label: feed_statements[label] for label in sorted(feed_statements)} == expected, feed_statements
    return found, durations


@pytest.mark.timing
def test_the_feed_answers_in_one_statement_at_production_volume(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest = feed_scene(watch, owner, FEED_ROWS)
    quiet(migrated_db, "hub.github_hook", "hub.github_delivery")
    found, durations = reads(watch, monkeypatch, newest, rounds=ROUNDS, warm=WARM, calls=CALLS)
    for label, taken in durations.items():
        print("ms max/p99/median", label, [round(value, 1) for value in figures(taken)])
    where, params = store._active(watch.hub.clock())
    page = {**params, "after": newest[2], "limit": store.FEED_LIMIT}
    print("plan FEED steady", plan(owner, store.FEED.format(where=where), page))
    # the bound for every request of the one statement and for every statement under the route (both variants)
    within(found, ROUTE, {label: values for label, values in durations.items() if label.startswith("one ")})
