"""The open pull requests of one responsible person answer within the maximum (KONZEPT E-87, ADR-1191 section 6;
contracts/changes/PULLS-ONE-PAGE.md): `GET /v1/workgroups/{wg}/pr-links?state=open&person=<user>` as the one page "Pull
Requests" reads it while a person is chosen - its first page with `counts` and `stale_people`, and every further page
of that person's list -, on the volume of `test_pr_stale_people_timing` (620 open links of which 400 are older than 24
hours, over 1000 tasks of several persons and agents, beside 6000 links that ended); and
`GET .../pr-links?state=obligation&person=<user>`, every page of each person's list of open obligations, on the volume
of `test_merge_obligations_timing`. These are the only lists that take `person`.

Each request is measured once, from the client's call to its answer through the hub app, and every single one must
hold the bound - no percentile and no second round (ADR-1191 section 2); one warm-up read per person is checked and not
measured. The hub's own recording of every statement of the measured requests (`agent_hub.http.timing`) must hold the
bound as well, and the test prints the figures a pull request names: the requests, the slowest request and the slowest
statement with its text. The unfiltered first page is measured beside it, the figure before the change. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, held_open, link_pass
from tests.platform.hub.contexts.test_merge_obligations_timing import LIMIT as OBLIGATIONS_LIMIT
from tests.platform.hub.contexts.test_merge_obligations_timing import LINKS, OPEN_EVERY
from tests.platform.hub.contexts.test_merge_obligations_timing import SEEDED as OBLIGATIONS_SEEDED
from tests.platform.hub.contexts.test_merge_obligations_timing import seed as obligations_seed
from tests.platform.hub.contexts.test_pr_stale_people_timing import OLD, OPEN, SEEDED, seed
from tests.platform.hub.quiet import quiet

BOUND_MS = maximum.of_ms("GET /v1/workgroups/{wg}/pr-links")
RUNS = 20
"""Measured first pages per person."""
LIMIT = 25
"""Rows per page of the paged reads (smaller than the web client's pages, so a person's list has more pages)."""
ROUTE = "GET /v1/workgroups/{wg}/pr-links"


@pytest.mark.timing
def test_the_open_pull_requests_of_one_person_answer_within_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = checkpoints.scene
    # the seed writes as the owner of the tables, outside the hub's pool: its bulk statements are no hub statements
    # (`tests/platform/hub/statement_budget.py` holds every statement of the hub's pool to the bound)
    with monkeypatch.context() as seeding:
        seeding.setattr(checkpoints.outbox.desk, "execute", lambda query, *params: owner.execute(query, params))
        seed(checkpoints)
    link_pass(checkpoints)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def read(params: dict[str, str]) -> tuple[dict[str, Any], float]:
        start = time.perf_counter()
        response = scene.reader.browser.get(path, params=params, extensions=NOT_CONTRACT)
        took = (time.perf_counter() - start) * 1000
        assert response.status_code == 200, response.text
        return dict(response.json()), took

    # the warm-up, not measured: the unfiltered first page names every person, and each person's first page counts
    # exactly that person's part of it
    every, _took = read({"state": "open"})
    assert (every["counts"]["open"], every["counts"]["stale"]) == (OPEN, OLD)
    persons = [item["person_id"] for item in every["stale_people"]]
    assert len(persons) > 2
    # the open links per person of the filter at the top of the page, from the same rows (no statement more)
    assert sum(item["count"] for item in every["open_people"]) == OPEN
    for item in every["stale_people"]:
        own, _took = read({"state": "open", "person": item["person_id"]})
        assert own["counts"]["stale"] == item["count"]
        assert own["stale_people"] == [item]
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: list[float] = []
    before: list[float] = []
    for person in persons:
        for _ in range(RUNS):
            took.append(read({"state": "open", "person": person})[1])
        before.append(read({"state": "open"})[1])
    pages: list[float] = []
    for person in persons:
        cursor: str | None = None
        while True:
            params = {"state": "open", "person": person, "limit": str(LIMIT), **({"cursor": cursor} if cursor else {})}
            answer, ms = read(params)
            pages.append(ms)
            assert {row["person_id"] for row in answer["items"]} <= {person}
            cursor = answer["next_cursor"]
            if cursor is None:
                break
    statements = [kept for kept in figures.snapshot().statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    # the figures of the pull request's text and the hub call inventory
    print(
        f"{ROUTE}?state=open&person: {len(took)} first pages of {len(persons)} persons, slowest {max(took):.1f} ms;"
        f" {len(pages)} pages of {LIMIT}, slowest {max(pages):.1f} ms; without person {len(before)} first pages,"
        f" slowest {max(before):.1f} ms; {sum(kept.count for kept in statements)} statements, the longest"
        f" {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
    )
    assert max(took) <= BOUND_MS, f"a first page of one person took {max(took):.1f} ms ({sorted(took)})"
    assert max(pages) <= BOUND_MS, f"a page of one person took {max(pages):.1f} ms ({sorted(pages)})"
    assert max(before) <= BOUND_MS, f"a first page without person took {max(before):.1f} ms ({sorted(before)})"
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"


OWED_RUNS = 20
"""Reads of every page of one person's list of open obligations, per person."""


