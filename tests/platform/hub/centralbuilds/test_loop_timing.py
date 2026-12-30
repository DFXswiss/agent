"""E-87 / ADR-1191 for the pass of the build loop at the hub (`agent_hub.centralbuilds.store.decide`, the job
`centralbuilds.loop`; ADR-538 section 4c points 2 and 3). The pass is no API request, but a report of
`POST /v1/device/central-builds/steps` or `/reports` of a build the pass changes waits for the pass's commit (the
build's lock, `store.Changes.claim`), and so does every writer of the audit chain once the pass appends its audit rows
or places a build. So every pass transaction - from its first statement to its commit - holds the maximum too,
and so does each of its statements.

The volume of V18 of the hub call inventory: `RULES` rules stored in `hub.build_rule` with `VERSIONS` versions each,
half branch rules and half external rules (amendment of #1632), `BUILDS` builds of `ROWS` rows each per rule (the newest
ended), `AUDIT_ROWS` audit rows, the executor's two records of the branch rules and its archive channel. Measured, each
pass at the hub's connection pool from the first statement to the commit (`time.perf_counter`), the seed quieted first:

- `new heads`: every rule read a new head, so each gets a new build that goes to `judge` at once (the heaviest pass,
  `CHANGED` rules at a time, as many as change in one minute at the most in production's handful of rules);
- `steady`: the same heads again, nothing to write (the pass of nearly every minute);
- `refused`: `CHANGED` builds placing again after their device refused the VM (ADR-1774 section 1.4), which every
  pass reads in one statement (`store.refusing`, `REFUSALS`) and tries to place on another device while none can take
  them. Beside them `CHANGED` builds run on a device, so each of these passes also looks for the samples of their VMs
  (`store._sampled`, `SAMPLED`) among `SAMPLES` older test VMs and `RECENT` ones recorded since the placements, all of
  them VMs of the builds' own task, device and cores.

The bound is asserted for every single pass; the figures are printed (`pytest -s`). Marked `timing`.
"""

from __future__ import annotations

import statistics
import time
from datetime import UTC, datetime

import pytest

from agent_hub.centralbuilds import store
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.central.test_central import certificate, features, post, root_public
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet

RULES, VERSIONS, BUILDS, ROWS = 200, 10, 50, 6
CHANGED = 10
"""Rules whose head changes in one pass (production builds a handful of rules)."""
AUDIT_ROWS = 1_000_000
SAMPLES, RECENT = 100_000, 1_000
RUNS = 20
BOUND_S = maximum.DEFAULT_SECONDS
ONLINE_SECONDS = 90
TASK_ID = "01a27e33-0000-7000-8000-0000000000e2"
SESSION = "01a27e33-0000-7000-8000-0000000000e5"
"""The main session of the fixed task."""
UUID7 = "(substr(md5({0}), 1, 12) || '7' || substr(md5({0}), 14, 3) || '8' || substr(md5({0}), 18, 15))::uuid"
SEEDED = ("hub.build_rule", "hub.central_build", "hub.central_secret", "hub.central_channel", "hub.audit", "hub.task")
SEED_RULES = f"""
INSERT INTO hub.build_rule (id, version, label, removed, rule, created_at, sig, stored_at)
SELECT {UUID7.format("'rule-' || r")}, v, 'seeded-' || r, false,
  CASE WHEN r %% 2 = 0 THEN jsonb_build_object('task', %(task)s::text, 'repo', 'example-org/api-' || r,
    'branch', 'develop', 'app', 'example-builds', 'registry', 'registry-1.docker.io',
    'image', 'example-org/image-' || r, 'tag', 'beta', 'cpus', 4, 'timeout_seconds', 3600, 'max_bytes', 8589934592)
  ELSE jsonb_build_object('kind', 'external', 'task', %(task)s::text, 'repo', 'example-org/recipes-' || r,
    'branch', 'develop', 'path', 'images/x', 'sources', jsonb_build_array('https://github.com/example/sdk.git'),
    'app', 'example-builds', 'registry', 'registry-1.docker.io', 'image', 'example-org/image-' || r,
    'fail_on', 'critical', 'credentials', jsonb_build_object('source', 'socket', 'app_id', 7,
      'token_host', 'auth.docker.io', 'registry_token', 'REGISTRY_TOKEN', 'registry_username', 'REGISTRY_USERNAME',
      'signing_key', 'IMAGE_SIGNING_KEY', 'app_key', 'BUILD_APP_KEY'),
    'cpus', 4, 'timeout_seconds', 3600, 'max_bytes', 8589934592) END,
  now() - make_interval(secs => %(versions)s - v), decode(repeat('ab', 64), 'hex'), now()
FROM generate_series(1, %(rules)s) r CROSS JOIN generate_series(1, %(versions)s) v
"""
SEED_BUILDS = f"""
INSERT INTO hub.central_build (id, seq, rule_id, version, label, image, head, state, reason, executor_id, device_id,
  placements, retries, size, sha256, at)
SELECT {UUID7.format("'build-' || r || '-' || b")}, s, {UUID7.format("'rule-' || r")}, %(versions)s, 'seeded-' || r,
  'example-org/image-' || r,
  CASE WHEN b = %(builds)s THEN repeat('0', 40) ELSE md5('head-' || b) || substr(md5('x' || b), 1, 8) END,
  'unchanged', NULL, NULL, NULL, 0, 0,
  NULL, NULL, now() - make_interval(secs => (%(builds)s - b) * 10 + %(rows)s - s)
FROM generate_series(1, %(rules)s) r CROSS JOIN generate_series(1, %(builds)s) b
  CROSS JOIN generate_series(1, %(rows)s) s
"""
SEED_RECORDS = """
INSERT INTO hub.central_secret (id, version, device_id, kind, name, created_at, sealed, sig, stored_at)
VALUES (%(one)s, 1, %(executor)s, 'registry_token', 'registry-1.docker.io', now(), %(sealed)s, %(sig)s, now()),
       (%(two)s, 1, %(executor)s, 'github_app', 'example-builds', now(), %(sealed)s, %(sig)s, now())
"""
SEED_CHANNEL = "INSERT INTO hub.central_channel (executor_id, url, reported_at) VALUES (%s, %s, now())"
SEED_TASK = """
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
VALUES (%(task)s, %(task)s, %(task)s, %(task)s, 'idle', now(), now(), now())
"""
SEED_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'user', 'read.org.audit', 'ok', NULL, '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""


