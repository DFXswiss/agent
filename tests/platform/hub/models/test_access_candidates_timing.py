"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6, pull request #1942): the two requests that decide the
model access of a session in their transaction - the creation of a task with its main session (`POST /v1/tasks`,
`agent_hub.sessions.lifecycle.place`) and the registration of a child session (`POST /v1/device/operations` with
`subagent.request`, `agent_hub.operations.children.create_child`) - at 1,000 candidates of one organization (further
subscriptions released for it, each with a complete reading, of one owner and of ten owners). Each request is timed by
the hub itself as section 2 measures it (`agent_hub.http.timing`, the line `hub.request ... ms=`: from the hand-over
of the request to the last byte of its answer) and by the client, every single request.

Three series per request: warm; right after a restart whose job `subscriptions.warm_signatures` has run (the hub's
process caches emptied and the pool's connections replaced by new ones, `_restart`, then the job); and right after
such a restart before the job has run, when the decision checks every signature in the request (`BEFORE_JOB`:
reported, not bounded). Every statement stays within the budget (`statement_budget`).

The bound is not held at this volume on a one-core machine: single requests over 100 ms occur in every state, and the
window before the job is over it throughout (the known violations V7 and V33 of `docs/platform/hub-call-inventory.md`,
the owner's decision of 2026-12-21 on #1942, option D). This test fails until their repair, option C (the candidate
lists prepared in the background, ADR-1191 section 4, a pull request of its own), lands.

This file needs the release statement of #1930: without it the statement alone takes 65-130 ms here after the seed's
`VACUUM (ANALYZE)` (JIT compiling). The volume is an estimate (#1930 names "a few dozen" released subscriptions in
production)."""

from __future__ import annotations

import json
import logging
import re
import secrets
import sys
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents import review_child
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.db.pool import transaction
from agent_hub.http import pipeline, timing
from agent_hub.orgs import logs
from agent_hub.scheduler import settings
from agent_hub.sessions import review2
from agent_hub.subscriptions import verdict
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _settings
from tests.platform.hub.models.test_pinned import _desk, _obeying
from tests.platform.hub.orgs.support import REGISTERED, insert_identity
from tests.platform.hub.quiet import quiet
from tests.platform.hub.usage.support import window

pytestmark = [pytest.mark.timing, pytest.mark.timeout(1200)]

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
CANDIDATES = 1_000
TRIES = 20
BEFORE_JOB = 3
"""Requests per route right after a restart before the job has run (reported, not bounded: violations V7 and V33)."""
SEEDED = ("hub.credential", "hub.subscription_use", "hub.subscription_quota", "hub.scope_epoch", "hub.org_member")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
HUB_LINE = re.compile(r"hub\.request method=POST route=(\S+) kind=\w+ status=(\d+) ms=([0-9.]+)")
"""The hub's line of one request (`agent_hub.http.timing.RequestClock`)."""
ROOM = {**CAPACITY, "vm_memory_budget_mib": 1_048_576, "vm_slots_total": 512, "vm_slots_free": 512}
"""Room for every session the series place on the scene's device."""
KEPT: tuple[dict[Any, Any], ...] = (review_child._PREFERRED, review2._DECIDED, pipeline._QUERY_NAMES)
"""Further results the hub keeps per process and a restart starts without (`_restart`)."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _owners(keys: Keys, count: int) -> list[str]:
    """The scene's reader and `count - 1` further members of the organization, each registered, consenting and with
    access to the workgroup of the scene's device, so the device opens their records (`eligible_owners`)."""
    found = [keys.bill.scene.reader.id]
    [(wg,)] = keys.rows(
        "SELECT d.wg_id::text FROM hub.wg_device d JOIN hub.wg w ON w.id = d.wg_id WHERE d.device_id = %s"
        " AND w.org_id = %s AND d.unassigned_seq IS NULL ORDER BY d.wg_id LIMIT 1",
        keys.device.id,
        keys.org,
    )
    for _ in range(count - 1):
        user = str(uuid7())
        insert_identity(keys.hub.pool, user, Identity.generate(), keys.hub.clock())
        keys.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, consented)"
            " VALUES (%s, %s, 'user', 'member', 0, true)",
            keys.org,
            user,
        )
        keys.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, user
        )
        found.append(user)
    return found


