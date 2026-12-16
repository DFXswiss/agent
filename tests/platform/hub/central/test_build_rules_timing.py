"""E-87 / ADR-1191 for the routes of the build rules (ADR-538 section 4c point 1; `agent_hub.central.build_rules`):
every single request of `GET` and `POST /v1/platform/build-rules` holds the bound of 100 ms at a volume like
production's and well above it.

The tables the routes read and write are seeded first: `hub.build_rule` with `LABELS` rules of `VERSIONS` versions
each (production holds a handful of rules; this is far more), `hub.task` with `TASKS` tasks (the store reads the rule's
fixed task by its key) and `hub.audit` with `AUDIT_ROWS` rows (a stored version appends one audit row, which reads the
chain's head). Then each route runs `RUNS` times, each request measured as ADR-1191 section 2 says, at the hub: from
the request handed to the application (the outermost ASGI layer, `HubTime`) to the last byte of the answer handed to
the transport. The bound is asserted for every single request, never a percentile; the figures and the plans of the
statements are printed (`pytest -s`) for the pull request.

Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer.
"""

from __future__ import annotations

import statistics
import time
from collections import defaultdict
from datetime import UTC, datetime

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.central import build_rules, buildrule
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.credentials.support import Desk

from .test_build_rules import RULE, TASK_ID, _task

LABELS = 200
VERSIONS = 10
TASKS = 100_000
AUDIT_ROWS = 1_000_000
RUNS = 100
BOUND_S = 0.100
PATH = "/v1/platform/build-rules"
SEED_RULES = """
INSERT INTO hub.build_rule (id, version, label, removed, rule, created_at, sig, stored_at)
SELECT (substr(md5('rule-' || n), 1, 12) || '7' || substr(md5('rule-' || n), 14, 3) || '8'
  || substr(md5('rule-' || n), 18, 15))::uuid, v, 'seeded-' || n, false,
  jsonb_build_object('task', %(task)s::text, 'repo', 'example-org/repo-' || n, 'branch', 'branch-' || n,
    'app', 'agent-ci', 'registry', 'registry-1.docker.io', 'image', 'example-org/image-' || n, 'tag', 'beta',
    'cpus', 4, 'timeout_seconds', 3600, 'max_bytes', 8589934592),
  now() - make_interval(secs => n * 100 + v), decode(repeat('00', 64), 'hex'), now()
FROM generate_series(1, %(labels)s) n CROSS JOIN generate_series(1, %(versions)s) v
"""
SEED_TASKS = """
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT md5('task-' || n)::uuid, md5('org-' || (n %% 100))::uuid, md5('wg-' || (n %% 1000))::uuid,
  md5('owner-' || (n %% 500))::uuid, 'idle', now(), now(), now()
FROM generate_series(1, %(count)s) n
"""
SEED_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'user', 'read.org.audit', 'ok', NULL, '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""


class HubTime:
    """ADR-1191 section 2 at the hub, per method of `PATH` (as `test_central_transfers_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: dict[str, list[float]] = defaultdict(list)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != PATH:
            await self.app(scope, receive, send)
            return
        begun, method = time.perf_counter(), scope["method"]

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds[method].append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


def _seed(desk: Desk) -> None:
    _task(desk)
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute(SEED_RULES, {"task": TASK_ID, "labels": LABELS, "versions": VERSIONS})
        connection.execute(SEED_TASKS, {"count": TASKS})
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS})
        for table in ("build_rule", "task", "audit"):
            connection.execute(f"ANALYZE hub.{table}")


def _plan(desk: Desk, query: str, *params: object) -> str:
    with desk.hub.pool.connection() as connection:
        rows = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + query, params).fetchall()
    text = "\n".join(str(row[0]) for row in rows)
    print(f"plan:\n{text}")
    return text


def _figures(name: str, seconds: list[float]) -> None:
    ordered = sorted(seconds)
    p99 = ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000
    print(
        f"{name}: rules={LABELS} versions={LABELS * VERSIONS} tasks={TASKS} audit={AUDIT_ROWS} runs={len(ordered)}"
        f" p50_ms={statistics.median(ordered) * 1000:.2f} p99_ms={p99:.2f} max_ms={ordered[-1] * 1000:.2f}"
    )


@pytest.mark.timing
def test_the_routes_of_the_build_rules_hold_the_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(desk)
    assert _plan(desk, build_rules.HELD, "seeded-1", RULE["task"])
    assert "Seq Scan" not in _plan(desk, build_rules.LABELS, "01a27e33-0000-7000-8000-0000000000d1")
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    root = root_private_key()
    for run in range(RUNS):
        fields = {
            "created_at": "2026-12-16T10:00:00.000Z",
            "id": "01a27e33-0000-7000-8000-0000000000d1",
            "label": "measured",
            "removed": False,
            "rule": {**RULE, "repo": "example-org/measured", "image": "example-org/measured", "branch": "develop"},
            "version": run + 1,
        }
        answer = desk.hub.root.post(PATH, json={"item": buildrule.sign(root, fields)})
        assert answer.status_code == 200, answer.text
        assert answer.json()["result"] == "stored"
        listing = desk.hub.root.get(PATH)
        assert listing.status_code == 200
        assert len(listing.json()["rules"]) == LABELS + 1
    for method in ("POST", "GET"):
        seconds = hub_time.seconds[method]
        _figures(f"{method} {PATH}", seconds)
        assert len(seconds) == RUNS
        over = [f"{value * 1000:.1f} ms" for value in seconds if value > BOUND_S]
        assert not over, f"{method} {PATH}: {len(over)} requests over 100 ms: {over}"
