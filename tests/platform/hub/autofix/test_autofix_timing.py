"""U-HUB-autofix (timing, ADR-1088 section 14, ADR-1191): the routes of auto-fix and the pr-watch reads that carry
`auto_fix` answer each call within the maximum in the hub's process, on a real PostgreSQL, over ADR-1137's real tables
at the volume of the core pull requests' own timing test (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`:
50 repositories with 1,000 pull requests each, 500,000 changes, about 303,000 task links of 2,000 tasks) and 220,000
rows of `hub.pr_fix` (200,000 ended orders of other pull requests, 20,000 settled ones of the measured task).

Each call is measured as ADR-1191 section 2 says, by a timer around the hub app's whole ASGI stack (`Timer`): from the
hand-over of the request to the app to the hand-over of the answer's last byte, so the signature and rights check, the
worker thread, the read log and audit, every statement and the encoding are inside; the test client's own work is
not. The bound is the rule's own (ADR-1191 section 1: one request over the maximum breaks it): every one of the `CALLS`
measured calls of each route, its slowest, stays below the maximum. The 99th percentile and the median are printed only
as an aid for reports (section 2). Noise the routes do not cause is kept out of the measurement, never out of the bound:
`WARM` calls of each route first, then a full collection of the garbage of the seeding (`gc.collect`), the same timer
for every call.

`POST /v1/device/fix-orders/{id}` is measured on every path of an outcome, each call from the order's state that path
starts from, set through the owner's connection before the call and outside the timer (`Bench.resets`): a first
`handed`, a repeated one, `taken`, `lost` (ordered again; the request wakes nothing, the sweep does) and `refused`
(`lost/undelivered`, told). A second test measures how long a step of the sweep holds the global audit lock."""

from __future__ import annotations

import gc
import secrets
import statistics
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest

from agent_hub.audit import chain
from agent_hub.autofix import detect
from agent_hub.db.pool import transaction as pool_transaction
from agent_hub.http import limits, maximum
from agent_hub.sessions.effects import Effects
from tests.platform.hub.autofix.pulls_double import BASE, HEAD
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_watch import TARGET, item, scene
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED
from tests.platform.hub.quiet import quiet

CALLS = 200
WARM = 20
BOUND_SECONDS = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1, for every single call."""
ENDED, SETTLED = 200_000, 20_000
REPO, NUMBER = "dfxswiss/repo-25", 501
"""The measured pull request: one of the seed's, made a current conflict whose newest task link is the scene's task."""
VOLUME = """
INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, ordered_at, ended_at)
SELECT gen_random_uuid(), gen_random_uuid(), %(org)s, gen_random_uuid(), %(head)s, %(base)s, 'develop', 'outdated',
  %(now)s, %(now)s FROM generate_series(1, %(ended)s);
INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, session_id, ordered_at,
  handed_at, taken_at, settled_at)
SELECT gen_random_uuid(), gen_random_uuid(), %(org)s, %(task)s, %(head)s, %(base)s, 'develop', 'taken', %(session)s,
  %(now)s, %(now)s, %(now)s, %(now)s FROM generate_series(1, %(settled)s);
ANALYZE hub.pr_fix, hub.pr_fix_state, hub.pr_fix_setting
"""
SEEDED_PULLS = (
    "hub.core_repo",
    "hub.core_branch",
    "hub.core_pull",
    "hub.core_check",
    "hub.core_pull_change",
    "hub.core_pull_task",
    "hub.core_pull_ignore",
)
"""The tables the core pull requests' timing seed (`SEED`) fills."""
SEEDED = (*SEEDED_PULLS, "hub.pr_fix")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""


