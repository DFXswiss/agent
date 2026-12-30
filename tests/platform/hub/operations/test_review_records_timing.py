"""Check H3f of `POST /v1/device/operations` answers within 100 ms at a production-like volume (the owner's rule for
every Agent API endpoint, ADR-1191 section 6; docs/platform/pull-request-records.md, "How a review is recorded").

The registration of a `review.verdict` with `review_record` adds the statements of check H3f
(`agent_hub.operations.review_records`): the repository by its name (`REPO`), the pull request's row held with the link
of the session's task (`PULL_HELD`), the probe of a review record of the run at the head (`store.review_recorded`), and
for an accepted one the record, its findings and the pull request's counts (`store.insert_record`), the decision of the
record while `records_decide` is on (`store.decide_review`: the repository's scope `COORDINATED`, the record's row of
`hub.core_review` `INSERT_REVIEW`, and `agent_hub.pulls.records.write_reviews` - the pull request's row `PULL`, the
repository `REPO`, the review rows of the head's records `HEAD_REVIEWS`, their counts `RECORD_COUNTS`, the update of
the review columns `WRITE` and its change rows `CHANGE`); nothing compares it with the review comment of the head.
With `finding_classes` and `task_todos` on (ADR-2294 point 6, `agent_hub.records.review`) a record with a `task_todo`
finding also reads the responsible task by keys (`RESPONSIBLE_OF`), holds its row with the session's task in the order
of their IDs (`taskstate.lock_tasks`, the statement that held the session's task alone before), reads its count of open
to-dos (`OPEN_TODOS`), counts the done to-dos it names (`DONE`), and stores the to-dos it opens or opens again
(`store.insert_record`: `COUNT_OPEN`, `TODOS_OWNED`, `REOPEN_DONE`, `NEXT_POSITION`, `INSERT_TODOS`).
For a Review 1 without a merge blocker, while `hub_pr_orchestration` is on
and the repository has a release chain, `decide_review` also plans and records the dispatch of the head's light checks
(`agent_hub.prflow.jobs.plan_record`: the pull request `prflow.store.read_pull` and the assessment of its head
`FactsAssessor(records=True).assess`; `record_planned`: the intent `prflow.store.record_new`). The state measured is
the test hub's own, every feature on, so `records_decide` is on and every accepted record decides, and the seeded
repository gets a chain (`flow.chains`, as `tests/platform/hub/records/test_decide.py` gives one) and fresh kept facts
of the clean head (`CLEAN_FACTS`); off, the registration runs a subset of these statements. A repetition answers what
its registration decided, read with the audit row the repetition reads anyway (no statement of its own); the same
verdict under a new operation ID is the dedupe slot's `duplicate`.

The volume: `REPOS` coordinated core repositories of `PULLS` pull requests each, every pull request with `LINKS` links
of tasks, `HEADS` heads of two review records (both runs, three findings each) and two review comments each; and the
measured pull request with `BUSY_HEADS` earlier heads of the same, `BUSY_LINKS` links of other tasks and the link of the
session's task.

The sessions (`LANES`, ADR-4487): `PARENTS` sessions of `CHILDREN` direct children each, and the measured session with
as many children as a Review 1 is judged by (`review_records.MAX_CHILDREN`) or with `MANY_CHILDREN`, of which the read
of the lanes takes one more than that; every second child failed before it worked and reported no model.

Measured, `ROUNDS` times, each on a new head of the measured pull request whose Review 1 comment the reader already
keeps: an accepted record, whose `task_todo` finding opens a to-do of the session's task (the responsible one), its
repetition, the same verdict under a new operation ID (`duplicate`), a second record of the same run and head
(`review_recorded`), the repetition of that refusal, an accepted Review 2 of the head without a merge blocker that opens
the round's to-do again once it is done (marked done, not measured), which writes the Review 2 columns (defect 8 of
Review 2 of #2293), a record of an earlier head, which waits for the reader's next reconciliation (`503`, ADR-4405) and
is `stale_head` after it, one of a pull request the hub keeps no row of (`not_kept`, accepted without a record), a
Review 1 comment of the measured pull request, which check H3b refuses while the record decides
(`agent_hub.operations.reviews.ended`, one probe `RECORDED_PULL`), one of a pull request the workgroup does not watch,
accepted and claimed (the probe twice) and, on a clean head of its own with fresh kept facts, an accepted Review 1
without a merge blocker, which records the dispatch intent - every single request through the hub app from the client's
call to its answer, and at the hub (`agent_hub.http.timing`): every request and every statement of the route must hold
the bound, no percentile and no second round (ADR-1191 section 2). The test prints the figures of the hub call
inventory. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.operations import review_records
from agent_hub.prflow import jobs as flow
from agent_hub.prflow.routes import Chain
from agent_hub.pulls import store as pull_store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_review_records import (
    ACCEPTED,
    DUPLICATE,
    ENDED,
    PLAIN,
    REPO,
    comment_facts,
    linked,
    refused,
    seed,
    stored_none,
    told,
    verdict,
)
from tests.platform.hub.quiet import quiet
from tests.platform.hub.records.test_decide import kept_facts

REPOS, PULLS, LINKS, HEADS = 5, 1000, 3, 3
BUSY_HEADS, BUSY_LINKS = 300, 200
ROUNDS = 20
PARENTS, CHILDREN, MANY_CHILDREN = 5000, 20, 5000
BOUND_MS = 100.0
ROUTE = "POST /v1/device/operations"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
HEAD = "lpad(to_hex(h), 40, '0')"
OTHERS = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, reader, reconcile_seconds,
  coordinated)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s, %(now)s, %(now)s, 'ok', 60, true
FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author', false, 'open', 'develop', 'feature-' || n,
  lpad(to_hex({HEADS}), 40, '0'), %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n
WHERE r.org_id = %(org)s AND r.full_name LIKE 'example-org/repo-%%'
"""
"""The other repositories and their pull requests."""
LINKED = f"""
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, gen_random_uuid(), NULL, gen_random_uuid(), 'reviewed', 'operation',
  %(now)s - make_interval(mins => k)
FROM hub.core_pull p CROSS JOIN generate_series(1, %(links)s) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s
"""
"""The links of other tasks: `LINKS` per pull request of the other repositories (`others` true), `BUSY_LINKS` of the
measured one (`others` false)."""
HISTORY = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, 'review', {HEAD}, gen_random_uuid(), gen_random_uuid(),
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k), k, 2, ARRAY['model-a', 'model-b'], 1, 1, 1
FROM hub.core_pull p CROSS JOIN generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s;
INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm)
SELECT r.id, f, %(org)s, (ARRAY['merge_blocker', 'task_todo', 'hint'])[f], CASE WHEN f = 1 THEN 'regression' END
FROM hub.pull_record r CROSS JOIN generate_series(1, 3) f
WHERE r.org_id = %(org)s AND (r.repo_id <> %(repo)s) = %(others)s;
INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, p.number * 10000 + h * 2 + k, k, {HEAD}, 'defects', 2, 'reviewer',
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k), %(now)s
FROM hub.core_pull p CROSS JOIN generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s
"""
"""Two review records of three findings and two review comments per head: `HEADS` heads of every pull request of the
other repositories (`others` true), `BUSY_HEADS` of the measured one (`others` false)."""
LANES = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, agent_path, state,
  created_at, active_at, ended_at, first_working_at, model_id)
SELECT {v7}, p.task, s.org_id, s.wg_id, s.owner_id, p.id, 1, c::text,
  CASE WHEN c %% 2 = 0 THEN 'failed' ELSE 'stopped' END, %(now)s, %(now)s, %(now)s,
  CASE WHEN c %% 2 = 1 THEN %(now)s::timestamptz END, CASE WHEN c %% 2 = 1 THEN 'model-b' END
FROM hub.session s CROSS JOIN ({parents}) p CROSS JOIN generate_series(1, %(children)s) c
WHERE s.id = %(session)s
"""
"""Direct children of `parents`, in the task of each, with the owner of the measured session."""
SEEDED = (
    "hub.session",
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_task",
    "hub.pull_record",
    "hub.pull_finding",
    "hub.core_review",
)
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
ANALYZED = "ANALYZE " + ", ".join(SEEDED)
CASES = (
    "accepted",
    "accepted repeated",
    "duplicate",
    "review_recorded",
    "review_recorded repeated",
    "review 2 reopens a to-do",
    "stale_head waits",
    "stale_head",
    "not_kept",
    "review comment ended",
    "review comment of another pull request",
    "review 1 clean accepted",
)
ENDED_ANSWER = ("rejected", "params_invalid", None, False)
"""H3b's end of a review comment while `records_decide` is on (`agent_hub.operations.reviews.ended`)."""
OTHER = tag(f"{REPO}#8")
"""A link tag the workgroup does not watch: its review comment is accepted and claimed as before."""
CLEAN_FACTS = """
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', %(facts)s::jsonb, true, now(),
  GREATEST(now(), p.changed_at)
FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = 7
ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, base_ref = EXCLUDED.base_ref,
  facts = EXCLUDED.facts, checks_read = EXCLUDED.checks_read, failure = NULL, built_at = EXCLUDED.built_at,
  source_read_at = EXCLUDED.source_read_at
"""
"""The reader's fresh kept facts of the measured pull request's head (`kept_facts`: no light check run of it yet), read
after the pull request's newest change, as `tests/platform/hub/records/test_decide.py` builds them."""


