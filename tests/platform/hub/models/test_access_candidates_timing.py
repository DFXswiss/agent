"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6, pull request #1942): the two requests whose session gets
its model access decided over the organization's candidates - the creation of a task with its main session (`POST
/v1/tasks`) and the registration of a child session (`POST /v1/device/operations` with `subagent.request`,
`agent_hub.operations.children.create_child`) - at 1,000 candidates of one organization (further subscriptions released
for it, each with a complete reading, of one owner and of ten owners). The child's access is decided in its request;
since #2763 (ADR-2431 decision 9 as amended) the main session's is decided by the scheduler's worker right after the
answer (`agent_hub.sessions.lifecycle.place`), as a follow-up's that creates one. Each request is timed by the hub
itself as section 2 measures it (`agent_hub.http.timing`, the line `hub.request ... ms=`: from the hand-over of the
request to the last byte of its answer) and by the client, every single request; the client does not wait for the
worker (`tests/platform/hub/scheduler_hold.held`).

What the worker's placement costs at that volume - its statements, how long it holds the global audit lock and when the
device is told its session - is measured by
`test_the_placement_after_the_answer_at_a_thousand_candidates` for both calls that create a main session, warm and right
after a restart.

Three series per request (`STATES`): warm; right after a restart whose job `subscriptions.warm_signatures` has run
(the hub's process caches emptied and the pool's connections replaced by new ones, `_restart`, then the job); and
right after such a restart before the job has run, when the decision checks every signature in the request
(`BEFORE_JOB` requests). Every statement stays within the budget (`statement_budget`).

**The verdict.** A request of a call and state that `KNOWN_OVER` does not list fails the test when the hub or the
client measures it at the maximum or more (`BOUND`): strict, every single request, no retry, no percentile. A
listed call and state is a known violation: it is measured in every run like the others, its figures and its count over
the bound are printed (`E-87 known violation ...`), and it decides no verdict. With the prepared candidate lists of
#1963 (ADR-1963) the decision reads no signature and verifies no log for a row that holds. The state before the job
`subscriptions.warm_signatures` held on 067193a (0 of 18 in three runs of both items, slowest 90.1 ms), but on d8db758
every `POST /v1/tasks` of that state was over the bound again (6 of 6, 109.4 to 120.0 ms by the hub, against 228.1 to
234.8 ms on develop 4be2ae3 in turn on the same VM), so its row is listed again. Single requests warm and after a
restart were still over the bound (the inventory entries hold the figures), so the rows list both calls in those two
states: `POST /v1/tasks` as V7 and `POST /v1/device/operations` (`subagent.request`) as V33 of
`docs/platform/hub-call-inventory.md`, with the `COMMIT` of the decision as statement A12 there (the statement budget
still judges it).

These rows repair nothing: they record an open priority 1 defect, not solved, listed by the owner's
decisions on #1942 (option D of 2026-12-21; of 2026-12-22: "the overruns the owner accepted with option D are listed
as measured, recorded known violations and stay an open priority 1 defect with its own follow-up; never call them
solved and raise no limit"). Its follow-up is #1963 (option C: the candidate lists prepared in the background,
ADR-1191 section 4), which repairs them partially.
Each row names the inventory entry of its call and evidence of a run that
showed the call over 100 ms in that state (`<date>, <head>, <k> of <n> <state> ...`), and that entry's text holds the
evidence word for word: `tests/platform/test_access_candidates_known_over.py` (a light consistency test) fails on a
row without it, and this test runs the same check on its rows as the process holds them (`known_rows_hold`). Removing
a row is a person's change after a re-measurement; adding one needs its entry and evidence in the inventory first.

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
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents import review_child
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.db.pool import configure_warm, transaction
from agent_hub.http import maximum, pipeline, timing
from agent_hub.models import jobs
from agent_hub.orgs import logs
from agent_hub.scheduler import settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import review2
from agent_hub.subscriptions import verdict
from tests.platform import hub_call_inventory as inventory
from tests.platform import test_access_candidates_known_over as known_check
from tests.platform.hub import scheduler_hold, statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _settings
from tests.platform.hub.models.test_pinned import _desk, _obeying
from tests.platform.hub.orgs.support import REGISTERED, insert_identity
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_placement_after_answer_timing import CREATE, PROMPT, watched
from tests.platform.hub.scheduler.test_placement_routes_timing import _ENDED
from tests.platform.hub.usage.support import window

pytestmark = [pytest.mark.timing, pytest.mark.timeout(1200)]

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
CANDIDATES = 1_000
TRIES = 20
BEFORE_JOB = 3
"""Requests per route right after a restart before the job has run."""
WARM, AFTER_JOB, BEFORE = known_check.STATES
"""The states of the series (module docstring), as the rows of `KNOWN_OVER` and their evidence name them."""
CALLS = {"POST /v1/tasks": "V7", "POST /v1/device/operations": "V33"}
"""The calls this test measures (`METHOD route`, as the route file of that method and route lists it) with the violation
entry `Vn.md` the inventory gives each (`docs/platform/hub-call-inventory/`)."""


@dataclass(frozen=True)
class Known:
    """A known violation of this test (module docstring, "The verdict"): an open priority 1 defect, not solved, whose
    follow-up is #1963."""

    entry: str
    """Its entry in the inventory, the same as its call's in `CALLS`."""
    evidence: str
    """A run that showed the call over 100 ms in the row's state: `<date>, <head>, <k> of <n> <state> ...`, word for
    word in the text of the entry."""


KNOWN_OVER: dict[tuple[str, str], Known] = {
    ("POST /v1/tasks", "warm"): Known(
        "V7",
        "2026-12-22, 067193a, 3 of 120 warm (the hub or the client at 100 ms or more, three runs of both items;"
        " slowest 153.7 ms)",
    ),
    ("POST /v1/tasks", "after a restart and the job"): Known(
        "V7",
        "2026-12-22, 067193a, 4 of 120 after a restart and the job (the hub or the client at 100 ms or more, three"
        " runs of both items; slowest 162.9 ms)",
    ),
    ("POST /v1/tasks", "after a restart before the job"): Known(
        "V7",
        "2026-12-24, d8db758, 6 of 6 after a restart before the job (the hub or the client at 100 ms or more, one run"
        " of both items; slowest 124.1 ms)",
    ),
    ("POST /v1/device/operations", "warm"): Known(
        "V33",
        "2026-12-22, 067193a, 2 of 120 warm (the hub or the client at 100 ms or more, three runs of both items;"
        " slowest 138.4 ms)",
    ),
    ("POST /v1/device/operations", "after a restart and the job"): Known(
        "V33",
        "2026-12-22, 067193a, 1 of 120 after a restart and the job (the hub or the client at 100 ms or more, three"
        " runs of both items; slowest 108.2 ms)",
    ),
}
"""The calls and states of this test measured over 100 ms at 1,000 candidates, by the owner's decisions on #1942 of
2026-12-21 and 2026-12-22 (module docstring): an open priority 1 defect, not solved; its follow-up is #1963 (option C).
Checked by `tests/platform/test_access_candidates_known_over.py`."""
SEEDED = ("hub.credential", "hub.subscription_use", "hub.subscription_quota", "hub.scope_epoch", "hub.org_member")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
HUB_LINE = re.compile(r"hub\.request method=POST route=(\S+) kind=\w+ status=(\d+) ms=([0-9.]+)")
"""The hub's line of one request (`agent_hub.http.timing.RequestClock`)."""
ROOM = {
    **CAPACITY,
    "vm_memory_budget_mib": 1_048_576,
    "memory_free_mib": 1_048_576,
}
"""Room for every session the series place on the scene's device; without free RAM for its VM a child waits, with the
hub switch `child_anywhere` on, and its request decides no access."""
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
    timing has seen; then every connection of the pool is replaced by a new one, warmed as the served hub warms its
    own, with the registration's reads prepared and no other plan (`_new_connections`). What stays warm: the
    imported modules, the hub context with its app, routes and configuration and the bindings made at its start (which
    a start makes again before it serves), and the database server's buffers and the machine's file cache (the server
    is not restarted)."""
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
    back is discarded and the pool opens another (psycopg_pool). Each new one is warmed before it is lent, as the
    served hub warms every connection of its lanes before it serves (`open_served_pool`, `configure_warm`; the pool of
    the scene opens them cold): the catalog caches know the tables of `hub`, and of all statements only the
    registration's reads are prepared (`agent_hub.operations.rehearsal`)."""
    pool = keys.hub.pool
    held = [pool.getconn() for _ in range(int(pool.get_stats().get("pool_size", 1)))]
    for connection in held:
        connection.close()
        pool.putconn(connection)
    pool.wait()
    opened = [pool.getconn() for _ in held]
    for connection in opened:
        configure_warm(connection)
    for connection in opened:
        pool.putconn(connection)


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
    and the client's; `before` runs ahead of each, outside the measure. The placements a request leaves for the
    scheduler's worker (ADR-2431) are no part of its answer: the worker is held until the client has the answer
    (`scheduler_hold.held`; otherwise the test client waits for the placement inside the call) and is done before the
    next one. Each request decided over every candidate."""
    found = []
    for _ in range(tries):
        scheduler_signals.wait()
        before()
        decided = _decided(keys)
        caplog.clear()
        with scheduler_hold.held():
            started = time.perf_counter()
            call()
            client = time.perf_counter() - started
        lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
        assert len(lines) == 1, [record.getMessage() for record in caplog.records]
        assert _decided(keys) == decided + 1
        found.append((float(lines[0].group(3)) / 1000, client))
    return found


def known_rows_hold() -> None:
    """The rows of `KNOWN_OVER` as this process holds them pass the light check's row check (`row_problems` of
    `tests/platform/test_access_candidates_known_over.py`): a row added or changed at run time cannot decide what the
    verdict leaves out."""
    listed = inventory.load()
    problems = [
        problem
        for key, row in KNOWN_OVER.items()
        for problem in known_check.row_problems(key, row.entry, row.evidence, CALLS, listed)
    ]
    assert problems == [], f"rows of KNOWN_OVER that stand for no known violation: {problems}"


def over(found: list[tuple[float, float]]) -> int:
    """How many requests the hub or the client measured at `BOUND` or more."""
    return sum(1 for item in found if max(item) >= BOUND)


def verdict_of(figures: dict[tuple[str, str], list[tuple[float, float]]]) -> tuple[list[str], list[str]]:
    """The report lines of the listed calls and states, and the unlisted ones with a request at the bound or more
    (module docstring, "The verdict")."""
    lines, broken = [], []
    for (call, state), found in figures.items():
        count, slowest = over(found), max(max(item) for item in found) * 1000
        row = KNOWN_OVER.get((call, state))
        if row is None:
            if count:
                broken.append(
                    f"{call}, {state}: {count} of {len(found)} at the maximum or more, slowest {slowest:.1f} ms"
                )
            continue
        lines.append(
            f"E-87 known violation {row.entry} (open priority 1 defect, not solved; follow-up #1963) {call}, {state}:"
            f" {count} of {len(found)} at the maximum or more in this run, slowest {slowest:.1f} ms"
        )
    return lines, broken


@pytest.mark.usefixtures("estate")
def test_the_requests_that_decide_an_access_answer_within_the_maximum_at_a_thousand_candidates(
    keys: Keys, caplog: pytest.LogCaptureFixture
) -> None:
    known_rows_hold()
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

    routes = (("POST /v1/tasks", main_session), ("POST /v1/device/operations", child_session))
    assert {name for name, _call in routes} == set(CALLS)
    figures: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for name, call in routes:
        figures[(name, WARM)] = _timed(keys, call, lambda: None, TRIES, caplog)
        figures[(name, AFTER_JOB)] = _timed(keys, call, restarted, TRIES, caplog)
    for name, call in routes:
        figures[(name, BEFORE)] = _timed(keys, call, lambda: _restart(keys), BEFORE_JOB, caplog)
    known, broken = verdict_of(figures)
    print(
        "".join(
            f"\nE-87 {name}{' (subagent.request)' if name == 'POST /v1/device/operations' else ''}, {state}: hub"
            f" {max(hub for hub, _client in found) * 1000:.1f} ms, client"
            f" {max(client for _hub, client in found) * 1000:.1f} ms (slowest); hub ms"
            f" {[round(hub * 1000, 1) for hub, _client in found]}"
            for (name, state), found in figures.items()
        )
        + f"\nE-87 job subscriptions.warm_signatures (outside any request): ms {[round(ms, 1) for ms in jobs_ms]}"
        + "".join(f"\n{line}" for line in known)
    )
    known_rows_hold()  # again right before the verdict: the rows that decide what it leaves out, as held now
    assert broken == [], f"at the maximum or more and not in KNOWN_OVER: {broken}"


@pytest.mark.usefixtures("estate")
def test_the_placement_after_the_answer_at_a_thousand_candidates(
    keys: Keys, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /v1/tasks` and a follow-up that creates a main session: the worker decides each new session over every
    candidate after the answer. Three states, 20 calls per route each: warm; right after a restart whose two jobs of a
    start have run (every signature checked and the candidate lists prepared, both `at_start`), as a started hub serves
    its first request; and right after a restart without them, with the lists stored before it. `Watched` prints, for
    each call, the request at the hub, the statements of the route and of the worker, each hold of the global audit lock
    and the time until the device is told. No request and no hold reaches `BOUND` in any state: every other writer waits
    for that lock in one statement, which would last as long. No row of `KNOWN_OVER` covers a figure of this test."""
    desk = _desk(keys)
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)

    def started_jobs() -> None:
        assert verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key) == CANDIDATES
        jobs.candidate_rows_pass(keys.hub)

    def cold() -> None:
        _restart(keys)
        settings.bind(keys.hub.config)  # as a start does before it serves

    def restarted() -> None:
        cold()
        started_jobs()
        _new_connections(keys)  # the jobs used the new connections: the call gets new ones again

    started_jobs()
    quiet(migrated_db, "hub.access_candidate", "hub.access_candidate_list")
    writer = keys.bill.scene.writer
    tasks: list[str] = []

    def created() -> str:
        response = desk.create(writer)
        assert response.status_code == 200, response.text
        tasks.append(str(response.json()["task"]["task_id"]))
        return str(response.json()["session"]["session_id"])

    def followed() -> str:
        response = desk.prompt(writer, tasks.pop(0))
        assert response.status_code == 200, response.text
        return str(response.json()["session_id"])

    states: tuple[tuple[str, Callable[[], None]], ...] = (
        (WARM, lambda: None),
        (AFTER_JOB, restarted),
        (BEFORE, cold),
    )
    decided = _decided(keys)
    with watched(keys.hub.app, monkeypatch) as placements:
        for state, ahead in states:
            placements.measured(f"{CREATE} (1,000 candidates, {state})", CREATE, created, ahead)
            for task in tasks:
                keys.execute(_ENDED, keys.hub.clock(), task)
            placements.measured(f"{PROMPT} (new main session, 1,000 candidates, {state})", PROMPT, followed, ahead)
    calls = 2 * TRIES * len(states)
    assert _decided(keys) == decided + calls, "the worker decided each new main session over every candidate"
    assert placements.over(BOUND) == {}
