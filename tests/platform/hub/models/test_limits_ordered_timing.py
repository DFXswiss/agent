"""U-HUB-models (timing, rule E-87, ADR-1191 sections 1 and 6): the read of the order a refusal names
(`limits.ordered_before`, one statement per observation) and the device's outbox (`POST /v1/device/outbox`, V2 of
`docs/platform/hub-call-inventory.md`) with a `429` answer within the maximum each, every single call, for a session
with thousands of orders in the log (`ORDERS`) beside the orders of many other sessions (`OTHERS`).

Three histories, all on one subscription, so no earlier order is another access (`SHAPES`): a session that is refused
and resumes again and again, one whose wait moves while it stays, and one that waited the whole time without an access.
Each with a refusal observed now, with one dated before the session's first order, whose read goes through the whole
history, and with one whose date no calendar has (`DATED`). The volume is an estimate: no production row was read. The
time of a push is the hub's own measure (ADR-1191 section 2, `_hub_each`).

The bound is judged only by a measuring run (ADR-3753). What the read takes from the log is judged in every test run
(`test_the_read_ends_at_the_first_order_that_settles_the_grace`): the same few rows however long the history of the
first two shapes is. Of the third it passes over the whole wait (`limits._ORDERED`), which is measured alone."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum
from agent_hub.models import limits
from agent_hub.notifications import signals
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.models.test_admin_private_access_timing import ANY_LINE, _hub_each
from tests.platform.hub.models.test_deferral import _placed
from tests.platform.hub.models.test_limits import _effects, _now
from tests.platform.hub.quiet import quiet
from tests.platform.kind_cases import each_kind

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
ORDERS = 5_000
"""Orders of the measured session: a session refused every minute makes them in less than two days."""
OTHERS = 300_000
"""Orders of other sessions, 15 each."""
RESUMES, STAYS, WAITS = "resumes", "stays", "waits"
SHAPES = {RESUMES: ("(%(count)s - i) %% 2 = 0", 60), STAYS: ("true", 60), WAITS: ("i = %(count)s", 300)}
"""Which of the orders 2 to `count` names the subscription, and the seconds between two orders."""
NOW, EARLY, UNDATED = "observed now", "dated before the first order", "with an impossible date"
DATED = (NOW, EARLY, UNDATED)
IMPOSSIBLE = "2026-02-31T00:00:00.000Z"
"""A date the contract lets through and no calendar has: the hub reads the order as for an observation of now."""
READ = 12
"""The most rows of the log one read may take for an observation dated up to `limits.REACH` before the order: the order,
and per pass over the earlier ones those of `GRACE` and `REACH` at one a minute, the last of which ends it."""

_ORDERS = """
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, candidates,
  applied, decided_at)
SELECT gen_random_uuid(), %(session)s, i, %(org)s, %(device)s, 'timer', CASE WHEN n.named THEN 'subscription' END,
  CASE WHEN n.named THEN 'shared' END, CASE WHEN n.named THEN %(key)s END,
  (SELECT jsonb_agg(jsonb_build_object('key', md5(i || '-' || c), 'reason', NULL, 'free', 50.0, 'placements', c))
    FROM generate_series(1, 8) c),
  n.named, %(now)s - (%(count)s - i) * %(step)s * interval '1 second'
FROM generate_series(2, %(count)s) i CROSS JOIN LATERAL (SELECT {named} AS named) n
"""
_OTHERS = """
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, candidates,
  applied, decided_at)
SELECT gen_random_uuid(), md5('session' || i / 15)::uuid, 1 + i %% 15, %(org)s, %(device)s, 'timer', 'subscription',
  'own', NULL, '[]', true, %(now)s - i * interval '1 second'
FROM generate_series(1, %(count)s) i
"""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The hub's settings bound, and the decision a push leaves for after its answer on the real notification worker."""
    settings.bind(keys.hub.config)
    with real_decisions(keys.hub):
        yield
    settings.unbind()


def _history(keys: Keys, owner: psycopg.Connection[Any], shape: str, count: int, others: int) -> tuple[str, str]:
    """A session with `count` orders of the `shape`, the newest made now, and its subscription."""
    key = _further(keys, keys.bill.scene.writer.id, 20)
    session, order = _placed(keys)
    assert order.key == key
    named, step = SHAPES[shape]
    now = _now(keys)
    values = {"session": session, "key": key, "org": keys.org, "device": keys.device.id, "now": now}
    with statement_budget.fixture_setup("history"):
        first = now - timedelta(seconds=(count - 1) * step)
        owner.execute("UPDATE hub.access_decision SET decided_at = %s WHERE session_id = %s", (first, session))
        owner.execute(_ORDERS.format(named=named), {**values, "count": count, "step": step})
        owner.execute("UPDATE hub.session_access SET seq = %s WHERE session_id = %s", (count, session))
        owner.execute(_OTHERS, {**values, "count": others})
        owner.execute("ANALYZE hub.access_decision")
    return session, key


def _rows(node: dict[str, Any]) -> int:
    """The rows of the log `node` of an analyzed plan and the nodes below it took, those a filter left out included."""
    own = 0
    if node.get("Relation Name") == "access_decision":
        left_out = node.get("Rows Removed by Filter", 0) + node.get("Rows Removed by Index Recheck", 0)
        own = round((node["Actual Rows"] + left_out) * node["Actual Loops"])
    return own + sum(_rows(child) for child in node.get("Plans", []))


def _taken(keys: Keys, session: str, seq: int, at: datetime | None) -> int:
    """The rows of the log `limits.ordered_before` takes for an observation made at `at`, or without a time."""
    with keys.hub.pool.connection() as connection:
        statement = "EXPLAIN (ANALYZE, FORMAT JSON) " + limits._ORDERED
        values = {"session": session, "seq": seq, "settled": None if at is None else at - limits.GRACE}
        [(found,)] = connection.execute(statement, values).fetchall()
    document = json.loads(found) if isinstance(found, str) else found
    return _rows(document[0]["Plan"])