def _head(round_: int) -> str:
    """The head of round `round_` of the measured pull request: none of the seeded ones."""
    return f"c{round_:039x}"


def _clean_head(round_: int) -> str:
    """The head of round `round_` a clean Review 1 is recorded for: none of the seeded ones, nor a `_head`."""
    return f"e{round_:039x}"


WARM_CLEAN = "f" * 40
"""The clean head of the warm-up: none of the seeded ones, nor a `_head` or a `_clean_head`."""


def _clean(owner: psycopg.Connection[Any], repo: Any, head: str) -> str:
    """The measured pull request, out of draft, moves to the clean head `head` with fresh kept facts of it, so the
    clean Review 1 of that head plans and records the dispatch of its light checks (not measured); that head."""
    owner.execute(
        "UPDATE hub.core_pull SET head_sha = %s, draft = false, class = 'waiting' WHERE repo_id = %s AND number = 7",
        (head, repo),
    )
    owner.execute(CLEAN_FACTS, {"facts": kept_facts(), "repo": repo})
    return head


def _seed(owner: psycopg.Connection[Any], ops: Ops, task: str) -> Any:
    """The volume (module docstring) and the measured pull request #7 of `REPO`, linked to `task`; its repository."""
    repo = seed(ops, task)
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "now": ops.hub.clock(), "repo": repo}
    for statement in OTHERS.split(";"):
        owner.execute(statement, params)
    owner.execute(LINKED, {**params, "links": LINKS, "others": True})
    owner.execute(LINKED, {**params, "links": BUSY_LINKS, "others": False})
    for statement in HISTORY.split(";"):
        owner.execute(statement, {**params, "heads": HEADS, "others": True})
        owner.execute(statement, {**params, "heads": BUSY_HEADS, "others": False})
    owner.execute(ANALYZED)
    return repo


