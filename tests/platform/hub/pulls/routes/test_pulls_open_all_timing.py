"""Every open pull request of the overview repositories answers within the maximum (KONZEPT E-87, ADR-1191 section 6;
ADR-1516 section 10, contracts/changes/PULLS-EVERY-OPEN.md): `GET /v1/orgs/{org}/pulls/open-all` as the one page "Pull
Requests" reads it, at a production-like volume - 7 repositories of the setting with 50 open pull requests each (350:
every state, drafts, release pull requests, linked to tasks of three persons, by their title or to no task) and 2,000
ended ones each (14,000 of closed history), beside 3,000 closed tasks of the persons. Every run of the review columns is
held only by review rows of the source the switch `records_decide` does not count (`SOURCES`), and the test runs with
the switch on and off: each row of a page takes both lookups of `agent_hub.pulls.review_source.hidden` per run. Every
repository has a merge rule for the pull requests of admins on `develop`, so the pass of the job looks up the rule and
the creation of each pull request into it (`agent_hub.automerge.mergerules.FACT` in `agent_hub.pulls.shown.FACTS`).

Measured, `ROUNDS` times each: every page of the feature list in each of the four orders (the "Load all" of the page),
the release list, both kinds in one, a workgroup's, the short pages of 10 rows of a preview, each state, each next
actor, each age of the page's age filter (`24h`, `3d`, `7d`) alone and with each person in the workgroup and `none`,
each person in the workgroup and `none`, and each repository - every single request
through the hub app as a member's signed request, from the client's call to its answer. Every request and every
statement of the route the hub records (`agent_hub.http.timing`) must hold the bound, and so must every statement of a
pass of the job that stores the field `work` (`agent_hub.coordinator.nextstore`), every answer of which changed; the
feature list is read once more while each page of that pass is written and not committed (`beside_the_job`), and two
passes run at once, as two hubs of a deployment do, over empty tables and with every answer changed (`competing`) - no
percentile and no second round (ADR-1191 section 2). The test prints the figures a pull request names: the requests,
the slowest request at the client and at the hub, and the slowest statement with its text. The time of the result of
Review 1 (`nextstep._REVIEWED`) is printed by itself with its volume, in the job and for both states of the switch
(`reviewed`). Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import dataclasses
import functools
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge import review_columns
from agent_hub.coordinator import nextstep, nextstore
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import every, overview, shown
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.decisions import JUDGE, judge, settle
from tests.platform.hub.quiet import quiet

REPOS, OPEN, ENDED, HISTORY = 7, 50, 2000, 3000
ROUNDS = 3
READS = 50
"""How often `reviewed` reads each statement."""
BOUND_MS = maximum.of_ms("GET /v1/orgs/{org}/pulls/open-all")
ROUTE = "GET /v1/orgs/{org}/pulls/open-all"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, reader, reconcile_seconds,
  coordinated)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s, %(now)s, %(now)s, 'ok', 60, true
FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)
SELECT %(org)s, 'example-org/repo-' || r, 'develop', 'review1', 'admins', %(now)s FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, changed_at, ci, mergeable, mergeable_current, review1_result, review1_head_sha,
  review1_on_head, review2_result, review2_head_sha, review2_on_head, class, counted, merge_ready, release, read_at,
  written_by, merged_at, closed_at)
SELECT {V7}, %(org)s, r.id, n,
  CASE WHEN n %% 5 = 0 THEN %(prefix)s || ' - Pull ' || n ELSE 'Pull ' || n END, 'author-' || (n %% 9),
  n %% 7 = 0, ARRAY['label'], CASE WHEN n <= {ENDED} THEN (CASE WHEN n %% 3 = 0 THEN 'closed' ELSE 'merged' END)
  ELSE 'open' END, CASE WHEN n %% 25 = 1 THEN 'staging' ELSE 'develop' END,
  CASE WHEN n %% 25 = 1 THEN 'develop' ELSE 'feature-' || n END, repeat('b', 40),
  %(now)s - make_interval(hours => n %% 900), %(now)s, %(now)s - make_interval(mins => n %% 600),
  (ARRAY['success', 'failure', 'pending', 'none'])[1 + n %% 4], CASE WHEN n %% 11 = 0 THEN 'conflict' ELSE 'clean' END,
  n %% 13 <> 0, CASE WHEN n %% 3 = 0 THEN 'defects' ELSE 'no_defect' END, repeat('b', 40), n %% 2 = 0, 'no_defect',
  repeat('b', 40), n %% 4 = 0, 'waiting', n %% 25 <> 1, n %% 8 = 0 AND n %% 7 <> 0 AND n %% 11 <> 0, n %% 25 = 1,
  %(now)s, 'reconcile', CASE WHEN n <= {ENDED} AND n %% 3 <> 0 THEN %(now)s END,
  CASE WHEN n <= {ENDED} THEN %(now)s END
FROM hub.core_repo r CROSS JOIN generate_series(1, {ENDED + OPEN}) n WHERE r.org_id = %(org)s;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)
SELECT {V7}, %(org)s, %(wg)s, (ARRAY[%(reader)s, %(writer)s, %(admin)s]::uuid[])[1 + g %% 3], 'closed', %(now)s,
  %(now)s, %(now)s, %(now)s FROM generate_series(1, {HISTORY}) g;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
VALUES (%(reader_task)s, %(org)s, %(wg)s, %(reader)s, 'working', %(now)s, %(now)s, %(now)s),
  (%(writer_task)s, %(org)s, %(wg)s, %(writer)s, 'working', %(now)s, %(now)s, %(now)s),
  (%(admin_task)s, %(org)s, %(wg)s, %(admin)s, 'working', %(now)s, %(now)s, %(now)s);
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number,
  (ARRAY[%(reader_task)s, %(writer_task)s, %(admin_task)s]::uuid[])[1 + p.number %% 3], {V7}, 'created', 'operation',
  %(now)s
FROM hub.core_pull p WHERE p.org_id = %(org)s AND p.number %% 5 <> 0 AND p.number %% 4 <> 3;
"""
SUBAGENTS, OPERATIONS, LINKS, CHECKS = 10, 200, 40, 60


