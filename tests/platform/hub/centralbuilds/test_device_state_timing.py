"""E-87 / ADR-1191 for `GET /v1/device/state` with the fields of the central image builds (ADR-538 section 4c,
`agent_hub.central.device_state`: `central.builds` and `central_builds`). The device state is violation V1 of the hub
call inventory, so the change must not make it slower: the same estate is measured on this branch and, with
`E87_BASE=1`, on a hub from before it (develop at the branch's base; the parts the change adds are left out there).

The estate: `AUDIT_ROWS` audit rows; on this branch also `RULES` build rules (through the seams) with `BUILDS`
builds of `ROWS` rows each, a build of each rule running at the executor and placed on the runner device, so both
lists are long. Measured, each single request at the hub as ADR-1191 section 2 says (`HubTime`), `RUNS` warm requests
each: the state of a central executor that announced `central.builds`, of a runner device that announced
`ci.central_build` and of a workgroup's device that announced neither. That last one runs `RESTING` `suspended` children
with sessions below them elsewhere, beside the ended jobs the hub keeps (`_resting`, ADR-093 addendum PR-5608): its
answer is the last one of the test, so the one `scripts/measure_response_time.py` enters. The figures and the number of
SQL statements of one request of each device are printed (`pytest -s`) for the comparison with the base.
The device state is held to no bound here: it is violation V1,
near or over the maximum on a hub from before the change as well, and its repair is a pull
request of its own (ADR-1191 section 6, as `tests/platform/hub/scheduler/test_runner_version_timing.py` records it);
the change must only not make it slower.

Before the first timed request the seeded tables are vacuumed and analyzed and the server is quieted
(`tests.platform.hub.quiet`, ADR-1191 section 2). Marked `timing` like the other volume tests of the hub: it runs
without the coverage tracer.
"""

from __future__ import annotations

import os
import statistics
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.central.test_central import certificate, features, post
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet

BASE = os.environ.get("E87_BASE") == "1"
RULES = int(os.environ.get("E87_RULES", "200"))
"""Production builds a handful of rules, each with at most one running build; 200 is the volume of V18 of the hub call
inventory, as `test_routes_timing` and `test_loop_timing` seed it (`E87_RULES` measures another number)."""
BUILDS, ROWS = 50, 6
AUDIT_ROWS = 1_000_000
RUNS = 50
BOUND_S = maximum.DEFAULT_SECONDS
PATH = "/v1/device/state"
SEED_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'user', 'read.org.audit', 'ok', NULL, '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""
UUID7 = "(substr(md5({0}), 1, 12) || '7' || substr(md5({0}), 14, 3) || '8' || substr(md5({0}), 18, 15))::uuid"
SEED_BUILDS = f"""
INSERT INTO hub.central_build (id, seq, rule_id, version, label, image, head, state, reason, executor_id, device_id,
  placements, retries, size, sha256, at)
SELECT {UUID7.format("'build-' || r || '-' || b")}, s, {UUID7.format("'rule-' || r")}, 1, 'seeded-' || r,
  'example-org/image-' || r, md5('head-' || b) || substr(md5('x' || b), 1, 8),
  CASE WHEN b < %(builds)s THEN 'published' WHEN r %% 2 = 0 THEN 'judge' ELSE 'building' END, NULL,
  %(executor)s, CASE WHEN b = %(builds)s AND r %% 2 = 1 THEN %(device)s::uuid END,
  CASE WHEN b = %(builds)s AND r %% 2 = 1 THEN 1 ELSE 0 END, 0, NULL, NULL, now() - make_interval(secs => b * 10 + s)
FROM generate_series(1, %(rules)s) r CROSS JOIN generate_series(1, %(builds)s) b
  CROSS JOIN generate_series(1, %(rows)s) s
"""
RULE_IDS = "SELECT DISTINCT rule_id FROM hub.central_build WHERE label LIKE 'seeded-%%'"
FIXED_TASK = "01a27e33-0000-7000-8000-0000000000e2"
FIXED_SESSIONS = 2000
"""The main sessions of the rules' fixed task (a long-lived fixed task restarts its main session often); the hub names
the newest in every order of a runner device (`store.with_owners`)."""
SEED_FIXED_TASK = """
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
VALUES (%(task)s, %(task)s, %(task)s, %(task)s, 'idle', now(), now(), now())
"""
SEED_FIXED_SESSIONS = f"""
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state, created_at)
SELECT {UUID7.format("'fixed-session-' || i")}, %(task)s, %(task)s, %(task)s, %(task)s, NULL, NULL, 0, 'stopped',
  now() - make_interval(secs => i)
FROM generate_series(1, %(sessions)s) i
"""
RESTING, JOBS = 40, 50
"""`suspended` children the plain device runs, and the ended jobs of each of the `FIXED_SESSIONS` (`_resting`)."""
SEED_RESTING_TASKS = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {UUID7.format("'resting-task-' || r")}, %(org)s, %(wg)s, %(owner)s, 'idle', now(), now(), now()
FROM generate_series(1, %(resting)s) r
"""
SEED_RESTING = f"""
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state, created_at)
SELECT {UUID7.format("'resting-' || r || '-' || d")}, {UUID7.format("'resting-task-' || r")}, %(org)s, %(wg)s,
  %(owner)s, CASE WHEN d = 1 THEN %(device)s::uuid END,
  CASE WHEN d > 0 THEN {UUID7.format("'resting-' || r || '-' || (d - 1)")} END, d, 'suspended', now()