def _lanes(owner: psycopg.Connection[Any], database: HubDatabase, ops: Ops, session: str, children: int) -> None:
    """The sessions (module docstring); the measured session itself reported `model-a`. The superuser writes the
    children as rows alone, because the triggers of a session's insertion take minutes for so many."""
    params = {"now": ops.hub.clock(), "session": session}
    strangers = LANES.format(v7=V7, parents=f"SELECT {V7} AS id, {V7} AS task FROM generate_series(1, {PARENTS})")
    own = LANES.format(v7=V7, parents="SELECT id, task_id AS task FROM hub.session WHERE id = %(session)s")
    with database.admin(autocommit=False) as admin:
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(strangers, {**params, "children": CHILDREN})
        admin.execute(own, {**params, "children": children})
    owner.execute(
        "UPDATE hub.session SET model_id = 'model-a', first_working_at = %(now)s WHERE id = %(session)s", params
    )
    owner.execute("ANALYZE hub.session")


def _round(owner: psycopg.Connection[Any], ops: Ops, repo: Any, round_: int) -> None:
    """The measured pull request moves to the round's head, whose Review 1 comment the reader keeps (not measured)."""
    head = _head(round_)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = 7", (head, repo))
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (gen_random_uuid(), %s, %s, 7, %s, 1, %s, 'defects', 2, 'reviewer', now(), now())",
        (ops.desk.org, repo, 900_000 + round_, head),
    )


@pytest.mark.timing
@pytest.mark.parametrize("children", [review_records.MAX_CHILDREN, MANY_CHILDREN])
def test_every_registration_of_a_review_record_stays_below_100_ms(
    children: int, ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pull_store, "review2_model", lambda repo, base: None)  # the policy names no model here
    # the seeded repository's release chain, so a clean Review 1 plans the dispatch (`flow.plan_record`)
    monkeypatch.setattr(flow, "chains", lambda entries=None: {REPO: Chain.of(["develop", "staging", "main"])})
    task, session = ops.session()
    repo = _seed(owner, ops, task)
    _lanes(owner, migrated_db, ops, session, children)
    linked(ops, task, session, repo, ENDED)  # the record decides the review of #7 (`reviews.recorded`)
    quiet(migrated_db, *SEEDED)
    # the warm-up, not measured: one accepted record on a head of its own, and one clean Review 1 on a clean head of
    # its own, so the assessor's and `record_new`'s statements do not run cold in round 0
    _round(owner, ops, repo, ROUNDS + 1)
    assert _timed(ops, verdict(ops, session, head_sha=_head(ROUNDS + 1)))[0] == ACCEPTED
    assert _timed(ops, verdict(ops, session, head_sha=_clean(owner, repo, WARM_CLEAN), findings=[]))[0] == ACCEPTED
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        _round(owner, ops, repo, round_)
        for case, ms in _measured_round(ops, session, round_, owner, repo).items():
            took[case].append(ms)
    stored = owner.execute(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 AND head_sha LIKE 'c%%'", (repo,)
    ).fetchone()
    clean = owner.execute(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 AND head_sha LIKE 'e%%'", (repo,)
    ).fetchone()
    dispatched = owner.execute(
        "SELECT count(*) FROM hub.core_pull_intent WHERE repo_id = %s AND number = 7 AND kind = 'ci_dispatch'"
        " AND head_sha LIKE 'e%%'",
        (repo,),
    ).fetchone()
    agreed = owner.execute(
        "SELECT record_agreed, record_differed FROM hub.core_pull WHERE repo_id = %s AND number = 7", (repo,)
    ).fetchone()
    decided = owner.execute(
        "SELECT count(*) FROM hub.core_review WHERE repo_id = %s AND number = 7 AND record_id IS NOT NULL", (repo,)
    ).fetchone()
    columns = owner.execute(
        "SELECT review1_result, review1_head_sha, review2_result, review2_head_sha FROM hub.core_pull"
        " WHERE repo_id = %s AND number = 7",
        (repo,),
    ).fetchone()
    # two records per round (Review 1 and Review 2) and the warm-up's on the round's head, and one clean Review 1 on
    # the round's clean head; none is compared with the round's comment, so the retired counters stay unwritten; with
    # `records_decide` each record wrote its review row and the review columns, and each clean Review 1 recorded the
    # dispatch of its head's light checks (the warm-up's clean head `WARM_CLEAN` is counted only among the decided
    # records)
    assert stored == (2 * ROUNDS + 1,)
    assert clean == (ROUNDS,)
    assert agreed == (0, 0)
    assert decided == (3 * ROUNDS + 2,)
    assert dispatched == (ROUNDS,)
    assert columns is not None
    assert columns[:2] == ("no_defect", _clean_head(ROUNDS - 1))
    _report(figures, took)


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    """What H3f decided of one registration (`told`) and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took


def _comment(ops: Ops, session: str, link: str, head: str) -> dict[str, Any]:
    """A registration of a clean Review 1 comment of `link` at `head` (check H3b, `reviews.ended` and the claim)."""
    return ops.request(session, "github.comment", review_once={**comment_facts(link), "head": head})


ROUND_TODO = """
SELECT t.id FROM hub.task_todo_item t JOIN hub.pull_record r ON r.id = t.record_id
WHERE r.repo_id = %(repo)s AND r.number = 7 AND r.head_sha = %(head)s AND r.kind = 'review' AND r.run = 1
"""
"""The to-do the round's accepted Review 1 record opened for its `task_todo` finding."""
DONE = """
UPDATE hub.task_todo_item SET state = 'done', state_at = now(), done_repo_id = repo_id, done_number = number,
  done_head_sha = %(head)s, done_session_id = session_id WHERE id = %(todo)s;
UPDATE hub.task SET open_todos = open_todos - 1 WHERE id = (SELECT task_id FROM hub.task_todo_item WHERE id = %(todo)s)
"""
"""The to-do done by #7 at the round's head and the task's count, as `store.finish_todo` writes them."""


def _done(owner: psycopg.Connection[Any], repo: Any, head: str) -> str:
    """The to-do the round's accepted record opened, marked done (not measured); its ID."""
    row = owner.execute(ROUND_TODO, {"repo": repo, "head": head}).fetchone()
    assert row is not None
    for statement in DONE.split(";"):
        owner.execute(statement, {"head": head, "todo": row[0]})
    return str(row[0])