def _seed(desk: Desk, executor: Actor) -> list[str]:
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute(SEED_TASK, {"task": TASK_ID})
        connection.execute(SEED_RULES, {"task": TASK_ID, "rules": RULES, "versions": VERSIONS})
        connection.execute(SEED_BUILDS, {"rules": RULES, "builds": BUILDS, "rows": ROWS, "versions": VERSIONS})
        connection.execute(
            SEED_RECORDS,
            {
                "one": "01a27e33-0000-7000-8000-0000000000c1",
                "two": "01a27e33-0000-7000-8000-0000000000c2",
                "executor": executor.id,
                "sealed": b"x" * 64,
                "sig": b"s" * 64,
            },
        )
        connection.execute(SEED_CHANNEL, (executor.id, "https://executor.test:8443"))
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS})
        return [str(row[0]) for row in connection.execute("SELECT DISTINCT id FROM hub.build_rule ORDER BY 1")]


def _pass(desk: Desk, heads: dict[str, store.Read]) -> tuple[float, int]:
    begun = time.perf_counter()
    with transaction(desk.hub.pool) as connection:
        changes = store.decide(connection, root_public(), heads, desk.hub.clock(), ONLINE_SECONDS)
    return time.perf_counter() - begun, changes.rows


REFUSED_ROW = """
INSERT INTO hub.central_build (id, seq, rule_id, version, label, image, head, state, reason, executor_id, device_id,
  placements, retries, size, sha256, digest, tag, at)
SELECT id, seq + 1, rule_id, version, label, image, head, 'placing', 'refused', %(executor)s, %(device)s, 1, 0,
  NULL, NULL, NULL, NULL, %(at)s
FROM hub.central_build WHERE rule_id = %(rule)s ORDER BY n DESC LIMIT 1
"""
WORKING_ROW = REFUSED_ROW.replace("'placing', 'refused'", "'building', NULL")
SEED_SAMPLES = (
    """
INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at, recorded_at)
SELECT 'wvm-' || lpad(to_hex(v), 8, '0'), %(session)s, 'ci', %(device)s, 4, %(at)s,
  CASE WHEN v <= %(recent)s THEN %(at)s::timestamptz + interval '1 second' ELSE %(at)s::timestamptz - interval '1 day'
  END
FROM generate_series(1, %(count)s) v
""",
    """
INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, executing, check_id, check_name)
SELECT vm_id, session_id, device_id, recorded_at, 'ci', true, 'ck-0123456789ab', 'build' FROM hub.test_vm
""",
    """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
SELECT 'workvm', vm_id, recorded_at, device_id, session_id, 'active' FROM hub.test_vm
""",
)
SAMPLED_TABLES = ("hub.test_vm", "hub.workvm_assignment", "hub.metric_latest")


MAIN_SESSION = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state, created_at)
VALUES (%(session)s, %(task)s, %(task)s, %(task)s, %(task)s, NULL, NULL, 0, 'stopped', now())
"""


def _refused(desk: Desk, executor: Actor, rules: list[str]) -> str:
    """ADR-1774 section 1.4: the newest build of each of `rules` placing again after its device refused the VM at the
    passes' own time, so the refusal is within the hold in every measured pass: each pass reads the refusals of the
    rules' newest `REFUSAL_ROWS` rows (`store.refusing`, statement `REFUSALS`), leaves that device out and asks for
    another device. The fixed task has a main session (no `no_owner`) but its workgroup no device, so the builds stay
    placing in every measured pass: the steady cost of a VM that waits visibly for another device. The test asserts
    the hold after the passes (`_held`)."""
    device: Actor = desk.fleet.platform_device()[0]
    features(desk, device, store.DEVICE_FEATURE)
    online(desk, device, ago=30)
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute(MAIN_SESSION, {"session": SESSION, "task": TASK_ID})
        for rule in rules:
            values = {"executor": executor.id, "device": device.id, "rule": rule, "at": desk.hub.clock()}
            connection.execute(REFUSED_ROW, values)
    return device.id


def _samples(desk: Desk, device: Actor) -> None:
    """The test VMs of the module docstring on `device`, sampled at the passes' own time."""
    values = {"session": SESSION, "device": device.id, "at": desk.hub.clock(), "recent": RECENT}
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute(SEED_SAMPLES[0], {**values, "count": SAMPLES + RECENT})
        for statement in SEED_SAMPLES[1:]:
            connection.execute(statement)