class Timer:
    """An ASGI wrapper around the app's whole stack: the duration of every HTTP request from its hand-over to the app
    to the hand-over of its last body byte (ADR-1191 section 2), or to the app's end when no last byte was sent."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.seen: list[float] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started, ended = time.perf_counter(), None

        async def timed(message: Any) -> None:
            nonlocal ended
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                ended = time.perf_counter()

        try:
            await self.app(scope, receive, timed)
        finally:
            self.seen.append((ended or time.perf_counter()) - started)


@dataclass
class Bench:
    """The seeded hub with the timer in place and the calls of each route."""

    checkpoints: Checkpoints
    timer: Timer
    routes: dict[str, Callable[[], Any]] = field(default_factory=dict)
    resets: dict[str, Callable[[], Any]] = field(default_factory=dict)
    """Per route, what brings the order to the state its path starts from, run before each call, outside the timer."""
    pull_id: Any = None
    task: str = ""
    session: str = ""
    order_id: str = ""

    def measure(self, name: str, calls: int = CALLS, warm: int = WARM) -> list[float]:
        """The durations of `calls` calls of a route in seconds, after `warm` calls not counted and a full collection of
        the garbage left before the loop (module docstring)."""
        call, reset = self.routes[name], self.resets.get(name, lambda: None)
        for _ in range(warm):
            reset()
            call()
        gc.collect()
        found = []
        for _ in range(calls):
            reset()
            before = len(self.timer.seen)
            call()
            assert len(self.timer.seen) == before + 1, name
            found.append(self.timer.seen[-1])
        return found


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume, make the measured pull request's order and put the timer around the app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, now = str(scene_.org), hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": org, "user": scene_.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    task, session = scene(checkpoints)
    checkpoints.outbox.hub.clock.advance(1)
    assert checkpoints.client().post(TARGET, json={"items": [item()]}).status_code == 200
    where = (
        "org_id = %(org)s AND number = %(number)s"
        " AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)"
    )
    values = {"org": org, "number": NUMBER, "repo": REPO, "task": task, "now": hub.clock()}
    owner.execute(
        "UPDATE hub.core_pull SET state = 'open', mergeable = 'conflict', mergeable_head_sha = head_sha,"
        f" mergeable_base_sha = repeat('a', 40), mergeable_current = true WHERE {where}",
        values,
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT gen_random_uuid(), org_id, repo_id, number, %(task)s, gen_random_uuid(), 'created', 'operation',"
        f" %(now)s + interval '1 minute' FROM hub.core_pull WHERE {where}",
        values,
    )
    [(pull_id,)] = owner.execute(f"SELECT id FROM hub.core_pull WHERE {where}", values).fetchall()
    switches = hub.config.features
    with hub.pool.connection() as connection, connection.transaction():
        events = detect.decide_pulls(connection, [pull_id], switches=switches, now=hub.clock(), effects=Effects())
    assert events == ["ordered"]
    for statement in VOLUME.split(";"):
        owner.execute(
            statement,
            {"org": org, "task": task, "session": session, "head": HEAD, "base": BASE, "now": now}
            | {"ended": ENDED, "settled": SETTLED},
        )
    device = checkpoints.client()
    [order] = ok(device.get("/v1/device/fix-orders"))["orders"]
    outcome = f"/v1/device/fix-orders/{order['id']}"
    assert ok(device.post(outcome, json={"outcome": "handed", "session_id": session, "code": None})) == {
        "state": "handed"
    }
    assert ok(device.get("/v1/device/fix-orders"))["orders"][0]["session_id"] == session
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    # the setting comes from an admin without write access of their own, the longest check of `merging.grants.may_ask`
    owner.execute(
        "UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %s AND user_id = %s",
        (checkpoints.outbox.desk.wg, scene_.admin.id),
    )
    reader, admin = scene_.reader.browser, scene_.admin.browser
    fifty = [("pull", f"{REPO}#{number}") for number in range(NUMBER - 49, NUMBER + 1)]
    flips = iter(["off", "on"] * 1_000_000)

    def report() -> Any:
        hub.clock.advance(1)
        return ok(device.post(TARGET, json={"items": [item()]}, extensions=NOT_CONTRACT))

    def post(kind: str, state: str) -> Callable[[], Any]:
        def call() -> Any:
            hub.clock.advance(1)
            body = {"outcome": kind, "session_id": session, "code": "guest_unsupported" if kind == "refused" else None}
            assert ok(device.post(outcome, json=body, extensions=NOT_CONTRACT)) == {"state": state}

        return call

    def reset(state: str) -> Callable[[], Any]:
        """The order back to `state` (`ordered`: never handed; `handed`: handed to the session now), through the
        owner's connection - no call of the hub, so outside the timer."""

        def run() -> None:
            handed = state == "handed"
            owner.execute(
                "UPDATE hub.pr_fix SET state = %s, session_id = %s, handed_at = %s, taken_at = NULL, ended_at = NULL,"
                " reason = NULL, error_code = NULL, notified_at = NULL WHERE id = %s",
                (state, session if handed else None, hub.clock() if handed else None, order["id"]),
            )

        return run

    bench = Bench(checkpoints, timer, pull_id=pull_id, task=task, session=session, order_id=order["id"])
    bench.routes = {
        "GET /v1/orgs/{org}/pulls/auto-fix (1 pull)": lambda: ok(
            reader.get(f"/v1/orgs/{org}/pulls/auto-fix", params=[("pull", f"{REPO}#{NUMBER}")])
        ),
        "GET /v1/orgs/{org}/pulls/auto-fix (50 pulls)": lambda: ok(
            reader.get(f"/v1/orgs/{org}/pulls/auto-fix", params=fifty, extensions=NOT_CONTRACT)
        ),
        "PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix": lambda: ok(
            admin.put(f"/v1/orgs/{org}/pulls/{REPO}/{NUMBER}/auto-fix", json={"setting": next(flips)})
        ),
        "GET /v1/device/fix-orders": lambda: ok(device.get("/v1/device/fix-orders", extensions=NOT_CONTRACT)),
        "GET /v1/device/pr-watch": lambda: ok(device.get(TARGET, extensions=NOT_CONTRACT)),
        "POST /v1/device/pr-watch": report,
        # every path of an outcome, each from its own starting state (ADR-1088 section 6)
        "POST /v1/device/fix-orders/{id} handed (first)": post("handed", "handed"),
        "POST /v1/device/fix-orders/{id} handed (repeated)": post("handed", "handed"),
        "POST /v1/device/fix-orders/{id} taken": post("taken", "taken"),
        "POST /v1/device/fix-orders/{id} lost": post("lost", "ordered"),
        "POST /v1/device/fix-orders/{id} refused": post("refused", "lost"),
    }
    bench.resets = {
        "POST /v1/device/fix-orders/{id} handed (first)": reset("ordered"),
        "POST /v1/device/fix-orders/{id} handed (repeated)": reset("handed"),
        "POST /v1/device/fix-orders/{id} taken": reset("handed"),
        "POST /v1/device/fix-orders/{id} lost": reset("handed"),
        "POST /v1/device/fix-orders/{id} refused": reset("handed"),
    }
    return bench