Rows = tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], list[tuple[Any, ...]]]


def _rows(keys: Keys, owners: list[str]) -> Rows:
    """`CANDIDATES` further subscriptions of `owners` in turn, released for the organization, sealed and signed as the
    credential routes store them, each read with its own 5-hour window and week that reset later."""
    now = keys.hub.clock()
    stored, uses, readings = [], [], []
    for number in range(CANDIDATES):
        owner, record = owners[number % len(owners)], uuid7()
        fields = credential_format.new_header(
            id=record, owner=owner, kind="claude_subscription", version=1, epoch=1, author=owner, ts=format_time(T0)
        )
        sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", REGISTERED[owner].sig)
        header = canonical(sealed["header"]).decode("ascii")
        ct, sig = b64u_decode(str(sealed["ct"])), b64u_decode(str(sealed["sig"]))
        stored.append((record, owner, header, ct, sig, now, now))
        uses.append((record, owner, json.dumps([keys.org]), T0))
        windows = [
            window("five_hour", float(number % 90), format_time(now + timedelta(hours=3, seconds=number))),
            window("seven_day", 10.0, format_time(now + timedelta(days=3, seconds=number))),
        ]
        fetched = now - timedelta(seconds=number + 1, milliseconds=number % 1000)
        readings.append((record, owner, json.dumps(windows), fetched, keys.device.id))
    return stored, uses, readings


@pytest.fixture(params=[1, 10], ids=["one owner", "ten owners"])
def estate(request: pytest.FixtureRequest, keys: Keys, migrated_db: HubDatabase) -> None:
    """The volume (module docstring) with the candidates of one or of ten owners, loaded as the fixture's setup
    (`statement_budget.fixture_setup`)."""
    with statement_budget.fixture_setup("estate"):
        _settings(keys, "subscription")
        owners = _owners(keys, request.param)
        stored, uses, readings = _rows(keys, owners)
        with keys.hub.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
                " ON CONFLICT DO NOTHING",
                [(owner, T0) for owner in owners],
            )
            cursor.executemany(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary)"
                " VALUES (%s, %s, 'claude_subscription', 1, 1, %s, %s, %s, %s, 'user', %s, false)",
                stored,
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, false, %s, %s)",
                uses,
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id) VALUES (%s, %s, %s, false, %s, %s)",
                readings,
            )
            cursor.execute("ANALYZE " + ", ".join(SEEDED))
        _obeying(keys)
        quiet(migrated_db, *SEEDED)


def _restart(keys: Keys) -> None:
    """The process state a restart of the hub starts without, emptied in this test process (a new process per restart
    is not feasible here: the scene's clients, its device and the hub context belong to the fixtures of one process):
    every `functools` cache of the hub's modules (`summary.ms_text`, `summary._kind`, `quotas._reset` among them),
    the verified organization logs (`orgs.logs.ORG_LOGS`), the verified platform states (`orgs.logs.PLATFORM_LOGS`),
    the kept signature checks (`verdict._SIGNED`), the hub's other kept results (`KEPT`) and the shapes the request
    timing has seen; then every connection of the pool is replaced by a new one, without a prepared plan and with cold
    catalog caches. What stays warm: the imported modules, the hub context with its app, routes and configuration and
    the bindings made at its start (which a start makes again before it serves), and the database server's buffers and
    the machine's file cache (the server is not restarted)."""
    for name, module in list(sys.modules.items()):
        if name != "agent_hub" and not name.startswith("agent_hub."):
            continue
        for value in list(vars(module).values()):
            if callable(getattr(value, "cache_clear", None)) and getattr(value, "__module__", None) == name:
                value.cache_clear()
    logs.ORG_LOGS.clear()
    logs.PLATFORM_LOGS.clear()
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    for kept in KEPT:
        kept.clear()
    with timing._SHAPES_LOCK:
        timing._SHAPES.clear()
        timing._COMPOSED.clear()
        timing._COMMAND_SEEN.clear()
    _new_connections(keys)


def _new_connections(keys: Keys) -> None:
    """Every connection of the pool closed and replaced by a new one, as after a restart: a closed connection given
    back is discarded and the pool opens another (psycopg_pool); the requests open what they need beyond it."""
    pool = keys.hub.pool
    held = [pool.getconn() for _ in range(int(pool.get_stats().get("pool_size", 1)))]
    for connection in held:
        connection.close()
        pool.putconn(connection)
    pool.wait()


def _decided(keys: Keys) -> int:
    """How many decisions the log holds that looked at every candidate."""
    return int(
        keys.rows("SELECT count(*) FROM hub.access_decision WHERE jsonb_array_length(candidates) >= %s", CANDIDATES)[0][
            0
        ]
    )


def _timed(
    keys: Keys, call: Callable[[], object], before: Callable[[], object], tries: int, caplog: pytest.LogCaptureFixture
) -> list[tuple[float, float]]:
    """`(hub, client)` seconds of each of `tries` requests: the hub's own measure of the request (module docstring)
    and the client's; `before` runs ahead of each, outside the measure. Each request decided over every candidate."""
    found = []
    for _ in range(tries):
        before()
        decided = _decided(keys)
        caplog.clear()
        started = time.perf_counter()
        call()
        client = time.perf_counter() - started
        lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
        assert len(lines) == 1, [record.getMessage() for record in caplog.records]
        assert _decided(keys) == decided + 1
        found.append((float(lines[0].group(3)) / 1000, client))
    return found


@pytest.mark.usefixtures("estate")
def test_the_requests_that_decide_an_access_answer_within_100_ms_at_a_thousand_candidates(
    keys: Keys, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    desk, ops = _desk(keys), keys.bill.meter.ops
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)
    task, parent = desk.started()
    desk.walk(parent, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[parent] = (task, desk.wg)

    def main_session() -> None:
        assert desk.create(keys.bill.scene.writer).status_code == 200

    def child_session() -> None:
        body = {**ops.request(parent, "subagent.request"), "child_model": "claude-fable-5-2"}
        response = ops.register(body)
        assert response.status_code == 200, response.text

    jobs_ms: list[float] = []

    def restarted() -> None:
        _restart(keys)
        begun = time.perf_counter()
        assert verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key) == CANDIDATES
        jobs_ms.append((time.perf_counter() - begun) * 1000)
        _new_connections(keys)  # the job used the new connections: the request gets new ones again

    routes = (("POST /v1/tasks", main_session), ("POST /v1/device/operations subagent.request", child_session))
    figures: dict[str, list[tuple[float, float]]] = {}
    for name, call in routes:
        figures[f"{name}, warm"] = _timed(keys, call, lambda: None, TRIES, caplog)
        figures[f"{name}, after a restart and the job"] = _timed(keys, call, restarted, TRIES, caplog)
    reported = {
        f"{name}, after a restart before the job": _timed(keys, call, lambda: _restart(keys), BEFORE_JOB, caplog)
        for name, call in routes
    }
    print(
        "".join(
            f"\nE-87 {name}: hub {max(hub for hub, _client in found) * 1000:.1f} ms, client"
            f" {max(client for _hub, client in found) * 1000:.1f} ms (slowest); hub ms"
            f" {[round(hub * 1000, 1) for hub, _client in found]}"
            for name, found in {**figures, **reported}.items()
        )
        + f"\nE-87 job subscriptions.warm_signatures (outside any request): ms {[round(ms, 1) for ms in jobs_ms]}"
    )
    assert all(max(max(item) for item in found) < BOUND for found in figures.values()), figures