def _own(value: str, salt: str) -> str:
    """A UUIDv7 made from the SQL text `value`, the same one in every statement of the seed."""
    return f"overlay(overlay(md5({value} || '{salt}')::uuid::text placing '7' from 15 for 1) placing 'a' from 20 for 1)"


TASK = _own("p.id::text", "task") + "::uuid"
MAIN_TEXT = _own("p.id::text", "main")
OWNED = "hub.core_pull p WHERE p.org_id = %(org)s AND p.state = 'open' AND p.number %% 8 <> 7"
LED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {TASK}, %(org)s, %(wg)s, (ARRAY[%(reader)s, %(writer)s, %(admin)s]::uuid[])[1 + p.number %% 3], 'working',
  %(now)s, %(now)s, %(now)s FROM {OWNED};
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, {TASK}, {MAIN_TEXT}::uuid, {V7}, 'created', 'operation',
  %(now)s - interval '1 hour' FROM {OWNED};
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, n, {TASK}, {MAIN_TEXT}::uuid, {V7}, CASE WHEN n %% 2 = 0 THEN 'pushed' ELSE 'read' END,
  'operation', %(now)s - interval '1 day' FROM generate_series(1, {LINKS}) n CROSS JOIN {OWNED};
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at)
SELECT CASE WHEN s = 0 THEN {MAIN_TEXT}::uuid ELSE {V7} END, {TASK}, %(org)s, %(wg)s, %(writer)s,
  CASE WHEN s > 0 THEN {MAIN_TEXT}::uuid END, least(s, 1),
  CASE WHEN s = 0 AND p.number %% 2 = 0 OR s = 1 AND p.number %% 4 <> 1 THEN 'working' ELSE 'idle' END, %(now)s
FROM generate_series(0, {SUBAGENTS}) s CROSS JOIN {OWNED};
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, n, CASE WHEN n %% 2 = 1 THEN 'working' ELSE 'idle' END, %(now)s, %(now)s
FROM hub.session s CROSS JOIN generate_series(1, 20) n WHERE s.org_id = %(org)s
  AND s.task_id IN (SELECT {TASK} FROM {OWNED});
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,
  finished_at)
