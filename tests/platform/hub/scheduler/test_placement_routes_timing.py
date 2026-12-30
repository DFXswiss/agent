"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6): the two calls that place a new main session in the
request - `POST /v1/tasks` and `POST /v1/tasks/{task}/prompts` when it creates a main session ([V6] of
`docs/platform/hub-call-inventory.md`) - at a volume like production's, so a change of the placement
(`agent_hub.scheduler.load.decide`) can be measured before and after (task 01a29cae, Review 1 of #1992 at 7b2fefb2).

The estate: the one of `test_runner_version_timing.py` (`DEVICES` online devices assigned to the workgroup, 100,000
tasks, 500,000 ended and 20,000 resting main sessions), and the writer's own subscription and API key with
`OWN_LIMITS` refused orders of them over a week and `REFUSALS` refusals of their fetches over the last two hours by
`REFUSING` devices (the rows the subscription reach of the placement reads, `agent_hub.scheduler.reach`). The writer's
own subscription of the second program, a primary and `FURTHER` further ones of the organization, whose key every
device holds, and as many refusals of them stand beside them, and both routes are measured for a task of each program.

Measured at the hub as ADR-1191 section 2 says (`HubTime`), `TRIES` calls each: `POST /v1/tasks` (a new task and its
main session, placed by the scheduler's worker right after the answer since ADR-2431 decision 9 as amended, #2763),
then for each of those tasks, its main session ended, a follow-up `POST /v1/tasks/{task}/prompts` (a new main session,
placed after the answer as well). Printed per call; the test fails on a
call over 100 ms, the first call of each route included (the slowest: it meets the caches the seed and `quiet` left
cold, V7 of `docs/platform/hub-call-inventory/V7.md`).

Counted as well, independent of the machine: each call's placement reads the disk reservations of the candidates once
(`diskroom.RESERVED_SQL`, after the placement lock in `load.refreshed`), on the worker (`WORKER`); the placement read
them twice before V7's repair, the first time for nothing. The figures before and after the placement left the request
are measured by `test_placement_after_answer_timing.py`.

The hub's pool is the served hub's (`served_pool`: `open_served_pool` where the code has it, else `open_pool` with the
general lane as `agent_hub.app` opened it before), so the browser's calls borrow from the general lane as in
production. After the two routes, `POST /v1/tasks` is measured again `RESTARTS` times, each the first call after a
restart (`_restart`, after `test_access_candidates_timing._restart`): the process's caches and kept results that
`_restart` names emptied (not the further kept results `test_access_candidates_timing.KEPT` names) and every
connection of the general lane - the only lane the measured route borrows from - replaced by a new one, opened by the
pool as the served hub opens its connections; the device lane keeps its connection.

The test marked `timing` holds the bound. The test of every run (ADR-3753) makes the same calls for a task of each
program on the scene's two devices and judges no time: every session is placed with one read of the reservations."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as pool_module
from agent_hub.device.features import AGENT_CODEX, PROGRAM_RECORDS
from agent_hub.http import maximum, timing
from agent_hub.orgs import logs
from agent_hub.scheduler import diskroom
from agent_hub.subscriptions import verdict
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler import test_runner_version_timing as estate
from tests.platform.hub.scheduler.test_reach import FIRST, SECOND, by_default, crossing
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, TRIES, V7, HubTime, _at_hub, _estate, _ok
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request within the maximum, each single one."""
STATEMENTS = 25
"""The statements printed behind the two calls, those with the most time in all first."""
OWN_LIMITS = 5_000
REFUSING = 10
FURTHER = 200
"""The further records of the second program's subscription the organization holds."""
REFUSALS = REFUSING * 12 * 120
"""The refusals of the own records by `REFUSING` devices at the incident's rate (12 a minute each) over two hours."""
_OWN = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
  is_primary, owner_kind)
SELECT {V7}, o, k, 1, 1, '{{}}', '\\x00', decode(repeat('00', 64), 'hex'), %(now)s - interval '1 day',
  %(now)s - interval '1 day', n = 0, CASE WHEN o = %(org)s THEN 'org' ELSE 'user' END
FROM (VALUES (%(owner)s::uuid, 'claude_subscription', 0), (%(owner)s, 'anthropic_api_key', 0),
  (%(owner)s, 'openai_subscription', 0), (%(org)s, 'openai_subscription', %(further)s)) x(o, k, most),
  generate_series(0, x.most) n
ON CONFLICT DO NOTHING
"""
_ACCESS = (
    "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %(org)s, 1, %(now)s)"
    " ON CONFLICT DO NOTHING",
    "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
    " SELECT 'cred', %(org)s, 1, w.device_id, '\\x00', %(admin)s, decode(repeat('00', 64), 'hex'), %(now)s"
    " FROM hub.wg_device w WHERE w.wg_id = %(wg)s AND w.unassigned_seq IS NULL ON CONFLICT DO NOTHING",
    "UPDATE hub.device SET features = features || %(features)s::text[]"
    " WHERE id IN (SELECT device_id FROM hub.wg_device WHERE wg_id = %(wg)s AND unassigned_seq IS NULL)",
)
"""Every candidate holds the organization's credential key, runs the second program and opens its further records."""
_LIMITS = f"""
WITH d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id, created_at)
SELECT {V7}, (ARRAY['own:', 'apikey:', 'own:openai:'])[1 + i %% 3] || %(owner)s, 'runner_refused', 'unreadable',
  %(now)s - make_interval(secs => i * 120), %(now)s - make_interval(secs => i * 120) + interval '5 minutes', %(org)s,
  {V7}, d.a[1 + i %% cardinality(d.a)], %(now)s
FROM d, generate_series(1, %(count)s) i
"""
_REFUSALS = """
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM (SELECT id FROM hub.device ORDER BY id LIMIT %(devices)s) x)
INSERT INTO hub.audit (seq, at, actor_kind, actor_id, device_id, action, result, target_kind, target_id, detail,
  prev_hash, hash)
SELECT %(head)s + i,
  date_trunc('milliseconds', %(at)s - make_interval(secs => %(count)s - i) * 7200 / %(count)s), 'device',
  d.a[1 + i %% cardinality(d.a)], d.a[1 + i %% cardinality(d.a)], 'runner.inbound_rejected', 'rejected', 'credential',
  CASE WHEN i %% 4 = 3 THEN %(org)s ELSE %(owner)s END || (ARRAY[':claude_subscription', ':anthropic_api_key',
    ':openai_subscription', ':openai_subscription'])[1 + i %% 4],
  '{"source": "credential", "code": "wrap_unauthorized"}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM d, generate_series(1, %(count)s) i
"""
_ENDED = "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = %s AND state <> 'stopped'"
CREATE = "POST /v1/tasks"
PROMPT = "POST /v1/tasks/{task}/prompts"
"""The owners of the two routes' statements in the hub's own timing (`agent_hub.http.timing.Owner.name`)."""
WORKER = "signal scheduler"
"""The owner of the statements of the scheduler's worker, which places the main session of both routes right after
their answer (ADR-2431 decision 9 as amended); the test client waits for it after each call
(`tests/platform/hub/conftest.placed_after_the_answer`), so each call's placement is counted before the next call."""


RESTARTS = 5
"""How many times `POST /v1/tasks` is measured as the first call after a restart."""


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[ConnectionPool[psycopg.Connection[Any]]]:
    """The served hub's pool for this module's hub (it replaces the fixture of `tests/platform/hub/conftest.py`)."""
    dsn = parse_connection_string(migrated_db.writer_url)
    served = getattr(pool_module, "open_served_pool", None)
    pool = served(dsn) if served is not None else pool_module.open_pool(dsn, general_size=pool_module.GENERAL_POOL_MAX)
    try:
        yield pool
    finally:
        pool.close()


def _restart(pool: ConnectionPool[psycopg.Connection[Any]]) -> None:
    """What a restart of the hub starts without, emptied in this process (a new process is not feasible here: the
    scene's clients and the hub context belong to the fixtures of one process): every `functools` cache of the hub's
    modules, the verified organization logs and platform states, the kept signature checks and the shapes the request
    timing has seen (not the further kept results `test_access_candidates_timing.KEPT` names); then every connection of
    the general lane closed and given back, so the pool opens new ones - without a prepared plan and with fresh
    backends, configured as the pool configures every new connection - and waits until the lane holds as many as
    before. The loop also asks the device lane, but this thread borrows from the general lane there too, so the device
    lane keeps its connection; the measured route borrows only from the general lane. What stays warm: the imported
    modules, the hub context with its app and routes, the device lane's connection, and the database server's buffers
    and the machine's file cache."""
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
    with timing._SHAPES_LOCK:
        timing._SHAPES.clear()
        timing._COMPOSED.clear()
        timing._COMMAND_SEEN.clear()
    general = getattr(pool, "general", None)
    for lane in [pool] if general is None else [pool, general]:
        size = int(lane.get_stats().get("pool_size", 1))
        held = [lane.getconn() for _ in range(size)]
        for connection in held:
            connection.close()
            lane.putconn(connection)
        lane.wait()
        for _ in range(600):  # the lane opens the replacements beyond its minimum in its workers
            if int(lane.get_stats().get("pool_size", 0)) >= size and lane.get_stats().get("pool_available") == size:
                break
            time.sleep(0.05)


def _at_hub_once(hub_time: HubTime, call: Callable[[], object]) -> tuple[float, float]:
    """The duration at the hub of one call that makes one HTTP request (held to the bound), and at the client."""
    before = len(hub_time.seconds)
    started = time.perf_counter()
    call()
    client = time.perf_counter() - started
    assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
    return hub_time.seconds[-1], client


def _reservation_reads(owner: str) -> int:
    """How many times the hub's statements of `owner` read the disk reservations so far (`diskroom.RESERVED_SQL`)."""
    shape = timing.shape_of(diskroom.RESERVED_SQL)
    return sum(
        item.count
        for item in timing.TIMINGS.snapshot().statements
        if item.owner == owner and item.shape.digest == shape.digest
    )


def _seed(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The writer's own records and their refusals (module docstring), through the test's own owner connection."""
    now = desk.hub.clock()
    values: dict[str, Any] = {"now": now, "owner": desk.scene.writer.id, "org": desk.org}
    access = {"org": desk.org, "wg": desk.wg, "now": now, "admin": desk.scene.admin.id}
    with owner.transaction():
        owner.execute(_OWN, {**values, "further": FURTHER})
        for statement in _ACCESS:
            owner.execute(statement, {**access, "features": [AGENT_CODEX, PROGRAM_RECORDS]})
        owner.execute(_LIMITS, {**values, "count": OWN_LIMITS})
        found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert found is not None
        head = {"head": int(found[0]), "hash": str(found[1]), "at": max(found[2], now)}
        owner.execute(_REFUSALS, {**values, **head, "count": 2 * REFUSALS, "devices": REFUSING})
        owner.execute("ANALYZE hub.credential, hub.access_limit, hub.audit")


def _measured(desk: Desk, hub_time: HubTime) -> dict[str, list[float]]:
    """The two routes for new tasks of the workgroup's default program, then the first after each restart; every main
    session is placed after its answer, with one read of the disk reservations per placement."""
    hub, writer = desk.hub, desk.scene.writer
    tasks: list[str] = []
    # the disk reservation reads of each single call's placement, which ended before the call returned (`WORKER`)
    reads: dict[str, list[int]] = {CREATE: [], PROMPT: []}

    def created() -> None:
        before = _reservation_reads(WORKER)
        response = desk.create(writer)
        _ok(response)
        reads[CREATE].append(_reservation_reads(WORKER) - before)
        tasks.append(response.json()["task"]["task_id"])

    figures: dict[str, list[float]] = {}
    figures["POST /v1/tasks"], _client = _at_hub(hub_time, created)
    placed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND device_id IS NOT NULL", tasks
    )
    assert placed[0][0] == TRIES, "every new task's main session is placed after the answer"
    for task in tasks:
        desk.execute(_ENDED, hub.clock(), task)
    remaining = iter(tasks)

    def prompted() -> None:
        before = _reservation_reads(WORKER)
        _ok(desk.prompt(writer, next(remaining)))
        reads[PROMPT].append(_reservation_reads(WORKER) - before)

    figures["POST /v1/tasks/{task}/prompts (new main session)"], _client = _at_hub(hub_time, prompted)
    created_again = desk.rows(
        "SELECT count(DISTINCT task_id) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND state <> 'stopped'"
        " AND device_id IS NOT NULL",
        tasks,
    )
    assert created_again[0][0] == TRIES, "every follow-up created a main session, placed after the answer"
    print(f"E-87 disk reservation reads of each of {TRIES} calls: {reads}")
    # one read of the disk reservations per placement, after its lock (V7), on the scheduler's worker after each answer
    # (ADR-2431 decision 9 as amended): the read before it was replaced unread; judged for each call, since the sum of
    # one call without a read and one with two would be right
    assert reads == {CREATE: [1] * TRIES, PROMPT: [1] * TRIES}, reads
    after_restart: list[float] = []
    for _ in range(RESTARTS):
        _restart(hub.pool)
        first, _first_client = _at_hub_once(hub_time, created)
        after_restart.append(first)
    figures["POST /v1/tasks (first call after a restart)"] = after_restart
    return figures


def test_each_placement_after_an_answer_reads_the_disk_reservations_once(
    world: World,
    *,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    module = sys.modules[__name__]
    for name, small in {"TRIES": 2, "RESTARTS": 0, "OWN_LIMITS": 30, "REFUSALS": 30, "FURTHER": 3}.items():
        monkeypatch.setattr(module, name, small)
    monkeypatch.setattr(estate, "TRIES", 2)  # the calls of `_at_hub`
    desk = Desk(org_device_scene(world))
    for device in (desk.scene.device, desk.scene.other_device):
        desk.online(device)
    _seed(desk, owner)
    crossing(desk)
    central_images.seed(migrated_db)
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    for walk in (FIRST, SECOND):
        by_default(desk, walk)
        _measured(desk, hub_time)
    central_images.check()


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_calls_that_place_a_main_session_answer_within_the_maximum_at_production_volume(
    world: World,
    *,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    _estate(desk, owner)
    _seed(desk, owner)
    crossing(desk)  # the owner's own subscription bars nothing, so every record is read
    quiet(migrated_db, *SEEDED, "hub.credential", "hub.access_limit", "hub.audit")
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    figures: dict[str, list[float]] = {}
    for name, walk in (("first program", FIRST), ("second program", SECOND)):
        by_default(desk, walk)
        figures.update({f"{route} ({name})": found for route, found in _measured(desk, hub_time).items()})
    print(
        "\n".join(
            f"E-87 {name}: {max(values) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in values]}"
            for name, values in figures.items()
        )
    )
    # the statements behind the two calls with the most time, from the hub's own timing (`agent_hub.http.timing`)
    shown = sorted(
        (item for item in timing.TIMINGS.snapshot().statements if "/v1/tasks" in item.owner),
        key=lambda item: -item.seconds,
    )
    for item in shown[:STATEMENTS]:
        print(
            f"E-87 statement {item.owner}: {item.count} runs, {item.seconds * 1000:.1f} ms in all, slowest"
            f" {item.largest * 1000:.1f} ms: {item.shape.digest} {item.shape.text[:100]}"
        )
    over = {name: max(values) for name, values in figures.items() if max(values) > BOUND}
    assert not over, over
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none