@each_kind()
@pytest.mark.parametrize("shape", [RESUMES, STAYS])
def test_the_read_ends_at_the_first_order_that_settles_the_grace(
    keys: Keys, owner: psycopg.Connection[Any], shape: str, subscription_kind: str
) -> None:
    """A session with 600 orders on one subscription, refused right after the newest one on a device whose clock runs
    `REACH` behind: the read takes only the orders back to the one `GRACE` before the refusal, and the refusal counts.
    Red before #5388: it took every order of the session, twice."""
    keys.kind = subscription_kind
    session, key = _history(keys, owner, shape, 600, 15_000)
    at = _now(keys) - limits.REACH
    assert _taken(keys, session, 600, at) <= READ
    with keys.hub.pool.connection() as connection:
        found = limits.ordered_before(connection, UUID(session), 600, at)
    assert found == (key, at - limits.GRACE, True)
    body = {"session_id": session, "seq": 600, "status": "429", "at": format_time(at)}
    assert keys.status("access_observation", body, keys.device) == ("ok", None)
    assert _effects(keys, session) == ["deferred"]


@each_kind()
@pytest.mark.parametrize("shape", list(SHAPES))
def test_an_impossible_date_is_answered_alike_after_a_long_history(
    keys: Keys, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, shape: str, subscription_kind: str
) -> None:
    """A session with 600 orders and a refusal whose date no calendar has: an order the hub never made is `not_found`,
    every one it made `request_invalid` - the newest one, the one before it, which names no access in two of the
    shapes, and the first -, and nothing is kept. Whether the order is there is asked with a cutoff, so the read takes
    the few rows of an observation of now. Red before for the first two shapes: it took the whole history."""
    keys.kind = subscription_kind
    session, _key = _history(keys, owner, shape, 600, 15_000)
    asked: list[tuple[int, datetime | None]] = []
    read = limits.ordered_before

    def recorded(
        connection: psycopg.Connection[Any], of: UUID, seq: int, at: datetime | None = None
    ) -> tuple[str | None, datetime, bool] | None:
        asked.append((seq, at))
        return read(connection, of, seq, at)

    monkeypatch.setattr(limits, "ordered_before", recorded)
    answers = {601: "not_found", 600: "request_invalid", 599: "request_invalid", 1: "request_invalid"}
    for seq, error in answers.items():
        body = {"session_id": session, "seq": seq, "status": "429", "at": IMPOSSIBLE}
        assert keys.status("access_observation", body, keys.device) == ("rejected", error)
    assert _effects(keys, session) == []
    # a push with a refused item runs once more with savepoints (`agent_hub.outbox.process`), so it asks twice
    assert list(dict.fromkeys(seq for seq, _at in asked)) == list(answers)
    if shape != WAITS:  # the wait right before the order is passed over whatever the cutoff
        assert max(_taken(keys, session, seq, at) for seq, at in asked) <= READ


@pytest.mark.timing
@pytest.mark.timeout(1200)
@each_kind()
@pytest.mark.parametrize("shape", list(SHAPES))
def test_a_refusal_of_a_session_with_thousands_of_orders_answers_within_the_maximum(
    keys: Keys,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    caplog: pytest.LogCaptureFixture,
    *,
    shape: str,
    subscription_kind: str,
) -> None:
    keys.kind = subscription_kind
    session, key = _history(keys, owner, shape, ORDERS, OTHERS)
    quiet(migrated_db, "hub.access_decision")
    for dated in DATED:
        behind = ORDERS * SHAPES[shape][1] + 1 if dated == EARLY else 0
        at = _now(keys) - timedelta(seconds=behind)
        reads: list[float] = []
        for _ in range(TRIES):
            with keys.hub.pool.connection() as connection:
                started = time.perf_counter()
                found = limits.ordered_before(connection, UUID(session), ORDERS, at)
                reads.append(time.perf_counter() - started)
            assert found is not None
            assert found[0] == key
        taken = _taken(keys, session, ORDERS, at)
        pushes = [hub for hub, _client in _pushed(keys, session, None if dated == UNDATED else behind, caplog)]
        for name, figures in (("limits.ordered_before", reads), ("POST /v1/device/outbox (429, hub)", pushes)):
            ordered = sorted(figures)
            print(
                f"\nE-87 {name}, {shape}, {subscription_kind}, {dated}, {ORDERS} orders, {taken} rows of the log read:"
                f" slowest {ordered[-1] * 1000:.1f} ms, median {ordered[len(ordered) // 2] * 1000:.1f} ms of {TRIES}"
            )
        assert max(reads) < BOUND, reads
        assert max(pushes) < BOUND, pushes


def _pushed(
    keys: Keys, session: str, behind: int | None, caplog: pytest.LogCaptureFixture
) -> list[tuple[float, float]]:
    """`(hub, client)` seconds of `TRIES` pushes of a `429` dated `behind` s ago, each a second after the last; None:
    with an impossible date, which the hub refuses."""
    answer = ("ok", None) if behind is not None else ("rejected", "request_invalid")

    def push() -> None:
        at = IMPOSSIBLE if behind is None else format_time(_now(keys) - timedelta(seconds=behind))
        body = {"session_id": session, "seq": ORDERS, "status": "429", "at": at}
        assert keys.status("access_observation", body, keys.device) == answer

    def settle() -> None:
        signals.wait()  # the decision the push leaves is no part of the next one
        keys.hub.clock.advance(1)

    return _hub_each(push, caplog, TRIES, after=settle, line=ANY_LINE)