SELECT {V7}, %(org)s, %(wg)s, {TASK}, {MAIN_TEXT}::uuid, {V7}, %(writer)s, 'test.run',
  CASE WHEN n = 1 AND p.number %% 3 = 0 THEN 'executing' ELSE 'succeeded' END, %(now)s - make_interval(mins => n),
  CASE WHEN n = 1 AND p.number %% 3 = 0 THEN NULL ELSE %(now)s - make_interval(mins => n - 1) END
FROM generate_series(1, {OPERATIONS}) n CROSS JOIN {OWNED};
INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)
SELECT {TASK}, 'coordinator', 1, 'on', %(writer)s, 'web', %(now)s, jsonb_build_object('step',
  CASE WHEN p.number %% 2 = 1 THEN 'fixing' WHEN p.number %% 4 = 0 THEN 'review_2' ELSE 'review_1' END, 'repo',
  (SELECT r.full_name FROM hub.core_repo r WHERE r.id = p.repo_id), 'number', p.number, 'head', p.head_sha, 'since',
  %(at)s::text, 'carry', repeat('c', 2000), 'order', jsonb_build_object('kind',
  CASE WHEN p.number %% 2 = 1 THEN 'fix_review' WHEN p.number %% 4 = 0 THEN 'review_2' ELSE 'review_1' END, 'at',
  %(at)s::text, 'delivered_at', %(at)s::text, 'session_id', {MAIN_TEXT}),
  'others', (SELECT jsonb_object_agg('example-org/old#' || n,
  jsonb_build_object('step', 'closed', 'repo', 'example-org/old', 'number', n, 'carry', repeat(md5(n::text), 60)))
  FROM generate_series(1, 20) n)) FROM {OWNED};
INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at)
VALUES (%(wg)s, %(org)s, true, %(admin)s, %(now)s);
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id,
  completed_at, read_at)
SELECT {V7}, %(org)s, r.id, repeat('b', 40), 'check_run', 'CI', 'check-' || n, 'completed', 'success', n, %(now)s,
  %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(1, {CHECKS}) n WHERE r.org_id = %(org)s;
"""
"""The work the job of the field `work` reads (ADR-3368): seven in eight open pull requests have a task of their own
that leads them, with a kept state of 20 further pull requests, links to 40 ended ones, a main session, 10 subagents
with 20 state changes each and 200 operations, one of which ended in each of the last minutes, so nearly each row of a
page is another task. Every second main session and one subagent of most tasks run. Every second task has a delivered
fix job, which the machine orders again when nobody works on it, so its ended work and the 60 check runs of its head
are read too; every fourth one waits for a delivered Review 2, so the time of the result of Review 1 is read. Each main
session created its pull request before its job was delivered and its subagents after it, so a running subagent counts
as started for a fix job, which waits for it (`agent_hub.coordinator.store.Touches.fixes`, ADR-4700 point 8)."""
RESULTS = (
    "CROSS JOIN LATERAL (VALUES (1, p.review1_result), (2, p.review2_result)) v(run, result) WHERE p.org_id = %(org)s"
)
"""Each run of the review columns of every pull request `p` with its result."""
COMMENTS = f"""
INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, p.number * 10 + v.run, v.run, p.head_sha, v.result,
  CASE WHEN v.result = 'defects' THEN 1 ELSE 0 END, p.author, p.changed_at, p.changed_at