def _working(desk: Desk, executor: Actor, device: Actor, rules: list[str]) -> None:
    """The newest build of each of `rules` running on `device`, online, since the passes' own time."""
    features(desk, device, store.DEVICE_FEATURE)
    online(desk, device)
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        for rule in rules:
            values = {"executor": executor.id, "device": device.id, "rule": rule, "at": desk.hub.clock()}
            connection.execute(WORKING_ROW, values)


def _seen(desk: Desk, device: str) -> int:
    """How many of the running builds have the sample of a VM of their own (`store._sampled`)."""
    at = desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        found = store._sampled(connection, [store.Working(device, TASK_ID, 4, at) for _ in range(CHANGED)])
    return sum(seen is not None for _cpus, seen in found[device])


def _held(desk: Desk, rules: list[str]) -> dict[str, frozenset[str]]:
    """The devices `store.refusing` leaves out of the placing builds of `rules` at the passes' time."""
    with desk.hub.pool.connection() as connection:
        found = store.newest(connection, rules)
        return store.refusing(connection, list(found.values()), desk.hub.clock())


def _figures(name: str, seconds: list[float], rows: int) -> None:
    ordered = sorted(seconds)
    print(
        f"centralbuilds.loop pass {name}: rules={RULES} versions={VERSIONS} builds={RULES * BUILDS}"
        f" build_rows={RULES * BUILDS * ROWS} audit={AUDIT_ROWS} runs={len(ordered)} rows_written={rows}"
        f" p50_ms={statistics.median(ordered) * 1000:.2f} max_ms={ordered[-1] * 1000:.2f}"
    )


@pytest.fixture
def seeded(desk: Desk, migrated_db: HubDatabase) -> tuple[Actor, Actor, list[str]]:
    """The executor, the device with the sampled test VMs and the seeded rules, before the test's call; `_seed` and
    `_samples` run as marked fixture setup (`tests/platform/hub/statement_budget.py`): their bulk inserts are the test's
    own SQL, reported with the test, not hub work."""
    executor: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, executor))
    features(desk, executor, store.FEATURE, store.SOCKET_FEATURE)
    online(desk, executor)
    sampled: Actor = desk.fleet.platform_device()[0]
    with statement_budget.fixture_setup("seeded"):
        rules = _seed(desk, executor)
        _samples(desk, sampled)
    quiet(migrated_db, *SEEDED, *SAMPLED_TABLES)  # the seed's checkpoint and autovacuum before the first timed pass
    return executor, sampled, rules


@pytest.mark.timing
def test_every_pass_of_the_build_loop_holds_the_bound(desk: Desk, seeded: tuple[Actor, Actor, list[str]]) -> None:
    executor, sampled, rules = seeded
    assert len(rules) == RULES
    heads = {rule: store.Read(f"{0:040x}") for rule in rules}
    _pass(desk, heads)  # warm: every rule's read recorded once; the zero head is every rule's newest build already
    new_seconds: list[float] = []
    written = 0
    for run in range(RUNS):
        changed = rules[(run * CHANGED) % RULES : (run * CHANGED) % RULES + CHANGED]
        heads.update({rule: store.Read(f"{run + 1:040x}") for rule in changed})
        seconds, rows = _pass(desk, heads)
        new_seconds.append(seconds)
        written += rows
    steady = [_pass(desk, heads)[0] for _ in range(RUNS)]
    device = _refused(desk, executor, rules[:CHANGED])
    _working(desk, executor, sampled, rules[CHANGED : 2 * CHANGED])
    assert _seen(desk, sampled.id) == CHANGED
    refused = []  # every pass after the refusals is measured, the first one too
    for _ in range(RUNS):
        seconds, rows = _pass(desk, heads)
        assert rows == 0  # they wait visibly: nothing is ended, nothing placed
        refused.append(seconds)
    assert _held(desk, rules[:CHANGED]) == {rule: frozenset({device}) for rule in rules[:CHANGED]}  # the hold held
    _figures(f"new heads ({CHANGED} rules)", new_seconds, written)
    _figures("steady", steady, 0)
    _figures(f"refused ({CHANGED} builds placing, {CHANGED} building, {RECENT} new samples)", refused, 0)
    over = [f"{value * 1000:.1f} ms" for value in new_seconds + steady + refused if value > BOUND_S]
    assert not over, f"passes over the maximum: {over}"