FROM generate_series(1, %(resting)s) r CROSS JOIN generate_series(0, 3) d
"""
SEED_ENDED_JOBS = f"""
INSERT INTO hub.child_jobs (id, session_id, reported_at, ended_at)
SELECT {UUID7.format("'ended-job-' || i || '-' || j")}, {UUID7.format("'fixed-session-' || i")},
  now() - make_interval(hours => 2), now() - make_interval(hours => 1)
FROM generate_series(1, %(sessions)s) i CROSS JOIN generate_series(1, %(jobs)s) j
"""
SEED_RUNNING_JOBS = f"""
INSERT INTO hub.child_jobs (id, session_id, reported_at)
SELECT {UUID7.format("'job-' || r")}, {UUID7.format("'resting-' || r || '-3'")}, now()
FROM generate_series(2, %(resting)s, 2) r
"""
STORED = os.environ.get("E87_SEAMS") == "stored"
VERSIONS = 10
CHANNELS = 1000
SEED_RULES = """
INSERT INTO hub.build_rule (id, version, label, removed, rule, created_at, sig, stored_at)
SELECT DISTINCT ON (b.rule_id, v) b.rule_id, v, b.label, false,
  jsonb_build_object('task', %(task)s::text, 'repo', 'example-org/api', 'branch', 'develop',
    'app', 'example-builds', 'registry', 'registry-1.docker.io', 'image', 'example-org/api', 'tag', 'beta', 'cpus', 4,
    'timeout_seconds', 3600, 'max_bytes', 8589934592),
  now(), decode(repeat('ab', 64), 'hex'), now()