def figures(durations: list[float]) -> tuple[float, float, float]:
    """`(max, p99, median)` in milliseconds."""
    ordered = sorted(durations)
    p99 = statistics.quantiles(ordered, n=100)[98]
    return ordered[-1] * 1000, p99 * 1000, statistics.median(ordered) * 1000


@pytest.mark.timing
def test_every_route_of_auto_fix_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    assert all(max(durations) < BOUND_SECONDS for durations in measured.values())


STEPS = 100
"""Sweep steps of each kind whose audit-lock hold is measured."""


@pytest.mark.timing
def test_a_sweep_step_holds_the_audit_lock_far_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 3 (ADR-1088 sections 11 and 14): a step of `autofix.sweep` holds the global audit lock, which
    every write of the hub waits for, only from the moment it takes it (`audit.chain.try_audit_lock`: before its held
    rows are appended, or before a wake creates the session) to the end of its commit. At the test's volume that hold is
    measured for `STEPS` decide steps that order (each pass a new head: the old order `superseded`, a new one
    `ordered`) and `STEPS` wake steps (the task's newest main session failed: a new main session is started); every
    hold stays below the maximum."""
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    hub = checkpoints.outbox.hub
    holds: dict[str, list[float]] = {"decide": [], "wake": []}
    step: dict[str, Any] = {"kind": None, "locked": None}
    tried, opened = chain.try_audit_lock, pool_transaction

    def try_audit_lock(connection: Any) -> None:
        tried(connection)
        if step["locked"] is None:
            step["locked"] = time.perf_counter()

    @contextmanager
    def transaction(pool: Any) -> Iterator[Any]:
        step["locked"], step["kind"] = None, None
        with opened(pool) as connection:
            yield connection
        if step["locked"] is not None and step["kind"] is not None:
            holds[step["kind"]].append(time.perf_counter() - step["locked"])

    def kind(name: str, original: Callable[..., None]) -> Callable[..., None]:
        def run(*args: Any) -> None:
            step["kind"] = name  # the step's transaction ends after it: its hold is counted for this kind
            original(*args)

        return run

    monkeypatch.setattr(chain, "try_audit_lock", try_audit_lock)
    monkeypatch.setattr(detect, "transaction", transaction)
    monkeypatch.setattr(detect, "_pull", kind("decide", detect._pull))
    monkeypatch.setattr(detect, "_wake", kind("wake", detect._wake))
    switches, online = hub.config.features, hub.config.device_online_seconds
    where = "id = %(pull)s"

    def sweep() -> None:
        hub.clock.advance(1)
        detect.sweep_pass(hub.pool, switches=switches, now=hub.clock(), online_seconds=online)

    gc.collect()
    for _ in range(STEPS):  # decide steps that order: a new head each pass
        owner.execute(
            "UPDATE hub.core_pull SET head_sha = %(head)s, mergeable_head_sha = %(head)s, read_at = %(now)s"
            f" WHERE {where}",
            {"head": secrets.token_hex(20), "now": hub.clock(), "pull": bench.pull_id},
        )
        sweep()
    for _ in range(STEPS):  # wake steps: the newest main session failed, the order waits
        owner.execute(
            "UPDATE hub.session SET state = 'failed', state_reason = 'guest_unreachable' WHERE task_id = %s",
            (bench.task,),
        )
        owner.execute(
            "UPDATE hub.pr_fix SET started_session_id = NULL, checked_at = NULL WHERE pull_id = %s", (bench.pull_id,)
        )
        sweep()
    for name, found in holds.items():
        print(
            "audit-lock hold of a sweep step, ms max/p99/median",
            name,
            len(found),
            [round(value, 1) for value in figures(found)],
        )
    assert len(holds["decide"]) >= STEPS, len(holds["decide"])
    assert len(holds["wake"]) >= STEPS, len(holds["wake"])
    assert max(max(found) for found in holds.values()) < BOUND_SECONDS
