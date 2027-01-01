"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the one release statement of the shared subscriptions
(`shared.RELEASED`, ADR-788) answers within the maximum for every single call at 1,000 released records of each agent
program - five organizations with 200 records of each, the most one owner holds of one (`MAX_SUBSCRIPTIONS`), asked
for the first program as a decision asks and for both as a list does (ADR-1882) -, among `NOISE` other
organizations with three members each and as many private ones in the membership table, asked for `ASKED` organizations
at once (the five and others: the device state asks every organization a device is assigned in, `store.shared_for`, and
the occasions every organization with a waiting session, `agent_hub.models.occasions`), the first call on a fresh
connection and each of `TRIES` calls, each in a transaction of its own as a request runs it; and it runs without JIT
(`shared.released_in`, `agent_hub.monitoring.capacity._no_jit`): the plan of `RELEASED` under the setting the call
left holds no JIT. The same statement with the server's default (JIT on, the code before pull request #1930) is
measured in the same scene during the fixture's setup and printed next to it as the figures "before" (ADR-1191
section 7). On a one-core work VM, four runs (pull request #1930), for 5, 100, 1,000 and 5,000 asked organizations:
before, every call compiled (estimate 846,803, inlining and optimization), the first call 115-146, 117-122, 119-130 and
132-165 ms, the fastest of 20 82-97, 84, 88 and 101-102 ms (three runs); after, no JIT, the first call 5.1-5.4,
5.8-6.0, 10.3-11.0 and 24.3-25.3 ms, the slowest of 20 5.1-5.4, 5.8-6.0, 10.3-11.0 and 24.3-26.9 ms. The volume is an
estimate, not a reading of production.

The bound is judged only by a measuring run (ADR-3753). That the rule reads its releases with one statement and without
JIT (`_released`) is judged in every test run as well, over a few records
(`test_the_rule_reads_its_releases_with_one_statement_without_jit`)."""

from __future__ import annotations

import itertools
import time
from collections import Counter
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import maximum
from agent_hub.subscriptions import shared, store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _further
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
FIRST, SECOND = shared.KINDS
TRIES = 20
ORGS = 5
RELEASED = 200
ASKED = (5, 100, 1_000, 5_000)
"""The sizes of the asked lists: the five organizations of the records and further ones of the scene."""
NOISE = 20_000
"""Other organizations with three members each, and as many private organizations of one user each (as the timing
test of the admin's private organization, pull request #1907, seeds them)."""
SEEDED = ("hub.org", "hub.org_member", "hub.credential", "hub.subscription_use")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""

_NOISE = """
WITH o AS (
  INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)
  SELECT gen_random_uuid(), i %% 2 = 0, gen_random_uuid(), gen_random_uuid(), %(t0)s, 0, 'h'
  FROM generate_series(1, %(count)s) i RETURNING id, private
)
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT o.id, gen_random_uuid(), 'user', CASE WHEN n = 1 THEN 'admin' ELSE 'member' END, 0
FROM o, generate_series(1, 3) n WHERE NOT o.private OR n = 1
"""
_OTHERS = "SELECT id::text FROM hub.org WHERE NOT (id::text = ANY(%s)) ORDER BY id LIMIT %s"


def _org(keys: Keys, owner: str) -> str:
    """Another organization the scene's device is assigned in, `owner` an active member with write access to its
    workgroup (so the device is eligible for the owner's `CK` through it)."""
    org, wg, device = new_id(), new_id(), keys.device.id
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        org,
        wg,
        owner,
        T0,
    )
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    member = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    keys.execute(member, org, device, "device", "device")
    keys.execute(member, org, owner, "user", "member")
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device)
    keys.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, owner
    )
    return org


def _fresh(database: HubDatabase) -> psycopg.Connection[Any]:
    """A new connection of the hub's writer role, never prepared, as the hub's pool hands them out."""
    connection = psycopg.connect(database.writer_url)
    connection.prepare_threshold = None
    return connection


def _calls(database: HubDatabase, call: Callable[[psycopg.Connection[Any]], object]) -> list[float]:
    """The seconds of `TRIES` calls on a fresh connection, the first one first, each in a transaction of its own."""
    times = []
    with _fresh(database) as connection:
        for _ in range(TRIES):
            started = time.perf_counter()
            call(connection)
            times.append(time.perf_counter() - started)
            connection.commit()
    return times


def _plan(connection: psycopg.Connection[Any], params: dict[str, Any]) -> str:
    found = connection.execute("EXPLAIN " + shared.RELEASED, params).fetchall()
    return "\n".join(str(row[0]) for row in found)


