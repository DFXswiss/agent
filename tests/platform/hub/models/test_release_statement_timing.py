"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the one release statement of the shared subscriptions
(`shared.RELEASED`, ADR-788) answers within 100 ms for every single call at 1,000 released records - five
organizations with 200 records each, the most one owner holds (`MAX_SUBSCRIPTIONS`) -, asked for all of them at once, as
the device state of a device in five organizations (`store.shared_for`) and a member's list of five organizations
(`shared.usable_by`) ask it, among `NOISE` other organizations with three members each and as many private ones in the
membership table, and its plan compiles nothing (no JIT). The former statement (`FORMER` of
`tests/platform/hub/usage/test_subscription_one_rule.py`, which also compares the answers) walked the elements of each
record's use and probed the membership table for each; it is measured in the same scene during the fixture's setup
(`statement_budget.fixture_setup`: reported, not failed) and printed next to the new one as the figures "before" and
"after" (ADR-1191 section 7). On a one-core work VM, three runs (pull request #1930): before, estimate 846,803, JIT
with inlining and optimization (113-132 ms), the slowest of 20 calls 91-136 ms; after, estimate 42,490, no JIT, the
slowest of 20 calls 3.6-4.2 ms. The volume is an estimate, not a reading of production."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.subscriptions import shared, store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _further
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.usage.test_subscription_one_rule import FORMER

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
ORGS = 5
RELEASED = 200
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


def _figures(keys: Keys, statement: str, params: dict[str, Any]) -> dict[str, Any]:
    """The plan's estimated total cost, whether it compiles (JIT) with its time and its optimization, and the slowest
    of `TRIES` single calls of `statement` (one `EXPLAIN ANALYZE` first, then the calls)."""
    with keys.hub.pool.connection() as connection:
        [(found,)] = connection.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + statement, params).fetchall()
        jit = found[0].get("JIT")
        slowest = _slowest(lambda: connection.execute(statement, params).fetchall())
    return {
        "estimate": found[0]["Plan"]["Total Cost"],
        "jit_ms": None if jit is None else jit["Timing"]["Total"],
        "jit_optimization": None if jit is None else jit["Options"]["Optimization"],
        "slowest_ms": slowest * 1000,
    }


@pytest.fixture
def estate(keys: Keys, migrated_db: HubDatabase) -> tuple[list[str], dict[str, Any]]:
    """The volume (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`); the
    organizations and the figures of the former statement in that scene."""
    with statement_budget.fixture_setup("estate"):
        writer = keys.bill.scene.writer.id
        orgs = [keys.org, *(_org(keys, writer) for _ in range(ORGS - 1))]
        for org in orgs:
            for number in range(RELEASED):
                _further(keys, writer, float(number % 90), orgs=[org])
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(_NOISE, {"t0": T0, "count": 2 * NOISE})
            connection.execute("ANALYZE " + ", ".join(SEEDED))
        quiet(migrated_db, *SEEDED)
        before = _figures(keys, FORMER, {"orgs": sorted(orgs), "pooled": False})
    return orgs, before


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_release_statement_answers_within_100_ms_at_a_thousand_records(
    keys: Keys, estate: tuple[list[str], dict[str, Any]]
) -> None:
    orgs, before = estate
    params = {"orgs": sorted(orgs), "pooled": False}
    writer = UUID(keys.bill.scene.writer.id)
    after = _figures(keys, shared.RELEASED, params)
    with keys.hub.pool.connection() as connection:
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + shared.RELEASED, params).fetchall())
        assert "JIT" not in plan, plan
        assert len(shared.released_in(connection, orgs, None)) == ORGS * RELEASED
        figures = {
            "RELEASED (1,000 records, five organizations)": _slowest(
                lambda: connection.execute(shared.RELEASED, params).fetchall()
            ),
            "released_in": _slowest(lambda: shared.released_in(connection, orgs, None)),
            "store.shared_for (device in five organizations)": _slowest(
                lambda: store.shared_for(connection, UUID(keys.device.id), orgs, None)
            ),
            "usable_by (member of five organizations)": _slowest(lambda: shared.usable_by(connection, writer, None)),
        }
    print(f"\nE-87 before (FORMER): {before}\nE-87 after (RELEASED): {after}")
    print("".join(f"\nE-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
