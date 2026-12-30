"""U-HUB-orgs unique name (timing, ADR-2813, ADR-1191): `PUT /v1/orgs/{org}/unique-name` and `GET /v1/me` with the
names answer every single call within the maximum in the hub's process, and every database statement of them stays
within the maximum, on a real PostgreSQL with `ORGS` organizations that each had `unique_name.MAX_NAMES` names, a caller
who is a member of `MINE` of them, and `WAITING` rows of `hub.audit_read_wait` that wait for the audit lock.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`); every statement is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a fresh instance
for the test). The kinds of calls: a change between two own names, the same name again, one name too many, a name of
another organization, a name out of form, and the read of the caller's names. All of them run while no lock is held and
again while another transaction holds the row of the organization `FOR UPDATE` as an append to its log does, the global
audit lock (the rows of the changes wait), and both as that append does before its commit. The names of a push message
(`unique_name.readable`) are read in one statement for `ROWS` notifications, and those of a device state
(`unique_name.named`) in one statement for `ROWS` organizations.
"""

from __future__ import annotations

import gc
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, LiteralString
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.device.routes import STATE_SNAPSHOT
from agent_hub.http import limits, timing
from agent_hub.orgs import unique_name
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS, WARM = 40, 5
ORGS, MINE = 2000, 50
WAITING = 100_000
ROWS = 1000
ROUTES = ("PUT /v1/orgs/{org}/unique-name", "GET /v1/me")
NO_CONTRACT = {"contract": False}
SEEDED = ("hub.org", "hub.org_member", "hub.org_unique_name", "hub.org_current_name", "hub.audit_read_wait")

VOLUME = f"""
CREATE TEMP TABLE seed_org ON COMMIT DROP AS SELECT {V7} AS id, i FROM generate_series(1, %(orgs)s) i;
INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)
  SELECT id, false, {V7}, %(user)s, %(now)s, 0, repeat('A', 43) FROM seed_org;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
  SELECT id, %(user)s, 'user', 'member', 0 FROM seed_org WHERE i <= %(mine)s;
INSERT INTO hub.org_unique_name (name, org_id, set_by, set_at)
  SELECT 'seed-' || o.i || '-' || n, o.id, %(user)s, %(now)s - n * interval '1 day'
  FROM seed_org o CROSS JOIN generate_series(1, %(names)s) n;
INSERT INTO hub.org_current_name (org_id, unique_name, set_by, set_at)
  SELECT id, 'seed-' || i || '-1', %(user)s, %(now)s FROM seed_org;
INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)
  SELECT %(now)s, 'hub', 'read.me', 'ok', '{{}}'::jsonb FROM generate_series(1, %(waiting)s)
"""


ORG_ROW = "SELECT 1 FROM hub.org WHERE id = %(org)s FOR UPDATE"
AUDIT = f"SELECT pg_catalog.pg_advisory_xact_lock({AUDIT_LOCK})"
HELD: Mapping[str, tuple[LiteralString, ...]] = {
    "free": (),
    "row": (ORG_ROW,),
    "audit": (AUDIT,),
    "append": (ORG_ROW, AUDIT),
}
"""What another transaction holds during the calls, in the order an append to the organization's log takes it."""


@contextmanager
def held(database: HubDatabase, org: str, statements: Sequence[LiteralString]) -> Iterator[None]:
    """Another transaction outside the hub's pool holds the locks of `statements` until the block ends."""
    holding, end = threading.Event(), threading.Event()

    def hold() -> None:
        with psycopg.connect(database.writer_url) as connection:
            for statement in statements:
                connection.execute(statement, {"org": org})
            holding.set()
            end.wait(120)

    holder = threading.Thread(target=hold, name="lock-holder")
    holder.start()
    try:
        assert holding.wait(30), "the holder never took its locks"
        yield
    finally:
        end.set()
        holder.join(30)