FROM hub.central_build b CROSS JOIN generate_series(1, %(versions)s) v WHERE b.label LIKE 'seeded-%%'
"""
SEEDED = (
    "hub.audit",
    "hub.central_build",
    "hub.build_rule",
    "hub.central_channel",
    "hub.session",
    "hub.task",
    "hub.child_jobs",
)
"""The tables the estate seeds, vacuumed and analyzed by the test server's superuser before the first timed request
(`tests.platform.hub.quiet`): the writer pool owns none of them, so an `ANALYZE` of its own is skipped, and autovacuum
would work off the seed during the timed requests."""
SEED_CHANNELS = """
INSERT INTO hub.central_channel (executor_id, url, reported_at)
SELECT %(executor)s, 'https://executor.test:' || (8000 + i), now() FROM generate_series(1, %(count)s) i
"""


class HubTime:
    """ADR-1191 section 2 at the hub, per device of `PATH` (as `test_central_transfers_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: dict[str, list[float]] = defaultdict(list)
        self.current = ""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != PATH:
            await self.app(scope, receive, send)
            return
        begun, name = time.perf_counter(), self.current

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds[name].append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


def _audit(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS})


def _builds(desk: Desk, executor: Actor, runner: Actor, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rules and builds of this branch (module docstring); not on a hub from before it. With `E87_SEAMS=stored`
    the rules are rows of `hub.build_rule` (`VERSIONS` versions each) and the executor's channel `CHANNELS` reported
    addresses, read through the seams as the hub reads them; otherwise the seams are replaced by the same items."""
    from agent_hub.centralbuilds import seams  # noqa: PLC0415 - absent on a hub from before the change

    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        values = {"rules": RULES, "builds": BUILDS, "rows": ROWS, "executor": executor.id, "device": runner.id}
        connection.execute(SEED_BUILDS, values)
        ids = [str(row[0]) for row in connection.execute(RULE_IDS).fetchall()]
        connection.execute(SEED_FIXED_TASK, {"task": FIXED_TASK})  # the owners of every order, also of stored rules
        connection.execute(SEED_FIXED_SESSIONS, {"task": FIXED_TASK, "sessions": FIXED_SESSIONS})
        if STORED:
            connection.execute(SEED_RULES, {"versions": VERSIONS, "task": FIXED_TASK})
            connection.execute(SEED_CHANNELS, {"executor": executor.id, "count": CHANNELS})
    if STORED:
        return
    rule = {
        "task": FIXED_TASK,
        "repo": "example-org/api",
        "branch": "develop",
        "app": "example-builds",
        "registry": "registry-1.docker.io",
        "image": "example-org/api",
        "tag": "beta",
        "cpus": 4,
        "timeout_seconds": 3600,
        "max_bytes": 8 * 1024**3,
    }
    items: list[dict[str, Any]] = [
        {
            "created_at": "2026-12-16T10:00:00.000Z",
            "id": found,
            "label": f"seeded-{number}",
            "removed": False,
            "rule": rule,
            "version": 1,
            "sig": "A" * 86,
        }
        for number, found in enumerate(ids)
    ]
    monkeypatch.setattr(seams, "rules", lambda connection: items)
    monkeypatch.setattr(seams, "channel", lambda connection, device: "https://executor.test:8443")


def _resting(desk: Desk, device: Actor) -> None:
    """The plain device's `suspended` children (module docstring), each in a task of its own: its parent rests
    elsewhere, and two sessions below it run elsewhere, the lower one of every second child with a running job."""
    scene = desk.scene
    values = {
        **{"org": scene.org, "wg": scene.wg, "owner": scene.writer.id, "device": device.id},
        **{"resting": RESTING, "sessions": FIXED_SESSIONS, "jobs": JOBS},
    }
    with desk.hub.pool.connection() as connection, connection.transaction():
        for statement in (SEED_RESTING_TASKS, SEED_RESTING, SEED_ENDED_JOBS, SEED_RUNNING_JOBS):
            connection.execute(statement, values)


def _figures(name: str, seconds: list[float]) -> None:
    ordered = sorted(seconds)
    p99 = ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000
    print(
        f"GET {PATH} {name} base={BASE} stored={STORED}: rules={0 if BASE else RULES}"
        f" rows={0 if BASE else RULES * BUILDS * ROWS}"
        f" audit={AUDIT_ROWS} runs={len(ordered)} p50_ms={statistics.median(ordered) * 1000:.2f} p99_ms={p99:.2f}"
        f" max_ms={ordered[-1] * 1000:.2f}"
    )


@pytest.fixture
def devices(desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> tuple[Actor, Actor, Actor]:
    """The executor, the runner and the plain device over the seeded estate, before the test's call; the bulk inserts
    of `_audit` and `_builds` run as marked fixture setup (`tests/platform/hub/statement_budget.py`): the test's own
    SQL, reported with the test, not hub work."""
    executor: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, executor))
    online(desk, executor)
    runner: Actor = desk.fleet.platform_device()[0]
    plain: Actor = desk.scene.device  # assigned to a workgroup: the hub lists a device no session of another one
    with statement_budget.fixture_setup("devices"):
        _audit(desk)
    if not BASE:
        features(desk, executor, "central.builds")
        features(desk, runner, "ci.central_build")
        with statement_budget.fixture_setup("devices"):
            _builds(desk, executor, runner, monkeypatch)
            _resting(desk, plain)
    quiet(migrated_db, *SEEDED)  # the seed worked off before the first timed request
    return executor, runner, plain


@pytest.mark.timing
def test_the_device_state_with_the_builds_holds_the_bound(
    desk: Desk, devices: tuple[Actor, Actor, Actor], monkeypatch: pytest.MonkeyPatch
) -> None:
    executor, runner, plain = devices
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    for name, device in (("executor", executor), ("runner", runner), ("plain", plain)):
        hub_time.current = name
        client = desk.client(device)
        client.get(PATH)  # warm
        hub_time.seconds[name].clear()
        for _ in range(RUNS):
            answer = client.get(PATH)
            assert answer.status_code == 200, answer.text
        if not BASE and name == "executor":
            assert len(answer.json()["central"]["builds"]) == RULES  # every running build of the executor
        if not BASE and name == "runner":
            assert len(answer.json()["central_builds"]) == RULES // 2
        if not BASE and name == "plain":
            for field in ("jobs_below", "parent_rests"):  # both reads about resting children answered
                named = [item for item in answer.json()["sessions"] if item.get(field) is True]
                assert len(named) == RESTING // 2, field
    statements: list[str] = []
    execute = psycopg.Connection.execute

    def counted(self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        statements.append(str(query)[:60])
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    hub_time.current = "counted"  # the counted requests are no figures
    for name, device in (("executor", executor), ("runner", runner), ("plain", plain)):
        statements.clear()
        desk.client(device).get(PATH)
        print(f"GET {PATH} {name} base={BASE}: statements={len(statements)}")
    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    for name in ("executor", "runner", "plain"):
        seconds = hub_time.seconds[name]
        assert len(seconds) == RUNS
        _figures(name, seconds)
        over = sum(value > BOUND_S for value in seconds)
        print(f"GET {PATH} {name} base={BASE}: over_maximum={over}")
