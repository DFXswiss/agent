"""U-HUB-contexts (LISTS-TOOK-PART, LISTS-TOOK-PART-MADE, LISTS-CI-RUNS, timing; ADR-1191 section 6): one page of the
tasks that took part in a pull request, also of one with more reviews than the hub numbers, and one page of the CI runs
of a task answer within the maximum at a volume above production's (`tests/platform/hub/contexts/lists_volume.py`),
every single call of them and every statement: the bound is the slowest call, not a percentile.
Each call is a member's signed request through the hub app; the client's contract validation is not part of the
measured time."""

from __future__ import annotations

import re
import time
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.cicontrol import store, waits
from agent_hub.contexts import ci_runs, same, took_part, who
from agent_hub.crypto.encoding import format_time
from agent_hub.http import limits, maximum, timing
from tests.platform.hub.conftest import HubDatabase, uuid7
from tests.platform.hub.contexts import lists_volume as volume
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.contexts.test_pr_involvement import (  # the fixtures by name, as pytest finds them here
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
)
from tests.platform.hub.contexts.test_pr_who import ROUTE
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

CALLS = 60
BOUND_MS = maximum.DEFAULT_MS
TOOK_PART = (
    "hub.task",
    "hub.session",
    "hub.pr_involvement",
    "hub.pr_task_part",
    "hub.pr_part_total",
    "hub.pr_same_tag",
    "hub.pr_same_part",
    "hub.pr_same_total",
)


def name(ops: Ops, migrated_db: HubDatabase, places: list[tuple[int, str]]) -> None:  # noqa: F811
    """A device names these places as one pull request: the naming with its commit, which puts their tasks together."""
    started = time.perf_counter()
    with ops.hub.pool.connection() as connection, connection.transaction():
        same.record(connection, UUID(ops.scene.wg), places)
    took = (time.perf_counter() - started) * 1000
    print(f"ms {len(places)} places named as one: {took:.1f}")
    assert took < BOUND_MS
    quiet(migrated_db, *TOOK_PART)


def measure(
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    paths: dict[str, str | dict[str, Any]],
    owner: str,
) -> dict[str, Any]:
    """The answer of each path, or of `ROUTE` for a body; every call and every statement of the route `owner` is held to
    the bound."""
    # the test measures the reads, not the rate limit of one browser session (`agent_hub.http.limits`)
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100 * CALLS)
    answers, slow = {}, {}
    browser = ops.scene.reader.browser
    for name, path in paths.items():
        ops.hub.clock.advance(1)  # the hub's clock stands still: only this refills what the calls before took
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        took = []
        for _ in range(CALLS):
            started = time.perf_counter()
            if isinstance(path, str):
                response = browser.get(path, extensions=NOT_CONTRACT)
            else:
                response = browser.post(ROUTE, json=path, extensions=NOT_CONTRACT)
            took.append((time.perf_counter() - started) * 1000)
            assert response.status_code == 200, response.text
        answers[name] = response.json()
        statement = max(item.largest * 1000 for item in figures.snapshot().statements if owner in item.owner)
        print(f"ms {name}: max {max(took):.1f}, median {sorted(took)[CALLS // 2]:.1f}, statement {statement:.1f}")
        if max(took) >= BOUND_MS or statement >= BOUND_MS:
            slow[name] = (max(took), statement)
    assert slow == {}
    return answers


@pytest.mark.timing
def test_every_page_of_the_tasks_of_a_pull_request_stays_below_the_maximum(
    ops: Ops,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _session = ops.session()
    volume.took_part(owner, source)
    quiet(migrated_db, *TOOK_PART)
    wg = ops.scene.wg
    base = f"/v1/workgroups/{wg}/pr-involvement/1/"
    counted, large = base + volume.COUNTED_TAG, base + volume.LARGE_TAG
    first = ops.scene.reader.browser.get(counted, params={"limit": "20"}, extensions=NOT_CONTRACT).json()
    places = "&".join(f"at={wg}.{epoch}.{volume.COUNTED_TAG}" for epoch in range(1, 21))
    both = f"at={wg}.1.{volume.COUNTED_TAG}&at={wg}.1.{volume.LARGE_TAG}"
    found = measure(
        ops,
        monkeypatch,
        {
            "the largest page": f"{counted}?limit={took_part.PAGE_MAX}",
            "the next page": f"{counted}?limit={took_part.PAGE_MAX}&before={first['next_before']}",
            "more tasks than are merged": f"{large}?limit={took_part.PAGE_MAX}",
            "two places with more": f"{ROUTE}?{both}&limit={took_part.PAGE_MAX}",
            "across 20 epochs": f"{ROUTE}?{places}&limit={took_part.PAGE_MAX}",
        },
        "pr-involvement",
    )
    assert {name: answer["total"] for name, answer in found.items()} == {
        "the largest page": volume.COUNTED,
        "the next page": volume.COUNTED,
        "more tasks than are merged": volume.TASKS,
        "two places with more": None,
        "across 20 epochs": volume.COUNTED,
    }
    exact = owner.execute(
        "SELECT task_id::text FROM hub.pr_involvement WHERE wg_id = %s AND tag = %s GROUP BY task_id"
        " ORDER BY max(at) DESC, task_id DESC LIMIT %s",
        (wg, volume.COUNTED_TAG, 2 * took_part.PAGE_MAX),
    ).fetchall()
    pages = [item["task_id"] for case in ("the largest page", "the next page") for item in found[case]["tasks"]]
    assert pages == [row[0] for row in exact]
    name(ops, migrated_db, [(1, volume.COUNTED_TAG), (1, volume.LARGE_TAG)])
    path = f"{ROUTE}?{both}&limit={took_part.PAGE_MAX}"
    [one] = measure(ops, monkeypatch, {"two places named as one": path}, "pr-involvement").values()
    apart = found["two places with more"]
    assert (one["total"], one["tasks"], one["next_before"]) == (volume.TASKS, apart["tasks"], apart["next_before"])
    # a row that comes into the largest pull request: the statement with its commit, which keeps the stored part
    took = []
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
        for (task,) in exact:
            started = time.perf_counter()
            writer.execute(
                "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)"
                " SELECT %s, wg_id, epoch, tag, task_id, %s, 'asked', sealed, now(), now() FROM hub.pr_involvement"
                " WHERE wg_id = %s AND epoch = 1 AND tag = %s AND task_id = %s LIMIT 1",
                (uuid7(ops.hub.clock()), ops.scene.writer.id, wg, volume.LARGE_TAG, task),
            )
            took.append((time.perf_counter() - started) * 1000)
    print(f"ms a row comes into the largest pull request: max {max(took):.1f}")
    assert max(took) < BOUND_MS


@pytest.mark.timing
def test_a_pull_request_of_many_reviews_and_epochs_stays_below_the_maximum(
    ops: Ops,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _session = ops.session()
    volume.took_part(owner, source)
    quiet(migrated_db, *TOOK_PART)
    name(ops, migrated_db, [(epoch, volume.REVIEWED_TAG) for epoch in range(1, same.PLACES_MAX + 1)])
    wg, limit = ops.scene.wg, took_part.PAGE_MAX
    one = f"/v1/workgroups/{wg}/pr-involvement/1/{volume.REVIEWED_TAG}?limit={limit}"
    every = [f"{wg}.{epoch}.{volume.REVIEWED_TAG}" for epoch in range(1, who.PLACES_POSTED + 1)]
    counted = [f"{wg}.{epoch}.{volume.COUNTED_TAG}" for epoch in range(1, who.PLACES_POSTED + 1)]
    named = "&".join(f"at={place}" for place in every[: who.PLACES_MAX])
    found = measure(
        ops,
        monkeypatch,
        {
            "the reviews of one epoch": one,
            "the reviews of every epoch": f"{ROUTE}?{named}&limit={limit}&made=1",
            "the reviews among a thousand epochs": {"at": every, "limit": limit, "made": True},
            "the most tasks among a thousand epochs": {"at": counted, "limit": limit, "made": True},
            "the same, the oldest first": {"at": counted, "limit": limit, "sort": "oldest"},
            "who made it alone": {"at": counted, "limit": 0, "made": True},
        },
        "pr-involvement",
    )
    assert [answer["total"] for answer in found.values()] == [*[volume.REVIEWING] * 3, *[volume.COUNTED] * 3]
    # the reviews of one tag are more than the hub reads of it
    (most,) = owner.execute(
        "SELECT count(*) FROM hub.pr_involvement WHERE wg_id = %s AND epoch = 1 AND tag = %s AND role = 'reviewed'",
        (wg, volume.REVIEWED_TAG),
    ).fetchall()[0]
    assert most == volume.REVIEWS > took_part.REVIEWS_READ
    asked, posted = found["the reviews of every epoch"], found["the reviews among a thousand epochs"]
    assert asked == posted
    assert [item["epoch"] for item in posted["made"]] == list(range(1, volume.REVIEW_EPOCHS + 1))
    first = owner.execute(
        "SELECT min(at) FROM hub.pr_involvement WHERE wg_id = %s AND tag = %s AND role = 'reviewed'",
        (wg, volume.REVIEWED_TAG),
    ).fetchall()[0][0]
    assert posted["first_review_at"] == format_time(first)


@pytest.mark.timing
def test_a_thousand_places_nobody_named_as_one_stay_below_the_maximum(
    ops: Ops,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As many places as a request takes, each with other tasks and all with the same ones: the time of a page must not
    grow with the square of the places."""
    source, _session = ops.session()
    volume.spread(owner, source)
    quiet(migrated_db, *TOOK_PART)
    wg, limit = ops.scene.wg, took_part.PAGE_DEFAULT
    assert volume.SPREAD_EPOCHS == who.PLACES_POSTED
    for case, tag, epochs in (
        ("other tasks under 1000 epochs", volume.OWN_TAG, volume.SPREAD_EPOCHS),
        ("the same tasks under 200 epochs", volume.SHARED_TAG, 200),
        ("the same tasks under 1000 epochs", volume.SHARED_TAG, volume.SPREAD_EPOCHS),
    ):
        exact = [
            row[0]
            for row in owner.execute(
                "SELECT task_id::text FROM hub.pr_involvement WHERE wg_id = %s AND tag = %s AND epoch <= %s"
                " GROUP BY task_id ORDER BY max(at) DESC, task_id DESC",
                (wg, tag, epochs),
            ).fetchall()
        ]
        places = [f"{wg}.{epoch}.{tag}" for epoch in range(1, epochs + 1)]
        for sort, order in (("newest", exact), ("oldest", exact[::-1])):
            body = {"at": places, "limit": limit, "sort": sort}
            [first] = measure(ops, monkeypatch, {f"{case}, {sort} first": body}, "pr-involvement").values()
            after = {**body, "before": first["next_before"]}
            [second] = measure(ops, monkeypatch, {f"{case}, {sort} first, next": after}, "pr-involvement").values()
            assert [item["task_id"] for page in (first, second) for item in page["tasks"]] == order[: 2 * limit]
            assert (first["total"], second["total"]) == (None, None)


@pytest.mark.timing
def test_every_page_of_the_ci_runs_of_a_task_stays_below_the_maximum(
    ops: Ops,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _session = ops.session()
    volume.ci_events(owner, source, ops.device.id)
    with migrated_db.admin() as admin, admin.transaction():
        volume.ci_waits(admin, source, ops.hub.clock())
    quiet(migrated_db, "hub.task", "hub.event", "hub.ci_head", "hub.ci_check", "hub.ci_placement")
    base = f"/v1/tasks/{source}/ci-runs"
    first = ops.scene.reader.browser.get(base, params={"limit": "20"}, extensions=NOT_CONTRACT).json()
    turned = {"limit": "20", "sort": "oldest"}
    oldest = ops.scene.reader.browser.get(base, params=turned, extensions=NOT_CONTRACT).json()
    largest = f"{base}?limit={ci_runs.PAGE_MAX}&events={ci_runs.EVENTS_MAX}"
    waiting = f"{base}?limit=1&events=1"
    [(deep,)] = owner.execute(
        "SELECT p.id::text FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id"
        " JOIN hub.ci_head h ON h.id = c.head_id WHERE h.task_id = %s ORDER BY p.priority, p.created_at, p.id"
        " OFFSET %s LIMIT 1",
        (source, volume.WAITING_OWN * volume.WAITING_CHECKS - waits.WAITING_PAGE - 1),
    ).fetchall()
    # a task without a waiting check beside the whole queue of the others; first, since the newest answer is the one the
    # response-time list gets (`scripts/measure_response_time.py`), and that has to be a page with waiting checks
    [(other,)] = owner.execute("SELECT id::text FROM hub.task WHERE id <> %s ORDER BY id LIMIT 1", (source,)).fetchall()
    none = measure(ops, monkeypatch, {"no check waits": f"/v1/tasks/{other}/ci-runs?limit=1&events=1"}, "ci-runs")
    assert none["no check waits"]["waiting"] == []
    found = measure(
        ops,
        monkeypatch,
        {
            "the default page": base,
            "the largest page": largest,
            "the next page": f"{largest}&before={first['next_before']}",
            "the checks that wait": waiting,
            "the next checks that wait": f"{waiting}&waiting_before={first['waiting_next_before']}",
            "the last checks that wait": f"{waiting}&waiting_before={deep}",
            "the checks of a run that wait": f"{waiting}&waiting_run={first['waiting'][0]['run']}",
            "the oldest first": f"{largest}&sort=oldest",
            "the next page, the oldest first": f"{largest}&sort=oldest&before={oldest['next_before']}",
        },
        "ci-runs",
    )
    for name, answer in found.items():
        assert len(answer["waiting"]) == waits.WAITING_PAGE
        assert (answer["waiting_next_before"] is None) == (name == "the last checks that wait"), name
        assert {len(item["devices"]) for item in answer["waiting"]} == {volume.WAITING_DEVICES}
        assert answer["total"] == ci_runs.RUNS_COUNTED + 1
        assert all(run["events_total"] == volume.EVENTS_PER_RUN for run in answer["runs"])
    assert found["the next page"]["runs"][0]["run"] < first["runs"][-1]["run"]
    assert found["the oldest first"]["runs"][0]["run"] < found["the next page"]["runs"][-1]["run"]
    assert found["the next page, the oldest first"]["runs"][0]["run"] > oldest["runs"][-1]["run"]
    wg, run, size = ops.scene.wg, first["waiting"][0]["run"], waits.WAITING_PAGE
    assert waiting_read(owner, waits._FIRST, task=other, wg=wg) == 0  # never the queue of the whole hub
    assert waiting_read(owner, waits._FIRST, task=source, wg=wg) == size + 1
    assert waiting_read(owner, waits._NEXT, task=source, wg=wg, before=deep) == size
    of_run = explained(owner, waits._RUN_FIRST, task=source, wg=wg, run=run)
    assert "ci_placement_check" in of_run, of_run
    assert "Seq Scan on ci_" not in of_run, of_run
    # one task bears the whole queue: the most checks a page can be picked from
    with migrated_db.admin() as admin, admin.transaction():
        volume.ci_waits_of_one(admin, source)
    quiet(migrated_db, "hub.ci_head", "hub.ci_check", "hub.ci_placement")
    whole = volume.WAITING_HEADS * volume.WAITING_CHECKS
    queue = owner.execute("SELECT id::text FROM hub.ci_placement ORDER BY priority, created_at, id").fetchall()
    assert len(queue) == whole
    last = queue[whole - waits.WAITING_PAGE - 1][0]
    alone = measure(
        ops,
        monkeypatch,
        {
            "the last of a whole queue": f"{waiting}&waiting_before={last}",
            "the first of a whole queue": waiting,
        },
        "ci-runs",
    )
    assert alone["the first of a whole queue"]["waiting_next_before"] == queue[waits.WAITING_PAGE - 1][0]
    assert alone["the last of a whole queue"]["waiting_next_before"] is None
    assert [len(answer["waiting"]) for answer in alone.values()] == [waits.WAITING_PAGE] * 2
    # each page reads its own rows alone, the first one, one in the middle and the last one
    assert waiting_read(owner, waits._FIRST, task=source, wg=wg) == size + 1
    assert waiting_read(owner, waits._NEXT, task=source, wg=wg, before=queue[whole // 2][0]) == size + 1
    assert waiting_read(owner, waits._NEXT, task=source, wg=wg, before=last) == size


@pytest.mark.timing
def test_a_check_comes_into_a_long_queue_within_the_maximum(
    ops: Ops,  # noqa: F811
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
) -> None:
    """The insert of the job `cicontrol.plan` with the trigger that keeps the task, beside the whole queue."""
    source, session = ops.session()
    now = ops.hub.clock()
    with migrated_db.admin() as admin, admin.transaction():
        volume.ci_waits(admin, source, now)
    added = owner.execute(
        "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds, n, attempt,"
        f" held, state, not_before, created_at) SELECT {volume.V7}, h.id, h.org_id, 'added-' || k, 0, 'make check',"
        " '.', 1, 600, 1, 1, false, 'queued', %s, %s FROM (SELECT id, org_id FROM hub.ci_head WHERE task_id = %s"
        " ORDER BY id LIMIT 1) h, generate_series(1, %s::integer) k RETURNING id",
        (now, now, source, CALLS),
    ).fetchall()
    quiet(migrated_db, "hub.ci_head", "hub.ci_check", "hub.ci_placement")
    took = []
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
        for (check,) in added:
            values = (uuid7(now), check, session, ops.scene.wg, 1, 2, now)
            started = time.perf_counter()
            writer.execute(store.QUEUE, values)
            took.append((time.perf_counter() - started) * 1000)
    print(f"ms a check comes into the queue: max {max(took):.1f}, median {sorted(took)[CALLS // 2]:.1f}")
    assert max(took) < BOUND_MS
    kept = "SELECT count(*), count(*) FILTER (WHERE task_id = %s) FROM hub.ci_placement WHERE check_id = ANY(%s)"
    assert owner.execute(kept, (source, [check for (check,) in added])).fetchone() == (CALLS, CALLS)


def explained(owner: psycopg.Connection[Any], statement: str, **given: Any) -> str:
    """How PostgreSQL ran this statement of the waiting checks."""
    given["count"] = waits.WAITING_PAGE + 1
    if "before" in given:
        given["priority"], given["asked_at"] = owner.execute(waits._PLACE, given).fetchall()[0]
    return "\n".join(str(row[0]) for row in owner.execute(f"EXPLAIN (ANALYZE) {statement}", given).fetchall())


def waiting_read(owner: psycopg.Connection[Any], statement: str, **given: Any) -> int:
    """The waiting checks the page read from the index of its task, and that it dropped none of them."""
    plan = explained(owner, statement, **given)
    read = re.search(r"ci_placement_waiting on ci_placement p .*actual .*rows=(\d+)", plan)
    assert read is not None, plan
    assert "Rows Removed by Filter" not in plan, plan
    assert "Seq Scan on ci_" not in plan, plan
    return int(read[1])