FROM hub.core_pull p {RESULTS}
"""
"""The review comment of each run of the review columns at the head of every pull request; at the pull request's
`changed_at`, so the trigger `core_review_changed` changes no age of the page."""
RECORDS = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, 'review', p.head_sha, {V7}, {V7}, p.changed_at, v.run, 1,
  ARRAY['model-a'], CASE WHEN v.result = 'defects' THEN 1 ELSE 0 END, 0, 0
FROM hub.core_pull p {RESULTS};
INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, x.org_id, x.repo_id, x.number, x.id, x.run, x.head_sha,
  CASE WHEN x.blockers > 0 THEN 'defects' ELSE 'no_defect' END, x.blockers, p.author, x.at, x.at
FROM hub.pull_record x JOIN hub.core_pull p ON p.repo_id = x.repo_id AND p.number = x.number
WHERE x.org_id = %(org)s AND x.kind = 'review'
"""
"""The review record of each run of the review columns at the head of every pull request with its review row, as
`agent_hub.records.store.decide_review` writes it."""
SOURCES = {True: COMMENTS, False: RECORDS}
"""The review rows of the source the switch `records_decide` does not count, by its state: every run of the review
columns is held by them only, so each row of a page takes both lookups of `review_source.hidden` per run, the most a
page reads for its reviews."""
SEEDED = (
    "hub.core_repo",
    "hub.core_merge_rule",
    "hub.core_pull",
    "hub.core_pull_decision",
    "hub.task",
    "hub.core_pull_task",
    "hub.core_check",
    "hub.core_review",
    "hub.pull_record",
    "hub.session",
    "hub.session_transition",
    "hub.operation",
    "hub.task_mode",
    "hub.wg_hub_leads",
)
ANALYZE = "ANALYZE " + ", ".join(SEEDED)
"""The tables `SEED`, `LED` and `SOURCES` fill, quieted before the first timed call (`tests/platform/hub/quiet.py`,
CONTRIBUTING)."""
STORED = ("hub.core_pull_shown", "hub.core_pull_figure", "hub.core_pull_person_figure", "hub.core_pull_counted")
"""What the job stores and the list reads."""
SETTING = [f"example-org/repo-{r}" for r in range(1, REPOS + 1)]


def seed(desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, records: bool) -> dict[str, str]:
    """The volume of the module docstring with the review rows of the source `records_decide` does not count while it
    is `records` (`SOURCES`), and the setting of its 7 repositories; the three persons by name."""
    scene = desk.scene
    titled = "abcdef01-0000-7000-8000-000000000001"
    people = {"reader": str(scene.reader.id), "writer": str(scene.writer.id), "admin": str(scene.admin.id)}
    params = {
        "org": scene.org,
        "wg": scene.wg,
        "now": desk.hub.clock(),
        "prefix": titled[:8],
        "reader_task": titled,
        "writer_task": "abcdef02-0000-7000-8000-000000000002",
        "admin_task": "abcdef03-0000-7000-8000-000000000003",
        **people,
    }
    params["at"] = format_time(desk.hub.clock() - timedelta(minutes=5))
    for statement in (SEED + LED + SOURCES[records]).split(";"):
        if statement.strip():
            owner.execute(statement, params)
    owner.execute(JUDGE, judge(desk.hub.clock()))  # the hub's merge decision of every pull request
    settle(owner, desk.hub.clock(), records=records)  # and what then holds each
    owner.execute(ANALYZE)
    assert scene.admin.browser.put(f"/v1/orgs/{scene.org}/pull-overview", json={"repos": SETTING}).status_code == 200
    assert stored(desk) == REPOS * OPEN
    # the seed's checkpoints and autovacuum before the first timed call
    quiet(migrated_db, *SEEDED, *STORED)
    return people


def stored(desk: Desk) -> int:
    """One pass of the job that stores the field `work`, its statements under its own name as in the hub."""
    pass_ = timing.owned("job", nextstore.JOB.name, nextstore.run_job)
    return pass_(desk.hub.app.state.hub)


Pages = tuple[list[dict[str, Any]], int, list[float]]
"""One list read to its end: its rows, its total and the time of each request in ms."""


FORMER = {"former": "true"}
"""Marks a list of `lists` a client from before `form` reads."""


def pages_of(desk: Desk, query: dict[str, str]) -> Pages:
    """Every page of one list."""
    asked = {name: value for name, value in query.items() if name not in FORMER}
    if asked == query:
        asked["form"] = every.FORM
    scene = desk.scene
    path = f"/v1/orgs/{scene.org}/pulls/open-all"
    rows: list[dict[str, Any]] = []
    took: list[float] = []
    after: str | None = None
    while True:
        start = time.perf_counter()
        response = scene.reader.browser.get(path, params={**asked, **({"after": after} if after else {})})
        took.append((time.perf_counter() - start) * 1000)
        assert response.status_code == 200, response.text
        answer = response.json()
        rows += answer["pulls"]
        after = answer["next"]
        if after is None:
            return rows, answer["total"], took