class _Explaining:
    """A connection for `shared.released_in` that explains `RELEASED` right before it runs, in the same transaction
    and under the same settings (`plans`), and notes whether the server may compile it then (`jit`); every other call
    goes to the connection unchanged."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.plans: list[str] = []
        self.jit: list[str] = []

    def execute(self, query: str, params: Any = None) -> Any:
        if query == shared.RELEASED:
            self.plans.append(_plan(self.connection, params))
            [(jit,)] = self.connection.execute("SELECT current_setting('jit')").fetchall()
            self.jit.append(jit)
        return self.connection.execute(query, params)

    def transaction(self) -> Any:
        return self.connection.transaction()


def _released(connection: psycopg.Connection[Any], orgs: list[str], kinds: tuple[str, ...], count: int) -> None:
    """The rule finds the `count` released records of each of `kinds` with one statement, which runs without JIT."""
    explaining = _Explaining(connection)
    found = shared.released_in(cast(Any, explaining), orgs, None, kinds=kinds)
    scene = f"{len(orgs)} organizations, {' and '.join(kinds)}"
    assert Counter(release.kind for release in found) == dict.fromkeys(kinds, count)
    assert len(explaining.plans) == 1, explaining.plans
    assert "JIT" not in explaining.plans[0], (scene, explaining.plans[0])
    assert explaining.jit == ["off"], scene


def test_the_rule_reads_its_releases_with_one_statement_without_jit(keys: Keys, migrated_db: HubDatabase) -> None:
    """`_released` in every test run: on a connection on which the server compiles every statement, however cheap, the
    rule still switches that off for its own."""
    writer = keys.bill.scene.writer.id
    orgs = [keys.org, _org(keys, writer)]
    for org, kind, used in itertools.product(orgs, shared.KINDS, (10.0, 20.0)):
        _further(keys, writer, used, orgs=[org], kind=kind)
    with _fresh(migrated_db) as connection:
        connection.execute("SET jit = on")
        connection.execute("SET jit_above_cost = 0")
        connection.commit()
        for kinds in ((FIRST,), (SECOND,), shared.KINDS):
            _released(connection, orgs, kinds, len(orgs) * 2)
            connection.commit()  # and with it the setting of the rule: the next call starts with JIT on again


@pytest.fixture
def estate(keys: Keys, migrated_db: HubDatabase) -> tuple[dict[int, list[str]], dict[int, dict[str, Any]]]:
    """The volume (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`); the asked
    lists by size, and per size the figures of the statement with the server's default (JIT on): the first call, the
    fastest and the slowest of `TRIES` and whether its plan compiles."""
    with statement_budget.fixture_setup("estate"):
        writer = keys.bill.scene.writer.id
        orgs = [keys.org, *(_org(keys, writer) for _ in range(ORGS - 1))]
        for org in orgs:
            for number in range(RELEASED):
                _further(keys, writer, float(number % 90), orgs=[org])
        keys.execute("UPDATE hub.credential SET kind = %s WHERE NOT is_primary", SECOND)
        for org in orgs:
            for number in range(RELEASED):
                _further(keys, writer, float(number % 90), orgs=[org])
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(_NOISE, {"t0": T0, "count": 2 * NOISE})
            connection.execute("ANALYZE " + ", ".join(SEEDED))
            others = [row[0] for row in connection.execute(_OTHERS, (orgs, max(ASKED) - ORGS)).fetchall()]
        quiet(migrated_db, *SEEDED)
        asked = {size: sorted([*orgs, *others[: size - ORGS]]) for size in ASKED}
        before = {}
        for size, names in asked.items():
            params = {"orgs": names, "pooled": False, "kinds": list(shared.KINDS)}

            def statement(connection: psycopg.Connection[Any], p: dict[str, Any] = params) -> object:
                return connection.execute(shared.RELEASED, p)

            times = _calls(migrated_db, statement)
            with _fresh(migrated_db) as connection:
                jit = "JIT" in _plan(connection, params)
            before[size] = {
                "first_ms": round(times[0] * 1000, 1),
                "fastest_ms": round(min(times) * 1000, 1),
                "slowest_ms": round(max(times) * 1000, 1),
                "jit": jit,
            }
    return asked, before


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_release_statement_answers_within_the_maximum_at_a_thousand_records(
    keys: Keys,
    migrated_db: HubDatabase,
    estate: tuple[dict[int, list[str]], dict[int, dict[str, Any]]],
) -> None:
    asked, before = estate
    figures: dict[str, float] = {}
    for (size, names), kinds in itertools.product(asked.items(), ((FIRST,), (SECOND,), shared.KINDS)):

        def rule(connection: psycopg.Connection[Any], n: list[str] = names, k: tuple[str, ...] = kinds) -> object:
            return shared.released_in(connection, n, None, kinds=k)

        times, scene = _calls(migrated_db, rule), f"{size} organizations, {' and '.join(kinds)}"
        figures[f"released_in, {scene}, first call"] = times[0]
        figures[f"released_in, {scene}, slowest of {TRIES}"] = max(times)
        with _fresh(migrated_db) as connection:
            _released(connection, names, kinds, ORGS * RELEASED)
    orgs = asked[ORGS]
    writer = UUID(keys.bill.scene.writer.id)
    with keys.hub.pool.connection() as connection:
        figures["store.shared_for (device in five organizations)"] = _slowest(
            lambda: store.shared_for(connection, UUID(keys.device.id), orgs, None, kinds=shared.KINDS)
        )
        figures["usable_by (member of five organizations)"] = _slowest(
            lambda: shared.usable_by(connection, writer, None)
        )
    print("".join(f"\nE-87 before, {size} organizations: {found}" for size, found in before.items()))
    print("".join(f"\nE-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest
