"""The first page of a workgroup's open pull requests with the old ones per responsible person answers within the
maximum (KONZEPT E-87, ADR-1191; contracts/changes/PR-STALE-BY-PERSON.md): `GET /v1/workgroups/{wg}/pr-links?state=open`
as the page "Pull requests" reads it, on the volume production showed - 620 open links of which 400 are older than 24
hours, over 1000 tasks of several persons and agents, beside 6000 links that ended - and on the same volume the two
writes whose answers name a link's person, a change of its person and a new link of a person (ADR-1191 section 6).

Every single read of a round must stay within the bound (the bound is per request, ADR-1191 section 2); a round slowed
by the other workers of the parallel CI run is measured again, at most three rounds, the bound unchanged. Measured with
the feature on and off, so the figures before and after the feature come from the same test. Marked `timing`: it runs
only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import itertools
import statistics
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto import context
from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.conftest import SWITCHED_OFF, HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, held_open, link_pass
from tests.platform.hub.quiet import quiet

BODY = "S" * 378 + "Q"
"""A sealed body of the contract's form (the hub only checks its form)."""

TASKS = 1000
OPEN, OLD, ENDED = 620, 400, 6000
PERSONS = 6
"""Users who opened tasks besides the scene's two members, whose agents opened some as well."""
WARMUP, RUNS, ROUNDS = 5, 40, 3
BUDGET_MS = maximum.DEFAULT_MS
TAG = "substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A'"
"""The tag of the `i`-th link of `seed`, of the contract's form."""
STORED = ("hub.pr_link_pull", "hub.pr_link_state", "hub.pr_link_figure")
"""The tables of the pull requests read and of the states and figures the lists read."""
SEEDED = ("hub.task", "hub.pr_link", "hub.pr_link_watch", "hub.agent", *STORED)
"""The tables `seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""


def seed(checkpoints: Checkpoints, tag: str = TAG) -> str:
    """`TASKS` tasks - copies of one real task row - opened by the scene's writer and reader, their agents and
    `PERSONS` other users, every fifth with a person of its own; `OPEN` open links over them, the first `OLD` of them
    older than 24 hours, every tenth with a person set by hand; `ENDED` links that ended, half with an outcome, half
    only with the kept state `merged` (the second part of the open filter). `tag` is the SQL of the tag of
    the `i`-th link."""
    scene, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    model = checkpoints.outbox.session()[0]
    for member in (scene.writer.id, scene.reader.id):
        agent_client(hub, UUID(member))
    agents = [str(row[0]) for row in desk.rows("SELECT id FROM hub.agent WHERE user_id IS NOT NULL")]
    owners = [scene.writer.id, scene.reader.id, *agents, *(uuid7() for _ in range(PERSONS))]
    desk.execute(
        "INSERT INTO hub.task SELECT (jsonb_populate_record(NULL::hub.task, to_jsonb(t) || jsonb_build_object("
        "'id', gen_random_uuid(), 'number', NULL, 'request_operation_id', NULL,"
        " 'rank', t.rank || lpad(i::text, 4, '0') || 'z', 'owner_id', (%s::uuid[])[1 + i %% %s],"
        " 'assignee_id', CASE WHEN i %% 5 = 0 THEN (%s::uuid[])[1 + i %% 2] END))).*"
        " FROM hub.task t, generate_series(1, %s) i WHERE t.id = %s",
        owners,
        len(owners),
        [scene.writer.id, scene.reader.id],
        TASKS - 1,
        model,
    )
    tasks = [str(row[0]) for row in desk.rows("SELECT id FROM hub.task WHERE wg_id = %s", scene.wg)]
    now, half = hub.clock(), OPEN + ENDED // 2
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at, outcome, outcome_at,"
        f" outcome_seen_at, assignee_id) SELECT %s, 1, {tag}, (%s::uuid[])[1 + i %% %s], %s,"
        " CASE WHEN i <= %s THEN %s - interval '25 hours' ELSE %s END - make_interval(secs => i),"
        " CASE WHEN i > %s AND i %% 2 = 0 THEN 'merged' WHEN i > %s THEN 'closed' END,"
        " CASE WHEN i > %s THEN %s END, CASE WHEN i > %s THEN %s END,"
        " CASE WHEN i <= %s AND i %% 10 = 0 THEN %s::uuid END"
        " FROM generate_series(1, %s) i",
        scene.wg,
        tasks,
        len(tasks),
        scene.writer.id,
        OLD,
        now,
        now,
        half,
        half,
        half,
        now,
        half,
        now,
        OPEN,
        scene.reader.id,
        OPEN + ENDED,
    )
    desk.execute(
        f"INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at) SELECT %s, 1, {tag},"
        " 'merged', now(), now() FROM generate_series(%s::integer, %s::integer) i",
        scene.wg,
        OPEN + 1,
        half,
    )
    for table in ("hub.task", "hub.pr_link", "hub.pr_link_watch", "hub.agent"):
        desk.execute(f"ANALYZE {table}")
    held_open(checkpoints)
    return model


def measured(read: Callable[[], object]) -> list[float]:
    """The milliseconds of `RUNS` reads after `WARMUP`, in order, of the first round whose slowest read is within the
    bound (at most `ROUNDS`; the last round decides)."""
    timings: list[float] = []
    for _ in range(ROUNDS):
        for _ in range(WARMUP):
            read()
        timings = []
        for _ in range(RUNS):
            start = time.perf_counter()
            read()
            timings.append((time.perf_counter() - start) * 1000)
        if max(timings) <= BUDGET_MS:
            break
    return sorted(timings)


@pytest.fixture
def seeded(checkpoints: Checkpoints, migrated_db: HubDatabase) -> str:
    """`seed` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL, reported with the test, not hub work; the task a session opened."""
    with statement_budget.fixture_setup("seeded"):
        task = seed(checkpoints)
    link_pass(checkpoints)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return task


@pytest.mark.timing
@pytest.mark.parametrize("switches", [None, SWITCHED_OFF], ids=["on", "off"])
@pytest.mark.usefixtures("seeded")
def test_the_first_open_page_with_the_old_ones_per_person_answers_within_the_maximum(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def read() -> dict[str, Any]:
        response = scene.reader.browser.get(path, params={"state": "open"}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = read()
    assert (first["counts"]["open"], first["counts"]["stale"]) == (OPEN, OLD)
    on = "stale_people" in first
    if on:
        assert sum(item["count"] for item in first["stale_people"]) == OLD
        assert len(first["stale_people"]) > 2
    took = measured(read)
    report(f"first open page ({'on' if on else 'off'})", took)
    assert took[-1] <= BUDGET_MS, f"the first open page took up to {took[-1]:.1f} ms"


def report(name: str, took: list[float]) -> None:
    """The figures of a measurement in the test's output (`pytest -s`)."""
    p95 = took[-(-len(took) * 95 // 100) - 1]
    print(f"{name}: p50 {statistics.median(took):.1f} ms, p95 {p95:.1f} ms, max {took[-1]:.1f} ms")


@pytest.mark.timing
@pytest.mark.parametrize("switches", [None, SWITCHED_OFF], ids=["on", "off"])
def test_a_change_of_a_links_person_and_a_new_link_answer_within_the_maximum(
    checkpoints: Checkpoints, seeded: str
) -> None:
    """ADR-1191 section 6: the two writes whose answers name the link's person (`PUT .../assignee`, `POST
    .../pr-links`) on the same volume - each a change (the person set and cleared in turn), each a new link."""
    scene = checkpoints.scene
    # the task a session opened (the copies of `seed` have IDs of another form than a request names)
    task = seeded
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    first = scene.reader.browser.get(path, params={"state": "open"}, extensions=NOT_CONTRACT).json()
    persons = itertools.cycle([scene.reader.id, None])
    numbers = itertools.count(100_000)
    named: list[bool] = []
    added: list[str] = []

    def add() -> None:
        tag = context.pr_link_tag(context.pr_link_key(WK), "o/r", next(numbers))
        body = {"epoch": 1, "tag": tag, "sealed": BODY, "task_id": task}
        response = scene.writer.browser.post(path, json=body, extensions=NOT_CONTRACT)
        assert response.status_code == 201, response.text
        named.append("person_id" in response.json()["link"])
        added.append(tag)

    def change() -> None:
        # a link the writes above added
        response = scene.writer.browser.put(
            f"{path}/1/{added[0]}/assignee", json={"assignee_id": next(persons)}, extensions=NOT_CONTRACT
        )
        assert response.status_code == 200, response.text
        named.append("person_id" in response.json())

    on = "stale_people" in first
    for name, call in (("POST link", add), ("PUT assignee", change)):
        took = measured(call)
        report(f"{name} ({'on' if on else 'off'})", took)
        assert took[-1] <= BUDGET_MS, f"{name} took up to {took[-1]:.1f} ms"
    assert set(named) == {on}