def beside_the_job(desk: Desk, monkeypatch: pytest.MonkeyPatch, whole: Callable[[], Pages]) -> list[float]:
    """A pass of the job in a thread of its own, as in the hub, and the times of the requests of `whole` while each
    page of it is written and not committed yet: the job holds its transaction until the list was read once. Every row
    of the list has a whole answer then, the old one or a new one."""
    keep = nextstore.keep
    written, answered, failed = threading.Event(), threading.Event(), threading.Event()

    def held(*args: Any, **named: Any) -> nextstore.Kept:
        found = keep(*args, **named)
        if not failed.is_set():  # after a failed read nobody answers any more: the pass ends at once
            written.set()
            assert answered.wait(30), "the list was not read"
            answered.clear()
        return found

    monkeypatch.setattr(nextstore, "keep", held)
    took: list[float] = []
    reads = 0
    with ThreadPoolExecutor(1) as pool:
        passed = pool.submit(stored, desk)
        while not passed.done():
            if not written.wait(0.05):
                continue
            written.clear()
            try:
                rows, total, times = whole()
                assert len(rows) == total
                assert {row["work"]["kind"] for row in rows} <= set(nextstep.KINDS)
            except BaseException:
                failed.set()
                raise
            finally:
                answered.set()
            took += times
            reads += 1
        assert passed.result() == REPOS * OPEN
    monkeypatch.setattr(nextstore, "keep", keep)
    assert reads == REPOS * OPEN // nextstore.PAGE
    return took


def outdated(owner: psycopg.Connection[Any], desk: Desk) -> None:
    """An older answer of every row, as valid as the new one: the next pass writes each of them."""
    owner.execute(
        "UPDATE hub.core_pull_shown SET work = work || jsonb_build_object('since', %s::text)",
        (format_time(desk.hub.clock() - timedelta(days=1)),),
    )


