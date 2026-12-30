"""E-87 / ADR-1191 for the reports of the central image builds (ADR-538 section 4c; `agent_hub.centralbuilds`): every
single request of `POST /v1/device/central-builds/steps` and `POST /v1/device/central-builds/reports` holds the maximum
at a volume far above production's.

`hub.build_rule` is seeded with `RULES` rules of `VERSIONS` versions each (half external, `SEED_RULES`; a `published`
reads the rule's kind), `hub.central_build` with `BUILDS` builds of `ROWS` rows each per rule (production builds a
handful of rules), `hub.audit` with `AUDIT_ROWS` rows (every report that changes a state appends one audit row, which
reads the chain's head); every `PUBLISHED_EVERY`-th build of every second rule is `published` with a digest and a
revision tag (an external rule's, amendment of #1632). Then `RUNS` executor reports that move a build from `judge` to
`fetch`, `RUNS` executor reports `published` of an external rule with its digest and revision tag (from `publish`, the
row keeps both), `RUNS` device reports (each one moves a build from `building` to `upload`) and `RUNS` refusals of a VM
before it existed, each sent twice (the first moves a build from `building` back to `placing`, ADR-1774 section 1.4;
the second, as after a lost answer, changes nothing) run, each request
measured as ADR-1191 section 2 says, at the hub: from the request handed to the application (the outermost ASGI layer,
`HubTime`) to the last byte of the answer handed to the transport. The bound is asserted for every single request; the
figures are printed (`pytest -s`). The seeded tables are quieted before the first timed call
(`tests/platform/hub/quiet.py`, CONTRIBUTING): without it the server's checkpoint and autovacuum of the million seeded
audit rows fell into the measured reports (on a disk whose flush takes 10 ms, `reports` reached 117 ms where its median
was 24 ms).

Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer.
"""

from __future__ import annotations

import statistics
import time
from collections import defaultdict
from datetime import UTC, datetime

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.centralbuilds import loop, store
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.central.test_central import certificate, features, post
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet

RULES, VERSIONS, BUILDS, ROWS, PUBLISHED_EVERY = 200, 10, 50, 6, 5
SEEDED = ("hub.central_build", "hub.audit", "hub.build_rule")
"""The tables `_seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
AUDIT_ROWS = 1_000_000
RUNS = 100
BOUND_S = maximum.DEFAULT_SECONDS
STEPS, REPORTS = "/v1/device/central-builds/steps", "/v1/device/central-builds/reports"
MEASURED = (STEPS, REPORTS)
TASK_ID = "01a27e33-0000-7000-8000-0000000000e2"
UUID7 = "(substr(md5({0}), 1, 12) || '7' || substr(md5({0}), 14, 3) || '8' || substr(md5({0}), 18, 15))::uuid"
SEED_RULES = f"""
INSERT INTO hub.build_rule (id, version, label, removed, rule, created_at, sig, stored_at)
SELECT {UUID7.format("'rule-' || r")}, v, 'seeded-' || r, false,
  CASE WHEN r %% 2 = 1 THEN jsonb_build_object('task', %(task)s::text, 'repo', 'example-org/api-' || r,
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
"""The seeded builds' own rules at V18's volume (as `test_loop_timing.SEED_RULES`): a `published` reads the rule's kind
(`store._external`) through every rule's newest version, so the rules are measured at full volume too; the rules
with a published digest (every second one, as `SEED_BUILDS`) are external rules."""
SEED_BUILDS = f"""
INSERT INTO hub.central_build (id, seq, rule_id, version, label, image, head, state, reason, executor_id, device_id,
  placements, retries, size, sha256, digest, tag, at)
SELECT {UUID7.format("'build-' || r || '-' || b")}, s, {UUID7.format("'rule-' || r")}, 1, 'seeded-' || r,
  'example-org/image-' || r, md5('head-' || b) || substr(md5('x' || b), 1, 8), 'published', NULL, NULL, NULL, 0, 0,
  NULL, NULL,
  CASE WHEN s = %(rows)s AND r %% 2 = 0 AND b %% %(every)s = 0 THEN 'sha256:' || encode(sha256(convert_to(r || '-' || b,
    'UTF8')), 'hex') END,
  CASE WHEN s = %(rows)s AND r %% 2 = 0 AND b %% %(every)s = 0 THEN '0.28.' || b || '-a2732768-r1' END,
  now() - make_interval(secs => b * 10 + s)
FROM generate_series(1, %(rules)s) r CROSS JOIN generate_series(1, %(builds)s) b
  CROSS JOIN generate_series(1, %(rows)s) s
"""
SEED_EXTERNAL_RULE = """
INSERT INTO hub.build_rule (id, version, label, removed, rule, created_at, sig, stored_at)
VALUES (%(id)s, 1, %(label)s, false, jsonb_build_object('kind', 'external',
  'task', '01a27e33-0000-7000-8000-0000000000e2', 'repo', 'example-org/recipes', 'branch', 'develop',
  'path', 'images/x',
  'sources', jsonb_build_array('https://github.com/example/sdk.git'), 'app', 'example-builds',
  'registry', 'registry-1.docker.io', 'image', 'example-org/measured', 'fail_on', 'critical',
  'credentials', jsonb_build_object('source', 'socket', 'app_id', 7, 'token_host', 'auth.docker.io',
    'registry_token', 'REGISTRY_TOKEN', 'registry_username', 'REGISTRY_USERNAME', 'signing_key', 'IMAGE_SIGNING_KEY',
    'app_key', 'BUILD_APP_KEY'),
  'cpus', 4, 'timeout_seconds', 3600, 'max_bytes', 8589934592), now(), decode(repeat('ab', 64), 'hex'), now())
"""
SEED_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'user', 'read.org.audit', 'ok', NULL, '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""


class HubTime:
    """ADR-1191 section 2 at the hub, per path of `MEASURED` (as `test_central_transfers_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: dict[str, list[float]] = defaultdict(list)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in MEASURED:
            await self.app(scope, receive, send)
            return
        begun, path = time.perf_counter(), scope["path"]

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds[path].append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


def _seed(desk: Desk, executor: Actor, device: Actor) -> tuple[list[str], list[str], list[str], list[str]]:
    """The bulk rows (`_bulk`) as marked fixture setup (`tests/platform/hub/statement_budget.py`): its inserts are the
    test's own SQL, reported with the test, not hub work; then the measured builds (`_runs`), whose `store.append` is
    hub work and stays unmarked."""
    with statement_budget.fixture_setup("seeded"):
        _bulk(desk)
    return _runs(desk, executor, device)


def _bulk(desk: Desk) -> None:
    """The rules, builds and audit rows at volume (`SEED_RULES`, `SEED_BUILDS`, `SEED_AUDIT`), then `ANALYZE`."""
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute(SEED_RULES, {"task": TASK_ID, "rules": RULES, "versions": VERSIONS})
        connection.execute(SEED_BUILDS, {"rules": RULES, "builds": BUILDS, "rows": ROWS, "every": PUBLISHED_EVERY})
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS})
        for table in ("build_rule", "central_build", "audit"):
            connection.execute(f"ANALYZE hub.{table}")


def _runs(desk: Desk, executor: Actor, device: Actor) -> tuple[list[str], list[str], list[str], list[str]]:
    """The builds the timed reports move, `RUNS` of each kind, appended by the hub's own `store.append`."""
    judged: list[str] = []
    built: list[str] = []
    publishing: list[str] = []
    refusing: list[str] = []
    with desk.hub.pool.connection() as connection, connection.transaction():
        for number in range(RUNS):
            for state, ids, variant in (
                (loop.JUDGE, judged, "8"),
                (loop.BUILDING, built, "9"),
                (loop.PUBLISH, publishing, "a"),
                (loop.BUILDING, refusing, "b"),  # ADR-1774 section 1.4: refused before its VM existed
            ):
                build = loop.Build(
                    f"01a27e33-0000-7000-{variant}000-{number:012d}",
                    f"01a27e33-0000-7000-{variant}001-{number:012d}",
                    1,
                    "measured",
                    "example-org/measured",
                    f"{number:040d}",
                    state,
                    executor=executor.id,
                    device=None if state == loop.JUDGE else device.id,
                    placements=0 if state == loop.JUDGE else 1,
                )
                store.append(connection, build, desk.hub.clock())
                ids.append(build.id)
                if state == loop.PUBLISH:  # its rule is an external rule: only its `published` names a digest
                    connection.execute(SEED_EXTERNAL_RULE, {"id": build.rule_id, "label": f"measured-{number}"})
    return judged, built, publishing, refusing


def _figures(name: str, seconds: list[float]) -> None:
    ordered = sorted(seconds)
    p99 = ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000
    print(
        f"{name}: rules={RULES} versions={RULES * VERSIONS} builds={RULES * BUILDS} rows={RULES * BUILDS * ROWS}"
        f" audit={AUDIT_ROWS}"
        f" runs={len(ordered)} p50_ms={statistics.median(ordered) * 1000:.2f} p99_ms={p99:.2f}"
        f" max_ms={ordered[-1] * 1000:.2f}"
    )


Seeded = tuple[Actor, Actor, tuple[list[str], list[str], list[str], list[str]]]


@pytest.fixture
def seeded(desk: Desk, migrated_db: HubDatabase) -> Seeded:
    """The executor, the device and the builds of `_seed`, seeded before the test's call; only the seed's bulk inserts
    run as marked fixture setup (`_seed`)."""
    executor: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, executor))
    features(desk, executor, store.FEATURE)
    online(desk, executor)
    device: Actor = desk.fleet.platform_device()[0]
    features(desk, device, store.DEVICE_FEATURE)
    builds = _seed(desk, executor, device)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoint and autovacuum before the first timed call
    return executor, device, builds


