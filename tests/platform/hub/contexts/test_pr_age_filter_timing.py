"""The workgroup's links of one age answer within the maximum (KONZEPT E-87, ADR-1191 section 6; ADR-1516 section 11,
contracts/changes/PULLS-AGE-FILTER.md): `GET /v1/workgroups/{wg}/pr-links?state=open&age=<age>` - alone and with
`person` - as the one page "Pull Requests" reads it while an age is chosen: its first page with every figure, every
further page, and the first page of one row the filter at the top reads for its numbers per person; and
`?state=obligation&age=<age>` beside it, both with `person` as well: the page starts with the reader and `24h`.

The volume is the one of `test_pr_stale_people_timing` (620 open links of which 400 are older than 24 hours, over 1000
tasks of several persons and agents, beside 6000 links that ended), and every link has `INVOLVED` involvement rows; the
newest one of every second link names its pull request in the clear (`hub.core_pull_task` and a `hub.core_pull` of a
core repository, opened up to two weeks before), so the job `contexts.link_states` stores GitHub's opening for these and
the link's own time for the others.

Each request is measured once, from the client's call to its answer through the hub app, and every single one must
hold the bound - no percentile and no second round (ADR-1191 section 2); a warm-up per age is checked and not measured.
The hub's own recording of every statement of the measured requests (`agent_hub.http.timing`) must hold the bound as
well, and the test prints the figures the pull request and the hub call inventory name. Marked `timing`: it runs
only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
from agent_hub.pulls import age
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, link_pass
from tests.platform.hub.contexts.test_pr_stale_people_timing import ENDED, OPEN, SEEDED, seed
from tests.platform.hub.quiet import quiet

BOUND_MS = maximum.of_ms("GET /v1/workgroups/{wg}/pr-links")
RUNS = 10
"""Measured first pages per age and person."""
LIMIT = 25
"""Rows per page of the paged reads."""
INVOLVED = 8
"""Involvement rows per link."""
ROUTE = "GET /v1/workgroups/{wg}/pr-links"
BODY = "I" * 378 + "Q"


def involve(owner: psycopg.Connection[Any], checkpoints: Checkpoints, rows: int = INVOLVED) -> None:
    """`rows` involvement rows per link of the workgroup, and for every second link a core pull request its newest
    row names in the clear (module docstring)."""
    scene, now = checkpoints.scene, checkpoints.outbox.hub.clock()
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, coordinated)"
        " VALUES (gen_random_uuid(), %s, 'example-org/age-volume', %s, %s, %s, true)",
        (scene.org, now, now, now),
    )
    owner.execute(
        "CREATE TEMP TABLE involved_link AS SELECT row_number() OVER (ORDER BY created_at, tag) AS n, wg_id, epoch,"
        " tag, task_id, created_at FROM hub.pr_link WHERE wg_id = %s",
        (scene.wg,),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT gen_random_uuid(), l.wg_id, l.epoch, l.tag, l.task_id, gen_random_uuid(), 'pushed', %s,"
        " l.created_at + make_interval(mins => k), l.created_at + make_interval(mins => k)"
        " FROM involved_link l, generate_series(1, %s) k",
        (BODY, rows),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, r.id, l.n, 'Pull ' || l.n, 'someone', false, 'open', 'develop',"
        " 'feature-' || l.n, repeat('a', 40), %s - make_interval(hours => (l.n %% 336)::int), %s, 'waiting', true,"
        " false, false, %s, 'reconcile' FROM involved_link l, hub.core_repo r"
        " WHERE r.full_name = 'example-org/age-volume' AND l.n %% 2 = 0",
        (scene.org, now, now, now),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT i.id, %s, r.id, l.n, l.task_id, i.session_id, i.id, 'pushed', 'operation', i.at"
        " FROM involved_link l JOIN hub.core_repo r ON r.full_name = 'example-org/age-volume'"
        " JOIN LATERAL (SELECT id, session_id, at FROM hub.pr_involvement j WHERE j.wg_id = l.wg_id"
        " AND j.epoch = l.epoch AND j.tag = l.tag ORDER BY j.at DESC, j.id DESC LIMIT 1) i ON true WHERE l.n %% 2 = 0",
        (scene.org,),
    )
    owner.execute(  # a link's own name is the pull request it is tied to: any other one says nothing of its state
        "UPDATE hub.pr_link_pull p SET repo = 'example-org/age-volume', number = l.n FROM involved_link l"
        " WHERE p.wg_id = l.wg_id AND p.epoch = l.epoch AND p.tag = l.tag AND l.n %% 2 = 0",
        (),
    )


@pytest.mark.timing
def test_the_links_of_one_age_answer_within_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = checkpoints.scene
    # the seed writes as the owner of the tables, outside the hub's pool: its bulk statements are no hub statements
    with monkeypatch.context() as seeding:
        seeding.setattr(checkpoints.outbox.desk, "execute", lambda query, *params: owner.execute(query, params))
        seed(checkpoints)
    involve(owner, checkpoints)
    link_pass(checkpoints)
    quiet(migrated_db, *SEEDED, "hub.pr_involvement", "hub.core_pull", "hub.core_pull_task", "hub.core_repo")
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def read(params: dict[str, str]) -> tuple[dict[str, Any], float]:
        start = time.perf_counter()
        response = scene.reader.browser.get(path, params=params, extensions=NOT_CONTRACT)
        took = (time.perf_counter() - start) * 1000
        assert response.status_code == 200, response.text
        return dict(response.json()), took

    # the warm-up, not measured: the volume as seeded, and each age keeps fewer links the older it is
    every, _took = read({"state": "open"})
    assert every["counts"]["open"] == OPEN
    assert ENDED > OPEN
    persons = [item["person_id"] for item in every["open_people"]]
    assert len(persons) > 2
    opened = [read({"state": "open", "age": choice})[0]["counts"]["open"] for choice in age.AGES]
    assert OPEN > opened[0] > opened[1] > opened[2] > 0, opened
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    first: list[float] = []
    mine: list[float] = []
    numbers: list[float] = []
    pages: list[float] = []
    owed: list[float] = []
    # a person with an age, for the person of the reader the page's default
    mine_numbers: list[float] = []
    mine_owed: list[float] = []
    for choice in age.AGES:
        for _ in range(RUNS):
            first.append(read({"state": "open", "age": choice})[1])
            numbers.append(read({"state": "open", "age": choice, "limit": "1"})[1])
            owed.append(read({"state": "obligation", "age": choice})[1])
        for person in persons:
            both = {"age": choice, "person": person}
            mine.append(read({"state": "open", **both})[1])
            mine_numbers.append(read({"state": "open", "limit": "1", **both})[1])
            mine_owed.append(read({"state": "obligation", **both})[1])
        cursor: str | None = None
        while True:
            params = {"state": "open", "age": choice, "limit": str(LIMIT), **({"cursor": cursor} if cursor else {})}
            answer, ms = read(params)
            pages.append(ms)
            cursor = answer["next_cursor"]
            if cursor is None:
                break
    statements = [kept for kept in figures.snapshot().statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    print(
        f"{ROUTE}?state=open&age: {len(first)} first pages, slowest {max(first):.1f} ms; with person {len(mine)},"
        f" slowest {max(mine):.1f} ms; figures {len(numbers)}, slowest {max(numbers):.1f} ms; {len(pages)} pages of"
        f" {LIMIT}, slowest {max(pages):.1f} ms; obligations {len(owed)}, slowest {max(owed):.1f} ms;"
        f" with person figures {len(mine_numbers)}, slowest {max(mine_numbers):.1f} ms, obligations {len(mine_owed)},"
        f" slowest {max(mine_owed):.1f} ms; {sum(kept.count for kept in statements)} statements,"
        f" the longest {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
    )
    for name, took in (
        ("first", first),
        ("person", mine),
        ("figures", numbers),
        ("pages", pages),
        ("owed", owed),
        ("figures of a person", mine_numbers),
        ("owed of a person", mine_owed),
    ):
        assert max(took) <= BOUND_MS, f"a read ({name}) took {max(took):.1f} ms ({sorted(took)})"
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