def competing(desk: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Two passes at once, as two hubs of a deployment: at the first fill, over empty tables, and in ordinary operation
    with every answer changed. No statement of either waits for the other, so all of them stay within the bound the test
    holds for the job; a page one of them left to the other is written by the next pass at the latest."""
    waited: list[float] = []

    def pause() -> None:
        waited.append(nextstore.PAUSE_SECONDS)
        time.sleep(nextstore.PAUSE_SECONDS)

    monkeypatch.setattr(nextstore, "_pause", pause)
    for name in ("first fill", "ordinary operation"):
        if name == "first fill":
            for table in STORED:
                owner.execute(f"DELETE FROM {table}")
        else:
            outdated(owner, desk)
        both = threading.Barrier(2)

        def one(met: threading.Barrier = both) -> int:
            met.wait(30)
            return stored(desk)

        started = time.perf_counter()
        with ThreadPoolExecutor(2) as pool:
            written = [pool.submit(one) for _ in range(2)]
            counts = [run.result() for run in written]
        took = (time.perf_counter() - started) * 1000
        stored(desk)
        print(f"two passes at once, {name}: {counts} answers written, {len(waited)} pauses, {took:.0f} ms for both")
        rows, total, _took = pages_of(desk, {"kind": "all"})
        assert len(rows) == total == REPOS * OPEN
        waited.clear()


def by_age(asked: list[tuple[dict[str, str], list[float]]]) -> str:
    """The slowest request at the client per age of the page's age filter, alone and with a person (the figures of
    the hub call inventory)."""
    found: dict[str, list[float]] = {}
    for query, times in asked:
        if "age" in query:
            found.setdefault(query["age"] + (" with a person" if "person" in query else " alone"), []).extend(times)
    return "; ".join(f"age {label}: slowest {max(times):.1f} ms" for label, times in sorted(found.items()))


def figures_of(
    took: list[float], hub: float, statements: list[Any], passed: list[Any], *, lists_asked: int, ages: str
) -> None:
    """Print the figures of the pull request's text and the hub call inventory: the requests' times at the client and
    at the hub, the statements of the route and those of the pass of the job."""
    longest = max(statements, key=lambda kept: kept.largest)
    slowest = max(passed, key=lambda kept: kept.largest)
    print(
        f"{ROUTE}: {len(took)} requests of {lists_asked} lists over {REPOS * OPEN} open and {REPOS * ENDED} ended pull"
        f" requests; slowest {max(took):.1f} ms at the client, {hub * 1000:.1f} ms at the hub;"
        f" {sum(kept.count for kept in statements)} statements, the longest {longest.largest * 1000:.1f} ms"
        f" ({longest.shape.text!r})"
    )
    print(ages)
    print(f"median {sorted(took)[len(took) // 2]:.1f} ms at the client; the slowest of each statement:")
    for kept in sorted(statements, key=lambda kept: kept.largest, reverse=True)[:12]:
        print(f"  {kept.largest * 1000:5.1f} ms of {kept.count}: {kept.shape.text!r}")
    print(
        f"job {nextstore.JOB.name}: {sum(kept.count for kept in passed)} statements of a pass over {REPOS * OPEN} pull"
        f" requests, {sum(kept.seconds for kept in passed) * 1000:.1f} ms in the database, the longest"
        f" {slowest.largest * 1000:.1f} ms ({slowest.shape.text!r})"
    )


def reviewed(desk: Desk, owner: psycopg.Connection[Any], passed: list[Any], switched: bool) -> None:
    """Print how long the time of the result of Review 1 takes to read (`nextstep._REVIEWED`), with its volume: the
    slowest call of the job, whose statements are `passed`, by the state `switched` of `records_decide`, then the
    slowest of `READS` reads of a whole page of open pull requests for each state. The rows are of the source `switched`
    does not count (`SOURCES`), so only the statement of the other state finds a time, for every pull request."""
    own = timing.shape_of(nextstep._REVIEWED[switched]).digest
    [kept] = [kept for kept in passed if kept.shape.digest == own]
    [(rows,)] = owner.execute("SELECT count(*) FROM hub.core_review").fetchall()
    volume = f"{REPOS * OPEN} open and {REPOS * ENDED:,} ended pull requests, {rows:,} review rows"
    job = f"nextstep._REVIEWED[{switched}] in the job: largest {kept.largest * 1000:.2f} ms of {kept.count} calls"
    print(f"{job}, {volume}")
    page = owner.execute("SELECT id FROM hub.core_pull WHERE state = 'open' ORDER BY id LIMIT %s", (nextstore.PAGE,))
    asked = {"ids": [row[0] for row in page.fetchall()]}
    assert len(asked["ids"]) == nextstore.PAGE
    for records, statement in nextstep._REVIEWED.items():
        took: list[float] = []
        for _ in range(READS):
            with transaction(desk.hub.pool) as connection:
                connection.execute(overview.NO_JIT)  # as the job (`nextstore._written`)
                start = time.perf_counter()
                found = connection.execute(statement, asked).fetchall()
                took.append(time.perf_counter() - start)
            assert [at is not None for _pull, at in found] == [records is not switched] * nextstore.PAGE
        what = f"nextstep._REVIEWED[{records}], a page of {nextstore.PAGE}, slowest of {READS} reads, {volume}"
        measured("coordinator.next_steps", max(took), what)


def switch(desk: Desk, monkeypatch: pytest.MonkeyPatch, records: bool) -> None:
    """The hub of the test with the switch `records_decide` in the state `records` (the test hub's own state is on), and
    the process with it, by whose state the job reads the reviews; `records_switch_unbound` takes that back."""
    state = desk.hub.app.state
    every_on = state.hub.config.features
    on = every_on.on | {features.RECORDS_DECIDE} if records else every_on.on - {features.RECORDS_DECIDE}
    config = dataclasses.replace(state.hub.config, features=features.Switches(every_on.environment, on))
    monkeypatch.setattr(state, "hub", dataclasses.replace(state.hub, config=config))
    review_columns.bind(config.features)


def lists(people: dict[str, str], wg: str) -> list[dict[str, str]]:
    """The queries of every list the test measures (module docstring)."""
    queries: list[dict[str, str]] = [{"sort": sort} for sort in every.SORTS]
    queries += [{"kind": "release"}, {"kind": "all"}, {"wg": wg}]
    persons = [*({"wg": wg, "person": person} for person in people.values()), {"person": "none"}]
    # the previews of the page: 10 rows and the total, alone and with a person (contracts/changes/LISTS-OPEN-PULLS.md);
    # every page of 10 is read here, the deepest one included
    queries += [{"limit": "10"}, {"limit": "10", "kind": "release"}]
    queries += [{"limit": "10", **whose} for whose in persons]
    queries += [{"state": state} for state in every.STATES]
    queries += [{**FORMER, "state": shown.REVIEW}, {**FORMER, "person": "none"}]
    queries += [{"next": actor} for actor in shown.NEXT]
    # the page's age filter at the top (`pulls_age_filter` on, the test hub's state; ADR-1516 section 11): each age
    # alone and with each person and `none`
    queries += [{"age": age} for age in every.PAGE_AGES]
    queries += [{"age": age, **whose} for age in every.PAGE_AGES for whose in persons]
    queries += persons
    queries += [{"repo": repo} for repo in SETTING]
    return queries


@pytest.mark.timing
@pytest.mark.parametrize("records", [True, False], ids=["records_decide_on", "records_decide_off"])
def test_every_request_of_every_open_pull_request_stays_below_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, records: bool
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    switch(desk, monkeypatch, records)
    scene = desk.scene
    people = seed(desk, owner, migrated_db, records)
    pages = functools.partial(pages_of, desk)
    queries = lists(people, str(scene.wg))
    # the warm-up, not measured: the lists agree with their totals and with the counts of the overview
    whole, total, _took = pages({})
    release, release_total, _took = pages({"kind": "release"})
    assert (len(whole), total, len(release), release_total) == (total, REPOS * (OPEN - 2), release_total, REPOS * 2)
    assert scene.reader.browser.get(f"/v1/orgs/{scene.org}/pulls/open-counts").json()["total"] == total + release_total
    # the rows of the source that does not count authorize nothing: every run shows as no review, so no pull request
    # waits with both reviews or is ready to merge
    assert {row["state"] for row in whole} == {"draft", "conflict", "red", "review_missing"}
    # the field `work` is read for real: tasks that run a test or a session, that rest, and none at all
    assert {row["work"]["kind"] for row in whole} >= {"running", "waiting", "idle"}
    assert {row["work"]["step"] for row in whole if row["work"]["kind"] == "idle"} >= {"fix_review"}
    assert {row["work"]["step"] for row in whole if row["work"]["kind"] == "waiting"} >= {"work_running"}
    assert {(row["work"]["by"] or {}).get("kind") for row in whole} >= {"test_run", "session", None}
    for query in queries:
        rows, found, _took = pages(query)
        assert len(rows) == found, query
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    asked = [(query, pages(query)[2]) for _ in range(ROUNDS) for query in queries]
    took = [ms for _query, times in asked for ms in times]
    outdated(owner, desk)
    beside = beside_the_job(desk, monkeypatch, lambda: pages({}))
    took += beside
    print(f"{len(beside)} of the requests while a page of the job was written: slowest {max(beside):.1f} ms")
    competing(desk, owner, monkeypatch)
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    passed = [kept for kept in snapshot.statements if kept.owner == f"job {nextstore.JOB.name}"]
    hub = max(route.largest for route in snapshot.routes if f"{route.method} {route.route}" == ROUTE)
    slowest = max(passed, key=lambda kept: kept.largest)
    figures_of(took, hub, statements, passed, lists_asked=len(queries), ages=by_age(asked))
    measured("coordinator.next_steps", slowest.largest, "the slowest statement of a pass")
    reviewed(desk, owner, passed, records)
    assert slowest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {slowest}"
    assert snapshot.failures == 0
    assert max(took) <= BOUND_MS, f"a request took {max(took):.1f} ms ({sorted(took)[-10:]})"
    assert hub * 1000 <= BOUND_MS, f"a request took {hub * 1000:.1f} ms at the hub"
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
