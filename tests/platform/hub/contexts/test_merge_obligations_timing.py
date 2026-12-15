"""ADR-1191 section 6 (owner rule of 2026-12-14, "ein api call bei agent hub darf nie länger brauchen als 100ms"): the
two hub calls ADR-1153 adds to or changes answer every single request within 100 ms at a volume like production's.

- `POST /v1/device/pr-outcomes` (`agent_hub.tasks.completion.report` with `agent_hub.tasks.obligations`): a page of
  `MAX_ITEMS` (50) merged items of `REPORT_TASKS` tasks, each with its review facts, under the task locks - the first
  report of a page (it records each merge, opens the obligations and keeps the facts) and the same page again (the
  device asks again for a task that stays open). Each page reports every pull request of its tasks, so each task is
  judged to the end of the rule (its obligations, `obligations.holds`).
- `GET /v1/workgroups/{wg}/pr-links` (`agent_hub.contexts.store.list_links` with `obligations.views`): every page of
  the whole list and every page of `?state=obligation` (`obligations.OPEN_FILTER`).

The volume is that of the largest workgroup with every merge of it owing something (the worst case of ADR-1153):
`LINKS` links of `TASKS` tasks, an obligation for every merged link (`OPEN_EVERY`: one in fifteen still open, the
others met with four steps), a third of them opened from a core pull request and attached (`linked`), the review facts
of every merged link, 50,000 core pull requests of 50 core repositories, and `NOISE` obligations of other workgroups.

Each request is measured on its own, from the client's call to its answer through the hub app (signature and rights,
the worker thread, every statement, the JSON answer; the client's contract check is left out, it is no part of the
hub), and every single one must hold the bound - no percentile (ADR-1191 section 2). The statements are inside that
time, so none of them exceeds it either. A round slowed by the other workers of the parallel CI run is measured again,
at most `ROUNDS` rounds; the bound of each round is unchanged. Marked `timing`: CI runs it without coverage tracing
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.tasks import completion
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints

BOUND_MS = 100.0
ROUNDS = 3
LINKS = 6000
"""The links the workgroup ever had (as `test_pr_links_timing`)."""
TASKS = 2000
OPEN_EVERY = 15
"""One obligation in `OPEN_EVERY` is open; the others are met."""
LINKED_EVERY = 3
"""One obligation in `LINKED_EVERY` was opened from a core pull request and has its link attached (`linked`)."""
NOISE = 20000
"""Obligations of other workgroups, each with four steps and its review facts."""
REPOS, PULLS = 50, 1000
REPORT_TASKS = 25
BATCHES = 8
"""First reports per round, each of `MAX_ITEMS` new links."""
AGAIN = 30
"""Repeated reports of the same page per round."""
LIMIT = 200
PAGE_RUNS = 3
"""Reads of the whole list per round."""
MERGED_AT = "2026-11-30T09:15:00.000Z"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
FACTS = (("ok", "missing"), ("ok", "defects"), ("ok", "clean"), ("stale", "missing"), ("missing", "missing"))
"""The review facts of the items of a report, in turn: every kind of open obligation, and a clean merge."""

SEED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {V7}, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, 'idle', now(), now(), now() FROM generate_series(1, {TASKS});
CREATE TEMP TABLE seeded_task AS SELECT id, row_number() OVER (ORDER BY id) AS n FROM hub.task
  WHERE wg_id = %(wg)s::uuid AND id <> ALL(%(own)s::uuid[]);
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at, outcome_seen_at)
SELECT %(wg)s::uuid, 1, substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'w', t.id, {V7},
  now() - make_interval(secs => i), CASE WHEN i %% 2 = 0 THEN 'merged' WHEN i %% 4 = 1 THEN 'closed' END,
  CASE WHEN i %% 4 <> 3 THEN now() END, CASE WHEN i %% 4 <> 3 THEN now() END
FROM generate_series(1, {LINKS}) i JOIN seeded_task t ON t.n = 1 + i %% {TASKS};
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues, reader, reconcile_seconds)
SELECT {V7}, %(org)s::uuid, 'dfxswiss/repo-' || r, now(), now(), 0, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at, written_by,
  merged_at)
SELECT {V7}, %(org)s::uuid, r.id, n, 'Pull ' || n, 'author', false, ARRAY['label'], 'merged', 'develop',
  'feature-' || n, repeat('b', 40), now(), now(), 'clean', repeat('b', 40), 'success', 'waiting', true, false, false,
  now(), 'reconcile', now()
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n WHERE r.org_id = %(org)s::uuid;
CREATE TEMP TABLE seeded_merge AS SELECT l.epoch, l.tag, l.task_id, row_number() OVER (ORDER BY l.tag) AS n
  FROM hub.pr_link l WHERE l.wg_id = %(wg)s::uuid AND l.outcome = 'merged' AND l.tag LIKE '%%w';
CREATE TEMP TABLE seeded_obligation AS SELECT {V7} AS id, m.*,
  (SELECT r.id FROM hub.core_repo r WHERE r.org_id = %(org)s::uuid ORDER BY r.full_name OFFSET m.n %% {REPOS} LIMIT 1)
    AS repo_id FROM seeded_merge m;
INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, repo_id, number, opened_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, task_id, CASE WHEN n %% {LINKED_EVERY} <> 0 THEN epoch END,
  CASE WHEN n %% {LINKED_EVERY} <> 0 THEN tag END, CASE WHEN n %% {LINKED_EVERY} = 0 THEN repo_id END,
  CASE WHEN n %% {LINKED_EVERY} = 0 THEN 1 + n END, now() - make_interval(secs => n)
FROM seeded_obligation;
INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2, epoch, tag)
SELECT id, 1, now(), 'facts', 'device', 'ok', 'missing', NULL, NULL FROM seeded_obligation
UNION ALL SELECT id, 2, now(), 'linked', NULL, NULL, NULL, epoch, tag FROM seeded_obligation
  WHERE n %% {LINKED_EVERY} = 0
UNION ALL SELECT id, 3, now(), 'instructed', NULL, NULL, NULL, NULL, NULL FROM seeded_obligation
  WHERE n %% {OPEN_EVERY} <> 0
UNION ALL SELECT id, 4, now(), 'facts', 'device', 'ok', 'clean', NULL, NULL FROM seeded_obligation
  WHERE n %% {OPEN_EVERY} <> 0
UNION ALL SELECT id, 5, now(), 'met', NULL, NULL, NULL, NULL, NULL FROM seeded_obligation WHERE n %% {OPEN_EVERY} <> 0;
INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2)
SELECT %(wg)s::uuid, epoch, tag, 1, now(), 'ok', 'missing' FROM seeded_merge
UNION ALL SELECT %(wg)s::uuid, epoch, tag, 2, now(), 'ok', 'clean' FROM seeded_merge WHERE n %% {OPEN_EVERY} <> 0;
CREATE TEMP TABLE seeded_noise AS SELECT {V7} AS id, {V7} AS wg_id, i FROM generate_series(1, {NOISE}) i;
INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, opened_at)
SELECT id, {V7}, wg_id, {V7}, 1, substr(md5(i::text), 1, 42) || 'w', now() FROM seeded_noise;
INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2)
SELECT id, s, now(), (ARRAY['facts', 'instructed', 'facts', 'met'])[s], CASE WHEN s IN (1, 3) THEN 'device' END,
  CASE WHEN s IN (1, 3) THEN 'ok' END, CASE s WHEN 1 THEN 'missing' WHEN 3 THEN 'clean' END
FROM seeded_noise CROSS JOIN generate_series(1, 4) s;
INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2)
SELECT wg_id, 1, substr(md5(i::text), 1, 42) || 'w', 1, now(), 'ok', 'clean' FROM seeded_noise;
ANALYZE hub.task, hub.pr_link, hub.core_repo, hub.core_pull, hub.merge_obligation, hub.merge_obligation_step,
  hub.merge_review;
"""


