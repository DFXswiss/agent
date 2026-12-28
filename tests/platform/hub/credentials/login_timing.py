"""The volume and the measure of the timing tests of the second program's login and credentials (rule E-87, ADR-1191
section 6), shared by `test_program_login_timing.py` (the login, the record and the switch `multi_agent`),
`test_program_login_store_timing.py` (the routes that store the second program's subscription) and
`test_program_login_decide_timing.py` (the routes that decide again for a pinned session). Each of the two route tests
builds the whole session volume of `tests/platform/hub/models/test_program_limits_timing.py` (`volume`) in a database
of its own, so each stands in a file of its own: one part of the job `timing` holds each within its time
(`scripts/affected_tests.py`, `TIMING_SECONDS`). The volume is an estimate of production's: no production row was
read."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any

import psycopg

from agent_hub.http import timing
from agent_hub.models import limits
from tests.platform.hub import statement_budget
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN, _request
from tests.platform.hub.models.test_program_limits import FAMILY
from tests.platform.hub.models.test_program_limits_timing import (
    VOLUME_TABLES,
    clone,
    deferred_indexes,
    place,
    volume,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions import test_records as further

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
REQUESTS = 500_000
"""Device requests of other users (`hub.device_request`), ended, never deleted (E-66)."""
RECORDS = 100_000
"""Stored records of other owners (`hub.credential`)."""
NOTICES = 500_000
"""Change notices of other devices and owners (`hub.credential_notice`)."""
DEVICES = "/v1/me/devices"
KIND = f"{FAMILY}_subscription"
"""The second program's subscription."""
DEFERRED = ("device_request", "credential_notice")
"""The tables of `_estate` whose secondary indexes are built after its load (`deferred_indexes`)."""
SEEDED = ("hub.device_request", "hub.credential", "hub.credential_notice", "hub.device")
"""The tables `estate` fills or analyzes, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
PLACED_SEEDED = tuple(dict.fromkeys((*VOLUME_TABLES.replace(" ", "").split(","), *SEEDED)))
"""The tables `placed` fills (the session volume, `VOLUME_TABLES`, and `estate`), quieted before the first timed call;
`hub.device` is in both and is quieted once."""

_REQUEST = {
    "id": "gen_random_uuid()",
    "user_id": "gen_random_uuid()",
    "device_id": "gen_random_uuid()",
    "slot": "NULL",
    "state": "(ARRAY['answered', 'expired', 'failed'])[1 + i %% 3]",
    "created_at": "t.created_at - i * interval '1 minute'",
    "expires_at": "t.created_at - i * interval '1 minute' + interval '10 minutes'",
}
"""Ended requests of other users on other devices."""
_RECORD = {"id": "gen_random_uuid()", "owner_id": "gen_random_uuid()"}
"""The record of another owner."""
_NOTICES = """
INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at)
SELECT gen_random_uuid(), gen_random_uuid(), 'claude_subscription', now() - i * interval '1 second'
FROM generate_series(1, %(count)s) i
"""
_BLOCK = (
    "INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id,"
    " created_at) VALUES (gen_random_uuid(), %s, 'blocked', %s, NULL, NULL, %s, gen_random_uuid(), %s, %s)"
)
_OPEN = "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL"


def estate(desk: Desk, owner: psycopg.Connection[Any], template: str) -> None:
    """Other users' requests, records and notices at production's size; `template` names a stored request."""
    [(record,)] = desk.world.rows("SELECT id FROM hub.credential ORDER BY created_at LIMIT 1")
    with deferred_indexes(owner, DEFERRED), storing(desk.hub.pool) as connection:
        clone(connection, "device_request", template, REQUESTS, _REQUEST)
        clone(connection, "credential", record, RECORDS, _RECORD)
        connection.execute(_NOTICES, {"count": NOTICES})
    # what autovacuum does after a load (`ANALYZE` needs the owner of the tables)
    owner.execute("ANALYZE hub.device_request, hub.credential, hub.credential_notice, hub.device")


def placed(desk: Desk, owner: psycopg.Connection[Any]) -> tuple[Json, str]:
    """The writer's own records of both programs, a live session pinned to the second program's subscription (the
    template of the session volume, `volume`) and a live session of the first program, both placed on orders the
    device carries out, over the volume of the sessions and of the other cases; the stored record of the second
    program and the pinned session."""
    writer, device = desk.scene.writer, desk.scene.device
    own = desk.record(writer, KIND, body=PROGRAM_LOGIN)
    status(desk.put(writer, own, 0), 200)
    status(desk.put(writer, desk.record(writer, further.KIND), 0), 200)
    pinned = place(desk.hub, desk.scene, "subscription")
    keys = [str(own["header"]["id"]), limits.own_api_key(writer.id, FAMILY)]  # those the pinned session runs under
    # only the bulk loads run as marked fixture setup (`tests/platform/hub/statement_budget.py`): the stored records,
    # the placed sessions and the request are hub work and stay unmarked (in a test's call the marker exempts nothing)
    with statement_budget.fixture_setup("placed_volume"):
        volume(desk.hub, owner, pinned, keys)
    place(desk.hub, desk.scene, None)  # after the volume, whose load pins every task without a combination
    template = _request(desk, writer, device)
    with statement_budget.fixture_setup("placed_estate"):
        estate(desk, owner, template)
    assert len(desk.world.rows(LIVE_PLACED, writer.id)) == 2
    return own, pinned


LIVE_PLACED = (
    "SELECT s.id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.owner_id = %s AND s.state NOT IN ('stopped', 'failed') AND a.applied AND a.kind IS NOT NULL"
)
"""The owner's live sessions on an order a runner carried out: the sessions every occasion decides again for."""


def slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    return slowest_sent(lambda: None, lambda _prepared: call())


def slowest_sent(prepare: Callable[[], Any], call: Callable[[Any], object]) -> float:
    """`slowest` of calls that each get what `prepare` made for them outside the measure (a sealed envelope). A call of
    `BOUND` or longer prints its split (`split`), so a run that fails names what the call waited for."""
    found, noted, done = 0.0, [], timing.statement_done

    def note(query: Any, seconds: float, *, command: bool = False, fixed: timing.Shape | None = None) -> None:
        shape = fixed or (timing.command_shape(query) if command else timing.shape_of(query))
        noted.append((seconds, shape.text))
        done(query, seconds, command=command, fixed=fixed)

    timing.statement_done = note
    try:
        for _ in range(TRIES):
            prepared = prepare()
            noted.clear()
            started = time.perf_counter()
            call(prepared)
            taken = time.perf_counter() - started
            if taken >= BOUND:
                print(f"\n{split(taken, noted)}\nmachine: {statement_budget.pressure()}")
            found = max(found, taken)
    finally:
        timing.statement_done = done
    return found


def split(taken: float, noted: Sequence[tuple[float, str]]) -> str:
    """What a call of `taken` seconds spent: its statements, its commits among them, the rest, and each statement from
    the longest on (those of the hub's workers during the call included)."""
    commits = [seconds for seconds, text in noted if text == "COMMIT"]
    whole = sum(seconds for seconds, _text in noted)
    head = (
        f"over the bound: {taken * 1000:.1f} ms, {len(noted)} statements {whole * 1000:.1f} ms, of them"
        f" {len(commits)} COMMIT {sum(commits) * 1000:.1f} ms, the rest {(taken - whole) * 1000:.1f} ms"
    )
    each = (f"  {seconds * 1000:.1f} ms {text[:120]}" for seconds, text in sorted(noted, reverse=True))
    return "\n".join([head, *each])


def status(response: Any, expected: int) -> None:
    assert response.status_code == expected, response.text


def report(figures: dict[str, float]) -> None:
    """One `E-87` line per timed call, each at the start of a line (pytest's progress may stand before the first)."""
    print("".join(f"\nE-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))


def blocks(desk: Desk, key: str) -> int:
    [(count,)] = desk.world.rows(_OPEN, key)
    return int(count)


def block(desk: Desk, key: str) -> None:
    """An open block of `key`, the one before it ended by the previous write."""
    assert blocks(desk, key) == 0
    now = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        connection.execute(_BLOCK, (key, now, new_id(), desk.scene.device.id, now))
