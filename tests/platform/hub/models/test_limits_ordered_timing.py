"""U-HUB-models (timing, rule E-87, ADR-1191 sections 1 and 6): the read of the order a refusal names
(`limits.ordered_before`, one statement per observation) and the device's outbox (`POST /v1/device/outbox`, V2 of
`docs/platform/hub-call-inventory.md`) with a `429` answer within the maximum each, every single call, for a session
with thousands of orders in the log (`ORDERS`) beside the orders of many other sessions (`OTHERS`).

Three histories, all on one subscription, so no earlier order is another access (`SHAPES`): a session that is refused
and resumes again and again, one whose wait moves while it stays, and one that waited the whole time without an access.
The volume is an estimate: no production row was read.

The bound is judged only by a measuring run (ADR-3753). What the read takes from the log is judged in every test run
(`test_the_read_ends_at_the_first_order_that_settles_the_grace`): the same few rows however long the history of the
first two shapes is. Of the third it passes over the whole wait (`limits._ORDERED`), which is measured alone."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import timedelta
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
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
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
READ = 12
"""The most rows of the log one read may take: the order, and per pass over the earlier ones those of `LOOK_BACK` at one
a minute and the one that ends it."""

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


def _taken(keys: Keys, session: str, seq: int) -> int:
    with keys.hub.pool.connection() as connection:
        statement = "EXPLAIN (ANALYZE, FORMAT JSON) " + limits._ORDERED
        [(found,)] = connection.execute(statement, (session, seq)).fetchall()
    document = json.loads(found) if isinstance(found, str) else found
    return _rows(document[0]["Plan"])


@each_kind()
@pytest.mark.parametrize("shape", [RESUMES, STAYS])
def test_the_read_ends_at_the_first_order_that_settles_the_grace(
    keys: Keys, owner: psycopg.Connection[Any], shape: str, subscription_kind: str
) -> None:
    """A session with 600 orders on one subscription: the read takes only the orders of `LOOK_BACK` and the one that
    ends it, and the refusal counts. Red before: it took every order of the session, twice."""
    keys.kind = subscription_kind
    session, key = _history(keys, owner, shape, 600, 15_000)
    assert _taken(keys, session, 600) <= READ
    with keys.hub.pool.connection() as connection:
        found = limits.ordered_before(connection, UUID(session), 600)
    assert found == (key, _now(keys) - limits.LOOK_BACK, True)
    # right after the newest order, by a device whose clock runs behind by the margin: past the grace all the same
    at = format_time(_now(keys) - limits.REACH)
    body = {"session_id": session, "seq": 600, "status": "429", "at": at}
    assert keys.status("access_observation", body, keys.device) == ("ok", None)
    assert _effects(keys, session) == ["deferred"]


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.parametrize("shape", list(SHAPES))
def test_a_refusal_of_a_session_with_thousands_of_orders_answers_within_the_maximum(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase, shape: str
) -> None:
    session, key = _history(keys, owner, shape, ORDERS, OTHERS)
    quiet(migrated_db, "hub.access_decision")
    reads: list[float] = []
    for _ in range(TRIES):
        with keys.hub.pool.connection() as connection:
            started = time.perf_counter()
            found = limits.ordered_before(connection, UUID(session), ORDERS)
            reads.append(time.perf_counter() - started)
        assert found is not None
        assert found[0] == key
    taken = _taken(keys, session, ORDERS)
    pushes: list[float] = []
    for _ in range(TRIES):
        body = {"session_id": session, "seq": ORDERS, "status": "429", "at": format_time(_now(keys))}
        with contracts_after():
            started = time.perf_counter()
            answered = keys.status("access_observation", body, keys.device)
            pushes.append(time.perf_counter() - started)
        assert answered == ("ok", None)
        signals.wait()  # the decision the push leaves is no part of the next one
        keys.hub.clock.advance(1)
    for name, figures in (("limits.ordered_before", reads), ("POST /v1/device/outbox (429, client)", pushes)):
        ordered = sorted(figures)
        print(
            f"\nE-87 {name}, {shape}, {ORDERS} orders, {taken} rows of the log read:"
            f" slowest {ordered[-1] * 1000:.1f} ms, median {ordered[len(ordered) // 2] * 1000:.1f} ms of {TRIES}"
        )
    assert max(reads) < BOUND, reads
    assert max(pushes) < BOUND, pushes