@pytest.mark.timing
def test_the_open_obligations_of_one_person_answer_within_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`GET /v1/workgroups/{wg}/pr-links?state=obligation&person=<user>` as the one page reads it, on the volume of
    `test_merge_obligations_timing.py` (6000 links of 2000 tasks, an obligation for every merged link, one in fifteen
    still open, 20,000 obligations of other workgroups): every page of the list of each person - the writer who opened
    the tasks, the reader to whom every third task is assigned, and a user without a task - measured once each, every
    request and every statement held to the maximum; the list of every person without `person` beside it, the figure
    before the change. The persons' lists are exactly the whole list split by the hub's rule."""
    scene = checkpoints.scene
    obligations_seed(checkpoints, owner, [])
    owner.execute(
        "UPDATE hub.task SET assignee_id = %s WHERE id IN (SELECT id FROM seeded_task WHERE n %% 3 = 0)",
        (scene.reader.id,),
    )
    held_open(checkpoints)
    link_pass(checkpoints)
    quiet(migrated_db, *OBLIGATIONS_SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def pages(query: dict[str, str]) -> tuple[list[dict[str, Any]], list[float]]:
        """Every page of a list: its rows and the time of each request in ms."""
        rows: list[dict[str, Any]] = []
        took: list[float] = []
        cursor: str | None = None
        while True:
            params = {**query, "limit": str(OBLIGATIONS_LIMIT), **({"cursor": cursor} if cursor else {})}
            start = time.perf_counter()
            response = scene.reader.browser.get(path, params=params, extensions=NOT_CONTRACT)
            took.append((time.perf_counter() - start) * 1000)
            assert response.status_code == 200, response.text
            answer = response.json()
            rows += answer["items"]
            cursor = answer["next_cursor"]
            if cursor is None:
                return rows, took

    nobody = str(uuid7())
    persons = [scene.writer.id, scene.reader.id, nobody]
    # the warm-up, not measured: the persons' lists are the whole list split by the hub's rule
    whole, _took = pages({"state": "obligation"})
    assert len(whole) == (LINKS // 2) // OPEN_EVERY
    split = {person: pages({"state": "obligation", "person": person})[0] for person in persons}
    assert sorted(row["tag"] for rows in split.values() for row in rows) == sorted(row["tag"] for row in whole)
    assert split[scene.reader.id]
    assert split[scene.writer.id]
    assert not split[nobody]
    for person, rows in split.items():
        assert {row["person_id"] for row in rows} <= {person}
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: list[float] = []
    before: list[float] = []
    for _ in range(OWED_RUNS):
        for person in persons:
            took += pages({"state": "obligation", "person": person})[1]
        before += pages({"state": "obligation"})[1]
    statements = [kept for kept in figures.snapshot().statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    print(
        f"{ROUTE}?state=obligation&person: {len(took)} pages of {len(persons)} persons, slowest {max(took):.1f} ms;"
        f" without person {len(before)} pages, slowest {max(before):.1f} ms; {sum(kept.count for kept in statements)}"
        f" statements, the longest {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
    )
    assert max(took) <= BOUND_MS, f"a page of one person's obligations took {max(took):.1f} ms ({sorted(took)})"
    assert max(before) <= BOUND_MS, f"a page of the obligations took {max(before):.1f} ms ({sorted(before)})"
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