@pytest.mark.timing
def test_the_reports_of_the_builds_hold_the_bound(desk: Desk, seeded: Seeded, monkeypatch: pytest.MonkeyPatch) -> None:
    executor, device, (judged, built, publishing, refusing) = seeded
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    for build in judged:
        answer = desk.client(executor).post(STEPS, json={"build_id": build, "step": "judge", "outcome": "build"})
        assert answer.json() == {"state": "fetch"}, answer.text
    for number, build in enumerate(publishing):
        published: dict[str, object] = {
            "build_id": build,
            "step": "publish",
            "outcome": "published",
            "digest": "sha256:" + f"{number:064x}",
            "tag": f"0.28.3-a2732768-r{number + 1}",
        }
        answer = desk.client(executor).post(STEPS, json=published)
        assert answer.json() == {"state": "published"}, answer.text
    for build in built:
        body = {"build_id": build, "outcome": "built", "size": 9, "sha256": "c" * 64}
        answer = desk.client(device).post(REPORTS, json=body)
        assert answer.json() == {"state": "upload"}, answer.text
    for build in refusing:  # the refusal, and the same report again after a lost answer (no row)
        body = {"build_id": build, "outcome": "failed", "reason": "refused", "placement": 1}
        for _ in range(2):
            answer = desk.client(device).post(REPORTS, json=body)
            assert answer.json() == {"state": "placing"}, answer.text
    for path in MEASURED:
        seconds = hub_time.seconds[path]
        _figures(f"POST {path}", seconds)
        assert len(seconds) == (2 * RUNS if path == STEPS else 3 * RUNS)
        over = [f"{value * 1000:.1f} ms" for value in seconds if value > BOUND_S]
        assert not over, f"POST {path}: {len(over)} requests over the maximum: {over}"
