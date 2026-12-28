"""ADR-1191: what the device's reads of the pull request records - `GET /v1/device/core-reviews/{owner}/{name}/{head}`
and `GET /v1/device/core-pulls/{owner}/{name}/{number}` - cost the hub: their statements, and the time of every call.

In production on 2026-12-24 (08:52 to 08:58 UTC) 74 of 75 core-reviews calls and all 25 core-pulls calls over 100 ms
spent less than 100 ms in the database: the time went outside it, in a process with about 53 threads on 131 % of its two
cores (#2497). Every statement there waits for the server and then for the process's interpreter again, so the number of
statements of a call is what the route itself decides of that time. The route's work runs in one worker thread with the
device's view and its facts in two statements, each on its own (`contexts.routes._device_read`): no `BEGIN`, isolation
level and `COMMIT` around them.

Each test counts the statements of every call under the route's owner from the hub's own figures
(`agent_hub.http.timing.TIMINGS`, a fresh instance) - the signature gate's key and nonce, the route's work and the read
log's first row of a window included - and times every call around the hub app's whole ASGI stack (`Timer`). The route's
own statements are pinned (`WORK_STATEMENTS`), and every single call stays within the bound. Marked `timing`: CI runs it
without coverage tracing (CONTRIBUTING, "Tests marked `timing`").

The calls run on a process without other work. Until #2967 each test measured them once more beside two threads that
computed in Python without a pause (`busy`) and only printed those figures. Such threads take the interpreter from every
statement of the hub as well, so its statements then took 102 to 146 ms and the statement budget failed the tests: it
measured the threads, not a statement of the hub."""

from __future__ import annotations

import gc
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from agent_hub.automerge.rules import policy
from agent_hub.http import limits, timing
from agent_hub.orgs import logs
from agent_hub.pulls import device_pull, device_reviews, store
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.contexts.test_core_pull_read import kept
from tests.platform.hub.contexts.test_core_pull_read import path as pull_path
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    SHA,
    CoreOrg,
    core_org,  # noqa: F401
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    pull_row,
    repo,
)
from tests.platform.hub.contexts.test_core_reviews_read import NUMBER, record
from tests.platform.hub.contexts.test_core_reviews_read import path as reviews_path
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops

CALLS, WARM = 100, 10
WORK_STATEMENTS = {"core-reviews": 2, "core-pulls": 2}
"""The statements of the route's own work per call (`_device_read`): the device's view, then the facts."""
GATE = ("SELECT d.state, d.sig_pub", "INSERT INTO hub.request_nonce", "hub.audit", "hub.read_wait", "COMMIT", "BEGIN")
"""Starts and words of the statements that are no work of the route: the signature gate's key and nonce, the read log's
first row of a window and the commands of their transactions."""
HEAD_INDEXES = ("pull_record_review", "pull_record_carried", "pull_record_head")
"""The indexes of the records that lead with the pull request and its head (`repo_id`, `number`, `head_sha`). A review
carried over to the head decides as well (`records.lists.DECIDING`), so the condition names two kinds and the partial
indexes of one kind cannot serve it alone; `pull_record_head` can."""


@contextmanager
def busy(threads: int) -> Iterator[None]:
    """`threads` threads that compute in Python until the block ends, as the hub's other work holds the interpreter
    (`test_pr_watch_assigned_volume` reads one statement beside one)."""
    stop = threading.Event()

    def spin() -> None:
        value = 0
        while not stop.is_set():
            value = (value * 31 + 7) % 1_000_003

    running = [threading.Thread(target=spin, daemon=True) for _ in range(threads)]
    for thread in running:
        thread.start()
    try:
        yield
    finally:
        stop.set()
        for thread in running:
            thread.join()


def measure(
    route: str, call: Callable[[int], None], timer: Timer, monkeypatch: pytest.MonkeyPatch
) -> tuple[float, float, float, float, float]:
    """The ms max, p99 and median of `CALLS` calls, and the statements per call under the route's owner, all of them and
    those of the route's work alone."""
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    for index in range(WARM):
        call(index)
    gc.collect()
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    first = len(timer.seen)
    for index in range(CALLS):
        call(index)
    durations = timer.seen[first:]
    assert len(durations) == CALLS
    mine = [item for item in figures_now.snapshot().statements if route in item.owner]
    every = sum(item.count for item in mine) / CALLS
    work = sum(item.count for item in mine if not any(word in item.shape.text for word in GATE)) / CALLS
    found = (*figures(durations), every, work)
    print(route, "ms max/p99/median, statements per call, of them the route's work", found)
    for item in mine:
        print("  ", item.count, round(item.largest * 1000, 1), item.shape.text[:100])
    return found


def unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)


@pytest.mark.timing
def test_every_read_of_the_reviews_of_a_head_stays_within_the_bound(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unlimited(monkeypatch)
    monkeypatch.setattr(store, "review2_model", lambda repo_name, base: "model-policy")
    monkeypatch.setattr(policy.Policy, "review2_fallback", lambda _self, _repo, _base: None)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a5cf - The reviews of a head")
    core_org(ops.scene.org)
    record(ops, repo_id, SHA, 1)
    record(ops, repo_id, SHA, 2, model="model-policy")
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)
    asked = [reviews_path(), reviews_path(number=None)]

    def call(index: int) -> None:
        response = client.get(asked[index % len(asked)])
        assert response.status_code == 200, response.text
        assert response.json()["review2"]["clean"] is True

    found = measure("core-reviews", call, timer, monkeypatch)
    assert found[4] <= WORK_STATEMENTS["core-reviews"], found
    assert found[0] < BOUND_SECONDS * 1000, found


def test_the_statements_of_the_reads_are_served_by_their_indexes(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    owner: psycopg.Connection[Any],
) -> None:
    """The one statement of each read and of the device's view read by their indexes, no sequential scan: the facts of
    a head by number and by head (`device_reviews.BY_NUMBER`, `BY_HEAD`), the pull request with its session and the
    task's writes (`device_pull.READ`) and the view (`logs.MEMBER_ORGS_AT_HEAD`)."""
    _task, session = ops.session()
    repo_id = repo(ops, REPO.lower())
    kept(ops, repo_id)
    core_org(ops.scene.org)
    record(ops, repo_id, SHA, 1)
    # the records of 400 earlier heads, analysed: with one record every index costs the same, and the planner took
    # `pull_record_by_pull`, which reads all records of the pull request
    ops.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) SELECT gen_random_uuid(), %s, %s, %s, %s, 'review',"
        " lpad(to_hex(n), 40, '0'), gen_random_uuid(), gen_random_uuid(), now(), 1, 1, ARRAY['model-lane'], 0, 0, 0"
        " FROM generate_series(101, 500) n",
        ops.scene.org,
        ops.desk.wg,
        repo_id,
        NUMBER,
    )
    owner.execute("ANALYZE hub.pull_record")  # the hub's writer may not analyse a table
    now = ops.hub.clock()
    facts = {"org": ops.scene.org, "name": REPO.lower(), "head": SHA, "number": NUMBER, "same": 2}
    read = {
        **facts,
        "session": session,
        "device": ops.device.id,
        "from": now,
        "writes": list(device_pull.WRITES),
        "open": list(device_pull.OPEN),
        "skew": device_pull.SKEW_S,
        "asking": None,
    }
    expected = {
        device_reviews.BY_NUMBER: (facts, ("core_repo_listed_name", "core_review_record")),
        device_reviews.BY_HEAD: (facts, ("core_repo_listed_name", "core_pull_head_sha", "core_review_record")),
        device_pull.READ: (read, ("on session s", "core_repo_listed_name", "core_pull_repo_id", "operation_task")),
        logs.MEMBER_ORGS_AT_HEAD: ((ops.device.id,), ("platform_entry_pkey",)),
    }
    with ops.hub.pool.connection() as connection, connection.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            connection.execute(f"SET LOCAL {setting} = off")
        for statement, (values, indexes) in expected.items():
            plan = "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {statement}", values).fetchall())
            assert "Seq Scan" not in plan, plan
            assert all(index in plan for index in indexes), plan
            if statement in (device_reviews.BY_NUMBER, device_reviews.BY_HEAD):
                assert any(f"using {index} on pull_record x" in plan for index in HEAD_INDEXES), plan


@pytest.mark.timing
def test_every_read_of_the_state_of_a_core_pull_request_stays_within_the_bound(
    ops: Ops,  # noqa: F811
    core_org: CoreOrg,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unlimited(monkeypatch)
    _task, session = ops.session()
    repo_id = repo(ops, REPO.lower())
    kept(ops, repo_id)
    core_org(ops.scene.org)
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    client = ops.fleet.client(ops.device)

    def call(_index: int) -> None:
        response = client.get(pull_path(session))
        assert response.status_code == 200, response.text
        assert response.json()["kept"] is True

    found = measure("core-pulls", call, timer, monkeypatch)
    assert found[4] <= WORK_STATEMENTS["core-pulls"], found
    assert found[0] < BOUND_SECONDS * 1000, found