def seed(checkpoints: Checkpoints, owner: psycopg.Connection[Any], own: list[str]) -> None:
    """The workgroup's volume (module docstring) beside the report's own tasks `own`, written and analyzed as the
    owner of the tables (`ANALYZE` needs the owner; what autovacuum does after a load)."""
    scene = checkpoints.scene
    params = {"org": scene.org, "wg": scene.wg, "owner": scene.writer.id, "own": own}
    for statement in SEED.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)


def timed(call: Callable[[], Any]) -> tuple[Any, float]:
    """The answer of one request and its time in ms."""
    start = time.perf_counter()
    answer = call()
    return answer, (time.perf_counter() - start) * 1000


def each_within(measure: Callable[[], float], count: int) -> list[float]:
    """The slowest single request in ms of `count` calls of `measure` (each answers the time of its slowest request),
    per round, until a round has every request within the bound (at most `ROUNDS`; the last entry is the round that
    decides; module docstring)."""
    found: list[float] = []
    for _ in range(ROUNDS):
        found.append(max(measure() for _ in range(count)))
        if found[-1] <= BOUND_MS:
            break
    return found


def tag(number: int) -> str:
    """A tag of a report's link, as the device makes them (43 characters)."""
    return f"r{number:041d}A"


@pytest.mark.timing
def test_a_page_of_merged_pull_requests_with_their_review_facts_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    scene = checkpoints.scene
    per_task = completion.MAX_ITEMS // REPORT_TASKS
    count = ROUNDS * BATCHES + 1
    # every page reports the pull requests of tasks of its own, all of them merged with it
    own = [checkpoints.outbox.session() for _ in range(count * REPORT_TASKS)]
    seed(checkpoints, owner, [task for task, _session in own])
    numbers = range(count * completion.MAX_ITEMS)
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %s, 1, t, k, s, now()"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS u(t, k, s)",
        (
            scene.wg,
            [tag(number) for number in numbers],
            [own[number // per_task][0] for number in numbers],
            [own[number // per_task][1] for number in numbers],
        ),
    )
    owner.execute("ANALYZE hub.task, hub.session, hub.pr_link")
    client = checkpoints.client()
    pages = [
        {
            "items": [
                {
                    "session_id": own[number // per_task][1],
                    "epoch": 1,
                    "tag": tag(number),
                    "outcome": "merged",
                    "at": MERGED_AT,
                    "reviews": dict(zip(("review1", "review2"), FACTS[number % len(FACTS)], strict=True)),
                }
                for number in range(first, first + completion.MAX_ITEMS)
            ]
        }
        for first in range(0, count * completion.MAX_ITEMS, completion.MAX_ITEMS)
    ]

    def post(body: dict[str, Any]) -> float:
        """One report; its time in ms."""
        response, took = timed(lambda: client.post("/v1/device/pr-outcomes", json=body, extensions=NOT_CONTRACT))
        assert response.status_code == 200, response.text
        return took

    # the answer is what the rule asks: every item found, an obligation for every merge whose reviews owe something,
    # each task kept open by it
    answer = client.post("/v1/device/pr-outcomes", json=pages[-1], extensions=NOT_CONTRACT).json()
    assert len(answer["items"]) == completion.MAX_ITEMS
    assert {item["task"]["state"] for item in answer["items"]} == {"open"}
    owed = [item for item in answer["items"] if "obligation" in item]
    assert len(owed) == completion.MAX_ITEMS - completion.MAX_ITEMS // len(FACTS)
    assert {item["obligation"]["state"] for item in owed} >= {"review"}
    assert len(answer["core_repos"]) == REPOS
    fresh = iter(pages[:-1])
    first = each_within(lambda: post(next(fresh)), BATCHES)
    assert first[-1] <= BOUND_MS, f"a first report took {first} ms at the slowest, per round"
    repeated = each_within(lambda: post(pages[-1]), AGAIN)
    assert repeated[-1] <= BOUND_MS, f"a repeated report took {repeated} ms at the slowest, per round"


@pytest.mark.timing
def test_every_page_of_the_pull_requests_with_their_obligations_answers_within_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    scene = checkpoints.scene
    seed(checkpoints, owner, [])
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def read(query: dict[str, str]) -> tuple[list[dict[str, Any]], float]:
        """Every page of the list: its rows and the slowest request in ms."""
        rows: list[dict[str, Any]] = []
        slowest = 0.0
        cursor: str | None = None
        while True:
            params = {**query, "limit": str(LIMIT), **({"cursor": cursor} if cursor else {})}
            response, took = timed(
                functools.partial(scene.reader.browser.get, path, params=params, extensions=NOT_CONTRACT)
            )
            slowest = max(slowest, took)
            assert response.status_code == 200, response.text
            answer = response.json()
            rows += answer["items"]
            cursor = answer["next_cursor"]
            if cursor is None:
                return rows, slowest

    merged = LINKS // 2
    every, _took = read({})
    assert len(every) == LINKS
    assert sum(row["obligation"] is not None for row in every) == merged
    owed, _took = read({"state": "obligation"})
    assert len(owed) == merged // OPEN_EVERY
    assert {row["obligation"]["state"] for row in owed} == {"review"}
    every_page = each_within(lambda: read({})[1], PAGE_RUNS)
    assert every_page[-1] <= BOUND_MS, f"a page of the whole list took {every_page} ms at the slowest, per round"
    owed_page = each_within(lambda: read({"state": "obligation"})[1], PAGE_RUNS)
    assert owed_page[-1] <= BOUND_MS, f"a page of the open obligations took {owed_page} ms at the slowest, per round"
