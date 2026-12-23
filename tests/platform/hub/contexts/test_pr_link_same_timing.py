"""The workgroup's open list with the counted link of each pull request, and the member's route that names the tags of
one pull request, answer within 100 ms (KONZEPT E-87, ADR-1191 section 6; contracts/changes/PR-LINK-SAME.md).

The volume of `test_pr_stale_people_timing` - 620 open links (400 older than 24 hours) over 1000 tasks beside 6000 links
that ended - with 100 of the open links marked with another open link of their pull request (`same_epoch`, `same_tag`),
so the open list counts 520. Measured: the first open page (rows, `counts` with `untold`, `stale_people`,
`open_people`), the same page of one responsible person, and `POST /v1/workgroups/{wg}/pr-links/same` (a mark and an
unchanged repeat in turn). The seed, its marks, the second key epoch and the links the route names are written by the
fixtures `marked` and `pending` before the test's call, as marked fixture setup
(`tests/platform/hub/statement_budget.py`): the test's own bulk SQL, reported with the test when it is slow, not hub
work. Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from agent_hub.crypto import context
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints
from tests.platform.hub.contexts.test_pr_stale_people_timing import (
    BODY,
    BUDGET_MS,
    OLD,
    OPEN,
    SEEDED,
    TAG,
    measured,
    report,
    seed,
)
from tests.platform.hub.quiet import quiet

MARKED = 100
"""Open links marked with the open link before them (`i` even, `i <= 2 * MARKED`): each pair is one pull request."""
PAIRS = 200
"""New pull requests of `pending`, each with a link under epoch 1 and one under epoch 2."""
SECOND_KEY = bytes(range(32, 64))


@pytest.fixture
def marked(checkpoints: Checkpoints, migrated_db: HubDatabase) -> str:
    """`seed` and the marks of `MARKED` open links before the test's call as marked fixture setup, in the shape of
    `test_pr_stale_people_timing.seeded`; the task a session opened."""
    with statement_budget.fixture_setup("marked"):
        task = seed(checkpoints)
        desk, wg = checkpoints.outbox.desk, checkpoints.scene.wg
        desk.execute(
            f"UPDATE hub.pr_link l SET same_epoch = 1, same_tag = m.root FROM (SELECT {TAG} AS tag,"
            f" {TAG.replace('i::text', '(i - 1)::text').replace('(i + 7)', '(i + 6)')} AS root"
            " FROM generate_series(2, %s, 2) i) m WHERE l.wg_id = %s AND l.epoch = 1 AND l.tag = m.tag",
            2 * MARKED,
            wg,
        )
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return task


@pytest.fixture
def pending(checkpoints: Checkpoints, migrated_db: HubDatabase, marked: str) -> list[list[dict[str, Any]]]:
    """On top of `marked`, before the test's call as marked fixture setup: the workgroup's second key epoch and `PAIRS`
    new pull requests of the task, each with two links under epoch 1 and 2 as a person's client stores them; the places
    of each pair."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    pairs: list[list[dict[str, Any]]] = []
    with statement_budget.fixture_setup("pending"):
        desk.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('wg', %s, 2, %s)",
            scene.wg,
            checkpoints.outbox.hub.clock(),
        )
        for number in range(200_000, 200_000 + PAIRS):
            places = []
            for epoch, key in ((1, WK), (2, SECOND_KEY)):
                tag = context.pr_link_tag(context.pr_link_key(key), "o/r", number)
                desk.execute(
                    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, sealed, created_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, now() - make_interval(secs => %s))",
                    scene.wg,
                    epoch,
                    tag,
                    marked,
                    scene.writer.id,
                    BODY,
                    3 - epoch,
                )
                places.append({"epoch": epoch, "tag": tag})
            pairs.append(places)
    quiet(migrated_db, "hub.pr_link", "hub.scope_epoch")
    return pairs


@pytest.mark.timing
def test_the_open_list_of_counted_links_answers_within_100_ms(checkpoints: Checkpoints, marked: str) -> None:
    scene = checkpoints.scene
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def read(**query: str) -> dict[str, Any]:
        response = scene.reader.browser.get(path, params={"state": "open", **query}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = read()
    assert (first["counts"]["open"], first["counts"]["stale"]) == (OPEN - MARKED, OLD - MARKED)
    took = measured(read)
    report("first open page, counted links", took)
    assert took[-1] <= BUDGET_MS, f"the first open page took up to {took[-1]:.1f} ms"
    person = first["open_people"][0]["person_id"]
    took = measured(lambda: read(person=person))
    report("first open page of one person, counted links", took)
    assert took[-1] <= BUDGET_MS, f"the page of one person took up to {took[-1]:.1f} ms"


@pytest.mark.timing
def test_naming_the_tags_of_one_pull_request_answers_within_100_ms(
    checkpoints: Checkpoints, pending: list[list[dict[str, Any]]]
) -> None:
    scene = checkpoints.scene
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    calls = itertools.cycle(range(2))
    current: list[list[dict[str, Any]]] = []
    changed: list[int] = []

    def name() -> None:
        # a mark of a new pull request, then the same request again (nothing to change), in turn
        if next(calls) == 0:
            current[:] = [pending.pop()]
        response = scene.writer.browser.post(f"{path}/same", json={"places": current[0]}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text
        changed.append(response.json()["changed"])

    took = measured(name)
    report("POST pr-links/same", took)
    assert set(changed) == {0, 1}
    assert took[-1] <= BUDGET_MS, f"POST pr-links/same took up to {took[-1]:.1f} ms"
