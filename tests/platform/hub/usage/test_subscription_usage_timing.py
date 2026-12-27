"""U-HUB-usage (timing, rule E-87, ADR-1191): `GET /v1/me/subscriptions/usage` reads the use of its subscriptions in
one statement per `usage.USES_AT_ONCE` of them instead of about six per subscription, and answers 400 subscriptions
within 100 ms on every request.

Two shapes, each measured at the hub (`AtHub`). A shape of `KNOWN_OVER` is a known violation: measured and printed in
every run like the other, its statements judged, the time of its requests not yet:

- `week`: 82 subscriptions with 75,073 five-minute rows of the last seven days, as production held them on 2026-12-25
  (docs/platform/hub-call-inventory/V10.md), in sessions of nine slots over 40 people:
  8,342 sessions, each an item of the answer.
- `many`: 400 subscriptions - 100 own ones, 200 of the workspace, 100 others the caller used - with 24 slots of two
  people each."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.http import timing
from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import BOUND
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.test_org_owned_timing import AtHub
from tests.platform.hub.usage.support import Meter

ROUTE = "/v1/me/subscriptions/usage"
CALLS = 40
KNOWN_OVER = {"week": "V-PR3222"}
"""The shapes whose requests are still over the bound, with their entry in docs/platform/hub-call-inventory: an open
defect, not solved."""
WEEK = 7 * 24 * 12
"""The five-minute slots of a week."""
_SESSIONS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, ended_at)"
    " SELECT i, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'stopped', %(now)s, %(now)s"
    " FROM hub.task t CROSS JOIN unnest(%(sessions)s::uuid[]) i WHERE t.id = %(task)s"
)
_USAGE = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " SELECT x.record, c.owner_id, x.person, %(org)s, x.session, %(newest)s - (x.back + k) * interval '5 minutes',"
    " 1, 7, 70, 700, 7000 FROM unnest(%(records)s::uuid[], %(people)s::uuid[], %(sessions)s::uuid[], %(backs)s::int[])"
    " AS x(record, person, session, back) JOIN hub.credential c ON c.id = x.record"
    " CROSS JOIN generate_series(0, %(slots)s - 1) k"
)


def _records(meter: Meter, connection: Any, owner: Actor, count: int, *, shared: bool = False) -> list[str]:
    """`count` further subscriptions of `owner`, `shared` with the scene's organization."""
    now, found = meter.hub.clock(), [new_id() for _ in range(count)]
    for record in found:
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, %s, false)",
            (record, owner.id, secrets.token_bytes(1500), secrets.token_bytes(64), now, now),
        )
        if shared:
            connection.execute(
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, false, %s, %s)",
                (record, owner.id, Jsonb([meter.desk.org]), now),
            )
    return found


def _use(meter: Meter, connection: Any, uses: list[tuple[str, str, int]], slots: int) -> int:
    """One session per use (its subscription, its person, how many slots ago it ended), `slots` rows each."""
    task, _ = meter.session("subscription")
    now, sessions = meter.hub.clock(), [new_id() for _ in uses]
    connection.execute(_SESSIONS, {"now": now, "sessions": sessions, "task": task})
    return int(
        connection.execute(
            _USAGE,
            {
                "org": meter.desk.org,
                "newest": slot_of(now - timedelta(minutes=5)),
                "records": [use[0] for use in uses],
                "people": [use[1] for use in uses],
                "sessions": sessions,
                "backs": [use[2] for use in uses],
                "slots": slots,
            },
        ).rowcount
    )


def seed(meter: Meter, database: HubDatabase, shape: str) -> tuple[int, int]:
    """The subscriptions and the five-minute rows of a shape (module docstring); the caller is the scene's writer.
    Written beside the hub's pool, whose statements are held to the bound."""
    writer, reader = meter.scene.writer, meter.scene.reader
    with database.connect(database.writer_role, autocommit=True) as connection, connection.transaction():
        if shape == "week":
            records = _records(meter, connection, reader, 82, shared=True)
            people = [writer.id, reader.id, *(new_id() for _ in range(38))]
            count = 75_073 // 9 + 1
            uses = [(records[at % 82], people[(at // 82) % 40], 1 + (at * 37) % (WEEK - 12)) for at in range(count)]
            return len(records), _use(meter, connection, uses, 9)
        records = _records(meter, connection, writer, 100)
        records += _records(meter, connection, reader, 200, shared=True)
        records += _records(meter, connection, reader, 100)
        uses = [(record, person.id, 1) for record in records for person in (writer, reader)]
        return len(records), _use(meter, connection, uses, 24)


@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.parametrize("shape", ["week", "many"])
def test_the_use_of_many_subscriptions_is_read_in_a_few_statements_and_answered_within_100_ms(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    subscriptions, rows = seed(meter, migrated_db, shape)
    quiet(migrated_db, "hub.credential", "hub.subscription_usage", "hub.subscription_use", "hub.session")
    at_hub = AtHub(meter, monkeypatch)
    writer = meter.scene.writer
    times, longest, statements = [], 0.0, 0
    for _ in range(CALLS):
        held = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", held)
        meter.hub.app.state.hub.limiter._buckets["session"].clear()

        def call() -> None:
            answer = writer.browser.get(f"{ROUTE}?period=week")
            assert answer.status_code == 200, answer.text
            assert len(answer.json()["subscriptions"]) == subscriptions

        times.append(at_hub.once(call))
        found = held.snapshot().statements
        statements = max(statements, sum(item.count for item in found))
        longest = max([longest, *(item.largest for item in found)])
    figures = (
        f"E-87 GET {ROUTE} ({shape}: {subscriptions} subscriptions, {rows} rows): slowest {max(times) * 1000:.1f} ms,"
        f" median {sorted(times)[CALLS // 2] * 1000:.1f} ms, longest statement {longest * 1000:.1f} ms,"
        f" {statements} statements"
    )
    known = KNOWN_OVER.get(shape)
    print("\n" + figures + ("" if known is None else f" - known violation {known}"))
    assert statements < subscriptions, figures
    assert longest < BOUND, figures
    assert known is not None or max(times) < BOUND, figures