def _measured_round(ops: Ops, session: str, round_: int, owner: psycopg.Connection[Any], repo: Any) -> dict[str, float]:
    """The cases of one round (`CASES`, module docstring), in their order, each with its time in ms; the clean head of
    the last case is set up after the others, so its kept facts are read after their changes (`_clean`)."""
    head = _head(round_)
    first = verdict(ops, session, head_sha=head, dedupe=f"round-{round_}")
    second = verdict(ops, session, head_sha=head, findings=[])
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("accepted", first, ACCEPTED),
        ("accepted repeated", first, (*ACCEPTED[:3], True)),
        ("duplicate", verdict(ops, session, head_sha=head, dedupe=f"round-{round_}"), DUPLICATE),
        ("review_recorded", second, refused("review_recorded")),
        ("review_recorded repeated", second, (*refused("review_recorded")[:3], True)),
    ]
    took: dict[str, float] = {}
    for case, body, expected in cases:
        answer, ms = _timed(ops, body)
        assert answer == expected, case
        took[case] = ms
    # the to-do the round's accepted record opened, marked done (not measured), which Review 2 opens again
    reopens = [{"class": "task_todo", "reopens": _done(owner, repo, head)}]
    cases = [
        ("review 2 reopens a to-do", verdict(ops, session, head_sha=head, run=2, findings=reopens), ACCEPTED),
        ("not_kept", verdict(ops, session, number=8, head_sha=head), stored_none("not_kept")),
        ("review comment ended", _comment(ops, session, ENDED, head), ENDED_ANSWER),
        ("review comment of another pull request", _comment(ops, session, OTHER, head), PLAIN),
    ]
    for case, body, expected in cases:
        answer, ms = _timed(ops, body)
        assert answer == expected, case
        took[case] = ms
    earlier = verdict(ops, session, head_sha=_head(ROUNDS + 1), run=2)
    took.update(another_head(ops, earlier, owner, repo))
    clean = verdict(ops, session, head_sha=_clean(owner, repo, _clean_head(round_)), findings=[])
    answer, ms = _timed(ops, clean)
    assert answer == ACCEPTED, "review 1 clean accepted"
    took["review 1 clean accepted"] = ms
    return took


def another_head(ops: Ops, body: dict[str, Any], owner: psycopg.Connection[Any], repo: Any) -> dict[str, float]:
    """`body`, a verdict of an earlier head: it waits for the reader's next reconciliation (`503`, ADR-4405), and one
    that began after the verdict first came and left the row at its head decides it `stale_head`."""
    reconciled = "UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s"
    owner.execute(reconciled, (ops.hub.clock() - timedelta(minutes=1), repo))
    start = time.perf_counter()
    waiting = ops.register(body)
    took = {"stale_head waits": (time.perf_counter() - start) * 1000}
    assert waiting.status_code == 503, waiting.text
    owner.execute(reconciled, (ops.hub.clock() + timedelta(minutes=1), repo))
    answer, took["stale_head"] = _timed(ops, body)
    assert answer == refused("stale_head")
    return took


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound."""
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == ROUTE)
    # the figures of the hub call inventory
    print(
        f"{ROUTE} ({REPO} #7, {BUSY_HEADS} earlier heads): slowest {hub * 1000:.1f} ms at the hub;"
        f" {sum(kept.count for kept in statements)} statements, the longest {longest.largest * 1000:.1f} ms"
        f" ({longest.shape.text[:150]!r})"
    )
    lanes = [
        kept for kept in statements if "parent_session_id" in kept.shape.text and "first_working_at" in kept.shape.text
    ]
    print(
        f"the lanes of a Review 1: {sum(kept.count for kept in lanes)} reads,"
        f" slowest {max(kept.largest for kept in lanes) * 1000:.2f} ms"
    )
    for case, found in took.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} requests, slowest {max(found):.1f} ms, median {median:.1f}")
    for kept in sorted(statements, key=lambda item: -item.largest)[:8]:
        print(f"statement {kept.largest * 1000:.2f} ms x{kept.count}: {kept.shape.text[:150]}")
    assert snapshot.failures == 0
    assert hub * 1000 <= BOUND_MS, f"{ROUTE}: a request took {hub * 1000:.1f} ms at the hub"
    assert longest.largest * 1000 <= BOUND_MS, f"{ROUTE}: a statement over {BOUND_MS} ms: {longest}"
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a request took {slowest:.1f} ms ({took})"