@pytest.mark.timing
def test_the_unique_name_and_the_names_of_me_stay_below_the_maximum(
    world: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, draft, unnamed = world.hub, world.public_org(), world.public_org()
    values = {
        "now": hub.clock(),
        "user": draft.founder.id,
        "orgs": ORGS,
        "mine": MINE,
        "names": unique_name.MAX_NAMES,
        "waiting": WAITING,
    }
    with owner.transaction():  # the seed through the owner's own connection, outside the hub's figures
        for statement in VOLUME.split(";\n"):
            if statement.strip():
                owner.execute(statement, values)
    quiet(migrated_db, *SEEDED)
    admin, path = draft.founder.browser, f"/v1/orgs/{draft.id}/unique-name"
    for index in range(unique_name.MAX_NAMES):  # the route's own organization had every name it may have
        assert admin.put(path, json={"unique_name": f"own-{index}"}).status_code == 200
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    current = [0]

    def change() -> int:
        current[0] = 1 - current[0]
        return int(admin.put(path, json={"unique_name": f"own-{current[0]}"}).status_code)

    def refused(name: str) -> Callable[[], int]:
        return lambda: int(admin.put(path, json={"unique_name": name}, extensions=NO_CONTRACT).status_code)

    def taken() -> int:
        other = f"/v1/orgs/{unnamed.id}/unique-name"
        answer = unnamed.founder.browser.put(other, json={"unique_name": "seed-7-3"}, extensions=NO_CONTRACT)
        assert answer.json()["detail"] == {"reason": "name_taken"}
        return int(answer.status_code)

    kinds: dict[str, tuple[Callable[[], int], int]] = {
        "change": (change, 200),
        "same": (lambda: int(admin.put(path, json={"unique_name": f"own-{current[0]}"}).status_code), 200),
        "limit": (refused("one-more"), 409),
        "taken": (taken, 409),
        "form": (refused("-"), 400),
        "me": (lambda: int(admin.get("/v1/me").status_code), 200),
    }

    def measure(label: str, calls: int) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        for name, (call, status) in kinds.items():
            for _ in range(calls):
                before = len(timer.seen)
                assert call() == status, name
                assert len(timer.seen) == before + 1
                found.setdefault(f"{label} {name}", []).append(timer.seen[-1])
        return found

    measure("warm", WARM)
    gc.collect()
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    measured: dict[str, list[float]] = {}
    for label, statements in HELD.items():
        with held(migrated_db, draft.id, statements):
            measured |= measure(label, CALLS)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    shapes = [item for item in figures_now.snapshot().statements if item.owner in ROUTES]
    assert {item.owner for item in shapes} == set(ROUTES)
    for item in shapes:
        print("statement ms largest", item.owner, round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    body = admin.get("/v1/me").json()
    assert len(body["orgs"]) == MINE + 1
    assert {len(org["former_names"]) for org in body["orgs"]} == {unique_name.MAX_NAMES - 1}
    over = {name: max(found) for name, found in measured.items() if max(found) >= BOUND_SECONDS}
    assert over == {}
    assert [item.shape.text[:80] for item in shapes if item.largest >= BOUND_SECONDS] == []


@pytest.mark.timing
def test_the_names_of_a_push_are_one_short_statement(
    world: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    person = world.user()
    values = {
        "now": world.hub.clock(),
        "user": person.id,
        "orgs": ORGS,
        "mine": ORGS,
        "names": 2,
        "waiting": 1,
    }
    with owner.transaction():
        for statement in VOLUME.split(";\n"):
            owner.execute(statement, values)
    quiet(migrated_db, *SEEDED)
    orgs = [row[0] for row in world.rows("SELECT org_id FROM hub.org_current_name LIMIT %s", ROWS)]
    durations = []
    with world.hub.pool.connection() as connection:
        for _ in range(CALLS):
            started = time.perf_counter()
            found = unique_name.readable(connection, orgs, [UUID(person.id)] * ROWS)
            durations.append(time.perf_counter() - started)
            assert len(found) == ROWS
    print("ms max/p99/median push names", [round(value, 1) for value in figures(durations)])
    assert max(durations) < BOUND_SECONDS


@pytest.mark.timing
def test_the_names_of_a_device_state_are_one_short_statement(
    world: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`unique_name.named` for a device that reads `ROWS` organizations, each with every name it may have, under the
    transaction setting of `GET /v1/device/state`."""
    values = {
        "now": world.hub.clock(),
        "user": world.user().id,
        "orgs": ORGS,
        "mine": 1,
        "names": unique_name.MAX_NAMES,
        "waiting": 1,
    }
    with owner.transaction():
        for statement in VOLUME.split(";\n"):
            owner.execute(statement, values)
    quiet(migrated_db, *SEEDED)
    orgs = [row[0] for row in world.rows("SELECT org_id FROM hub.org_current_name LIMIT %s", ROWS)]
    durations = []
    for _ in range(CALLS):
        with world.hub.pool.connection() as connection:
            connection.execute(STATE_SNAPSHOT, prepare=False)
            started = time.perf_counter()
            found = unique_name.named(connection, orgs)
            durations.append(time.perf_counter() - started)
            connection.rollback()
        assert len(found) == ROWS
    assert {len(item["former_names"]) for item in found} == {unique_name.MAX_NAMES - 1}
    print("ms max/p99/median device names", [round(value, 1) for value in figures(durations)])
    assert max(durations) < BOUND_SECONDS
