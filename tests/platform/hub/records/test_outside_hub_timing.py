"""The hub's own read and Ready of the pull requests outside the core repositories hold the maximum at a production-like
volume (the owner's rule for every Agent API endpoint and every statement, ADR-1191 section 6; switch
`pull_records_outside_hub`, `agent_hub.records.outside_read`, `outside_ready`, `outside_write`), measured at the hub
(`agent_hub.http.timing`), from the client's call to its answer, and for the jobs' statements from the call to its rows.

Volume: `PULLS` rows of `hub.pull_record_pull` of the organization, each read by the hub (`facts`, `read_at`), every
`DUE_EVERY`-th not read for a while and due again (`read_due_at`), every `CHANGED_EVERY`-th changed after its read,
every `OUT_EVERY`-th found outside the installation's reach (`outside_read.OUT_OF_SCOPE`), every `PENDING_EVERY`-th with
a Ready that waits for the writer and as many with one that waits for its comparison (`outside_write.COMPARE`), and
two review records each; the measured pull request with a clean Review 1 and Review 2 record of its head.

Measured, `ROUNDS` times each: a session's Ready of the measured pull request (`POST /v1/device/operations`, check H3e
outside the core list: `outside.LISTED`, `outside_ready.READY` and `outside_ready.MARK`, accepted), the same Ready
refused on pending checks (`outside_ready.DUE_NOW`, the review findings of #2549), and the statements of the jobs - the
reader pass's `outside_read.DUE` and `outside_read.WRITE`, the writer's `outside_write.PENDING`,
`outside_write.COMPARED`, `outside_ready.HELD`, `outside_write.OUTCOME` and `outside_write.SETTLE` (of the claims every
`PENDING_EVERY`-th row's 40th and 45th left), `outside_light.SETTLE`, those of the hub's own Ready
(`outside_own.CANDIDATES`, `outside_own.ALLOWED`) and the look for a created pull request without a row
(`outside_missing.MISSING`);
and the statements of the hub's merge
(#2558, every `MERGE_EVERY`-th open row ready for it, half of them with a build): the reader pass's
`outside_merge.BUILD_DUE` and `outside_merge.KEEP`, those of a head without any check after its read
and of the first check a delivery names there (`outside_merge.UNCHECKED`, `FINISHED_LATER`, `BARE`, `CHECKED` and
`APPEARED`, `outside_checks.NAMED`) beside about a thousand heads held for that, the order of a read by a check that
ended (`outside_merge.CHECK_ENDED`), the job's `outside_merge.CANDIDATES`, `outside_merge.HELD`,
`outside_merge.ROW`, `outside_merge.HOLD` and `outside_merge.ASKED`, and the executor's `requests.OUTSIDE_PULL`; and
`outside_merge.BUILD_DUE` and `outside_merge.ROW` again while every pull request ready for the merge is one of a person
whose pull requests the hub merges at once (`owners.OUTSIDE`, `owners.NAMED_SINCE`, #3829), most held for a person;
and the statements that look for an `off` of any link of a pull request (`requests.OUTSIDE_OFF`, #4723), with a named
link per pull request and `UNNAMED` unnamed links of the task every row belongs to, once more while one of those
unnamed links alone holds every held row, and the whole request of a setting that takes back `FAN` - 1 other links;
and who can merge the held rows (`outside_follow.FOLLOW`, #4956) with the whole setting and the whole append of a role
that change it, and the other statements of the job `records.outside_follow` (#4999: `outside_follow.ADMIT`, `LEFT`,
`outside_merge.AGAIN` and `JUDGED`), and the whole registrations of a Ready and of a review record that end a hold
(`outside_hold.MOVED`).
Every request and every statement must hold the bound, no percentile
(ADR-1191 section 2); the test prints the figures of the hub call inventory. Marked `timing`: it runs only in a
measuring run."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from functools import partial
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.automerge import hubfacts, store
from agent_hub.http import maximum, timing
from agent_hub.merging import requests
from agent_hub.operations import limits
from agent_hub.prflow import live
from agent_hub.records import (
    outside,
    outside_checks,
    outside_follow,
    outside_hold,
    outside_light,
    outside_merge,
    outside_missing,
    outside_own,
    outside_read,
    outside_ready,
    outside_write,
)
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.conftest import (
    checkpoints,
    desk,
    fleet,
    fresh_chains,
    fresh_state,
    outbox,
    published,
    task_signals,
    world,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measured import measured as measured_work
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_readying_register import EveryOrg
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.quiet import quiet

PULLS, DUE_EVERY, PENDING_EVERY, OUT_EVERY, CHANGED_EVERY = 20_000, 10, 50, 7, 13
ROUNDS = 20
BOUND_MS = maximum.DEFAULT_MS
REPO = "example-org/measured"
HEAD = "c" * 40
FACTS: dict[str, Any] = {
    "node_id": "PR_kwDOmeasured",
    "head_sha": HEAD,
    "draft": True,
    "checks": "success",
    "mergeable": "clean",
    "auto_ready": False,
    "ready_hold": {"state": "none", "holder": None, "else": "none", "ready": None},
}
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,
  updated_at, state, facts, read_at, read_due_at, ready_head, ready_operation, ready_at, ready_outcome)
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), n, lpad(to_hex(n), 40, '0'), %(task)s,
  %(now)s - interval '1 day', %(now)s - interval '1 day',
  %(now)s - CASE WHEN n %% {CHANGED_EVERY} = 0 THEN interval '5 seconds' ELSE interval '1 day' END,
  CASE WHEN n %% {OUT_EVERY} = 0 THEN 'out_of_scope' WHEN n %% 3 = 0 THEN 'merged' ELSE 'open' END,
  CASE WHEN n %% {OUT_EVERY} = 0 THEN NULL ELSE %(facts)s END,
  %(now)s - CASE WHEN n %% {DUE_EVERY} = 0 THEN interval '10 minutes' ELSE interval '10 seconds' END,
  %(now)s + CASE WHEN n %% {DUE_EVERY} = 0 THEN interval '-1 minute' ELSE interval '20 minutes' END,
  CASE WHEN n %% {PENDING_EVERY} IN (0, 25, 40, 45) THEN lpad(to_hex(n), 40, '0') END,
  CASE WHEN n %% {PENDING_EVERY} IN (0, 25, 40, 45) THEN gen_random_uuid() END,
  CASE WHEN n %% {PENDING_EVERY} IN (0, 25, 40, 45) THEN %(now)s - make_interval(secs => n %% 600) END,
  CASE WHEN n %% {PENDING_EVERY} = 25 THEN 'compare' WHEN n %% {PENDING_EVERY} IN (40, 45) THEN 'claimed' END
FROM generate_series(1, %(pulls)s) n;
INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.id, p.number, 'review', p.head_sha, gen_random_uuid(), %(task)s,
  %(now)s - make_interval(mins => k), k, 1, ARRAY['model-a'], 0, 0, 0
FROM hub.pull_record_pull p CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND p.repo <> %(repo)s
"""
"""The other pull requests outside the core repositories, read by the hub, some due and some with a waiting Ready."""
LIGHT_SEED = (
    "UPDATE hub.pull_record_pull SET light_head = head_sha,"
    f" light_at = %(now)s - make_interval(secs => number %% {PENDING_EVERY}) WHERE org_id = %(org)s"
    f" AND number %% {PENDING_EVERY} = 1"
)
"""Some of the other pull requests with a start of their light checks that waits."""
LIGHT_CLAIMED = (
    "UPDATE hub.pull_record_pull SET light_head = head_sha, light_outcome = 'claimed',"
    f" light_at = %(now)s - interval '1 day' WHERE org_id = %(org)s AND number %% {PENDING_EVERY} IN (2, 3)"
)
"""Twice as many with a start a stopped hub left claimed (`outside_light.SETTLE`), enough for every round's 20."""
SEEDED = ("hub.pull_record_pull", "hub.pull_record")
LIVE = 2000
"""The live merge requests outside the core repositories, far more than a hub ever holds at once."""
WAITED_FOR = f"""
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, policy_version,
  idempotency_key, state, reason, attempts, created_at, updated_at)
SELECT {V7}, %(org)s, %(wg)s, p.repo, p.number, 'develop', p.head_sha, 'hub', 'records_outside', 'v1',
  'waited-for-' || p.number, 'queued', 'merge_unconfirmed', 1, %(now)s, %(now)s
FROM hub.pull_record_pull p WHERE p.org_id = %(org)s AND p.state = 'merged' ORDER BY p.number LIMIT %(live)s;
UPDATE hub.pull_record_pull p SET updated_at = %(now)s - interval '3 minutes', read_at = %(now)s - interval '2 minutes'
FROM hub.merge_request q WHERE q.org_id = p.org_id AND q.repo = p.repo AND q.number = p.number
"""
"""A merge request that waits for the merge commit of `LIVE` merged rows, which no read named yet, each due for its next
read (the third part of `outside_read.DUE`)."""
FINISHED_SEED = (
    "UPDATE hub.pull_record_pull SET facts = facts || jsonb_build_object('head_sha', head_sha)"
    " WHERE org_id = %(org)s AND state = 'open' AND number %% 97 = 0"
)
"""The few drafts the hub read at their own head, so they lack nothing (`outside_own.CANDIDATES`); the read of every
other one names another head, so the statement looks past about ten thousand drafts for them."""
OPERATIONS = "POST /v1/device/operations"
__all__ = [
    "checkpoints",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "outbox",
    "published",
    "task_signals",
    "world",
]
"""The fixtures of the contexts suites (`tests/platform/hub/contexts/conftest.py`), which this module outside that
directory takes as the suites without a conftest of their own take theirs."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def _timed[T](call: Callable[[], T]) -> tuple[T, float]:
    """The answer of `call` and its time from the call to its answer in ms."""
    start = time.perf_counter()
    response = call()
    return response, (time.perf_counter() - start) * 1000


def _target() -> dict[str, Any]:
    pull = {"epoch": 1, "tag": tag("measured-1")}
    return {"wanted": True, "repo": REPO, "number": 1, "head_sha": HEAD, "pull": pull, "actor": {"id": 7, "login": "a"}}


@pytest.mark.timing
def test_the_hubs_read_and_ready_outside_the_core_repositories_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "WRITER", [EveryOrg(True)])
    scope = github_access.Scope(str(ops.desk.org))
    scope.set_installed(frozenset({REPO}))
    monkeypatch.setattr(github_access, "process_scope", lambda: scope)
    task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": 1, "head_sha": HEAD}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    for run in (1, 2):
        body = verdict(ops, session, repo=REPO, number=1, head_sha=HEAD, run=run, findings=[])
        recorded = ops.register(body).json()
        assert told(recorded) == ACCEPTED
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    owner.execute(
        "UPDATE hub.pull_record_pull SET state = 'open', facts = %s, read_at = %s WHERE repo = %s",
        (Jsonb(FACTS), now, REPO),
    )
    for statement in WAITED_FOR.split(";"):
        owner.execute(statement, {"org": ops.desk.org, "wg": ops.desk.wg, "now": now, "live": LIVE})
    assert owner.execute(FINISHED_SEED, {"org": ops.desk.org}).rowcount > 100
    owner.execute("ANALYZE " + ", ".join((*SEEDED, "hub.merge_request")))
    quiet(migrated_db, *SEEDED, "hub.merge_request")
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {}
    for _round in range(ROUNDS):
        ops.hub.clock.advance(1)
        owner.execute(REFUSED_READY, {"now": ops.hub.clock(), "repo": REPO})
        assert _holds(owner) == [("held:ready_refused", "hub")]
        request = ops.request(session, "github.update_pull_request", ready_target=_target())
        answer, ms = _timed(partial(ops.register, request))
        assert answer.json() == {"state": "accepted", "ready_target": {"accepted": True}}
        assert _holds(owner) == [(None, None)]
        took.setdefault("ready", []).append(ms)
        _jobs(ops, took)
    _refused(ops, owner, session, took)
    statements = (outside.LISTED, outside_ready.READY, outside_ready.MARK, outside_ready.DUE_NOW, outside_hold.MOVED)
    _report(figures, took, statements)
    measured_work("outside_hold.ready", max(took["ready"]) / 1000, "a Ready that ends the hold of a refused one")


REFUSED_READY = (
    "UPDATE hub.pull_record_pull SET ready_head = head_sha, ready_operation = gen_random_uuid(), ready_at = %(now)s,"
    " ready_outcome = 'refused:github_403', refused_by = 'hub' WHERE repo = %(repo)s"
)
"""The measured pull request with a Ready GitHub refused, which the next one replaces."""


def _holds(owner: psycopg.Connection[Any]) -> list[tuple[Any, ...]]:
    """The hold the page of the measured pull request shows and who can merge it."""
    return owner.execute("SELECT hold, hold_by FROM hub.pull_record_pull WHERE repo = %s", (REPO,)).fetchall()


def _refused(ops: Ops, owner: psycopg.Connection[Any], session: str, took: dict[str, list[float]]) -> None:
    """`ROUNDS` Readies of the measured pull request whose fresh read names pending checks: refused
    `checks_not_green`, each making the row due for the reader's next pass (`outside_ready.DUE_NOW`)."""
    pending, later = Jsonb({**FACTS, "checks": "pending"}), ops.hub.clock() + timedelta(minutes=20)
    owner.execute(
        "UPDATE hub.pull_record_pull SET facts = %s, read_at = %s, read_due_at = %s WHERE repo = %s",
        (pending, ops.hub.clock(), later, REPO),
    )
    refused = {"state": "rejected", "error_code": "rights_denied", "ready_target": {"refused": "checks_not_green"}}
    for _round in range(ROUNDS):
        ops.hub.clock.advance(1)
        request = ops.request(session, "github.update_pull_request", ready_target=_target())
        answer, ms = _timed(partial(ops.register, request))
        assert answer.json() == refused
        took.setdefault("refused", []).append(ms)


def _pages(
    connection: Any, statement: Any, page: tuple[Any, Any, int], name: str, took: dict[str, list[float]]
) -> list[tuple[Any, ...]]:
    """The first page of waiting rows, and the one after it as a pass reads it while the first go on waiting
    (`outside_write.in_pages`); each timed. The first page."""
    found, ms = _timed(partial(connection.execute, statement, page))
    rows: list[tuple[Any, ...]] = found.fetchall()
    took.setdefault(name, []).append(ms)
    found, ms = _timed(partial(connection.execute, statement, (rows[-1][-1], rows[-1][0], page[2])))
    behind = found.fetchall()
    took.setdefault(f"{name}, next page", []).append(ms)
    assert (len(rows), len(behind)) == (page[2], page[2])
    assert not {row[0] for row in rows} & {row[0] for row in behind}
    return rows


def _jobs(ops: Ops, took: dict[str, list[float]]) -> None:
    """The statements of the reader pass and of the writer, each on its own connection as the jobs send them."""
    now = ops.hub.clock()
    busy = now - timedelta(seconds=outside_read.READ_SECONDS)
    recent = now - timedelta(seconds=outside_read.RECENT_SECONDS)
    asked = {"org": ops.desk.org, "now": now, "busy": busy, "recent": recent, "limit": outside_read.PER_PASS}
    with ops.hub.pool.connection() as connection, connection.transaction():
        # with the merged rows a live merge request waits for (`WAITED_FOR`)
        waited = "SELECT count(*) FROM hub.merge_request WHERE origin = 'records_outside' AND state = 'queued'"
        assert connection.execute(waited).fetchone() == (LIVE,)
        due, ms = _timed(partial(connection.execute, outside_read.DUE, asked))
        rows = due.fetchall()
        assert len(rows) == outside_read.PER_PASS
        took.setdefault("due", []).append(ms)
        written = outside_read.write_params(rows[0], "open", FACTS, now)
        _cursor, ms = _timed(partial(connection.execute, outside_read.WRITE, written))
        took.setdefault("write", []).append(ms)
        page = (*outside_write.START, outside_write.LIMIT)
        waiting = _pages(connection, outside_write.PENDING, page, "pending", took)
        _pages(connection, outside_write.COMPARED, page, "compared", took)
        held, ms = _timed(partial(connection.execute, outside_ready.HELD, (waiting[0][0],)))
        assert held.fetchone() is not None
        took.setdefault("held", []).append(ms)
        _cursor, ms = _timed(partial(connection.execute, outside_write.OUTCOME, ("done", now, *waiting[0][:2])))
        took.setdefault("outcome", []).append(ms)
        _cursor, ms = _timed(partial(outside.listed, connection, ops.desk.org, REPO))
        took.setdefault("listed", []).append(ms)
        stuck = {"now": now, "before": now - outside_write.STUCK, "limit": outside_write.LIMIT}
        settled, ms = _timed(partial(connection.execute, outside_write.SETTLE, stuck))
        assert len(settled.fetchall()) == outside_write.LIMIT
        took.setdefault("settle", []).append(ms)
        drafts = (now - outside_ready.FRESH, UUID(int=0), outside_write.LIMIT)
        found, ms = _timed(partial(connection.execute, outside_own.CANDIDATES, drafts))
        candidates = found.fetchall()
        assert len(candidates) == outside_write.LIMIT
        took.setdefault("finished drafts", []).append(ms)
        older, ms = _timed(partial(connection.execute, outside_own.CANDIDATES, page))
        assert older.fetchone() is not None
        took.setdefault("finished drafts, older reads", []).append(ms)
        allowed, ms = _timed(partial(connection.execute, outside_own.ALLOWED, (candidates[0][0],)))
        assert allowed.fetchone() is not None
        took.setdefault("allowed", []).append(ms)


@pytest.mark.timing
def test_the_start_of_the_light_checks_outside_the_core_repositories_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": 1, "head_sha": HEAD}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    owner.execute(LIGHT_SEED, {"org": ops.desk.org, "now": now})
    owner.execute(LIGHT_CLAIMED, {"org": ops.desk.org, "now": now})
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    quiet(migrated_db, *SEEDED)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {}
    for round_ in range(ROUNDS):
        ops.hub.clock.advance(1)
        head = f"d{round_:039x}"
        pushed = done(ops, session, "github.push")
        assert involve(ops, session, pushed, "pushed", pull={**pull, "head_sha": head}) == (200, {"replayed": False})
        body = verdict(ops, session, repo=REPO, number=1, head_sha=head, run=1, findings=[])
        registered, ms = _timed(partial(ops.register, body))
        assert told(registered.json()) == ACCEPTED
        took.setdefault("record", []).append(ms)
        _light_jobs(ops, took)
    _report(figures, took, (outside_light.MARK,))


REFUSED_LIGHT = (
    "UPDATE hub.pull_record_pull SET state = 'open', read_at = %(now)s, light_head = head_sha, light_at = %(now)s,"
    " light_outcome = 'refused:github_403', refused_by = 'hub',"
    " facts = %(facts)s || jsonb_build_object('head_sha', head_sha, 'checks', 'none') WHERE repo = %(repo)s"
)
"""The measured pull request with a start of its light checks GitHub refused at the head the hub read last."""
UNREAD_S = 301
"""So long after the newest registration a session's read may name another head (`agent_hub.records.outside.seen`)."""


@pytest.mark.timing
def test_a_review_record_that_ends_a_hold_outside_the_core_repositories_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4788: the whole registration of a clean Review 1 record whose session read a newer head, so the row
    takes that head, the hold of the one before ends and the start of the light checks is marked, with each of its
    statements (`outside_hold.MOVED` among them)."""
    task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": 1, "head_sha": HEAD}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    quiet(migrated_db, *SEEDED)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {}
    for round_ in range(ROUNDS):
        owner.execute(REFUSED_LIGHT, {"now": ops.hub.clock(), "facts": Jsonb(FACTS), "repo": REPO})
        assert _holds(owner) == [("held:light_refused", "hub")]
        ops.hub.clock.advance(UNREAD_S)
        head = f"e{round_:039x}"
        operation = done(ops, session, "github.get_pull_request")
        assert involve(ops, session, operation, "read") == (200, {"replayed": False})
        named: dict[str, Any] = {"read": {"operation_id": operation, "head_sha": head}, "details": True}
        body = verdict(ops, session, repo=REPO, number=1, head_sha=head, run=1, findings=[], **named)
        registered, ms = _timed(partial(ops.register, body))
        assert told(registered.json()) == ACCEPTED
        assert _holds(owner) == [(None, None)]
        took.setdefault("record that ends a hold", []).append(ms)
    _report(figures, took, (outside_light.MARK, outside_hold.MOVED))
    slowest = max(took["record that ends a hold"]) / 1000
    measured_work("outside_hold.review", slowest, "a Review 1 record at a newer head")


def _light_jobs(ops: Ops, took: dict[str, list[float]]) -> None:
    """The statements of the job `records.outside_light`, on one connection as the job sends them."""
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection, connection.transaction():
        page = (*outside_write.START, outside_light.LIMIT)
        waiting = _pages(connection, outside_light.PENDING, page, "light pending", took)
        held, ms = _timed(partial(connection.execute, outside_light.HELD, (waiting[0][0],)))
        row = held.fetchone()
        assert row is not None
        took.setdefault("light held", []).append(ms)
        _cursor, ms = _timed(partial(connection.execute, outside_light.OUTCOME, ("done", now, row[0], row[8])))
        took.setdefault("light outcome", []).append(ms)
        stuck = {"now": now, "before": now - outside_write.STUCK, "limit": outside_light.LIMIT}
        settled, ms = _timed(partial(connection.execute, outside_light.SETTLE, stuck))
        assert len(settled.fetchall()) == outside_light.LIMIT
        took.setdefault("light settle", []).append(ms)


MERGE_EVERY = 11
MERGE_SEED = (
    "UPDATE hub.pull_record_pull SET facts = facts || jsonb_build_object('draft', false, 'head_sha', head_sha),"
    " merge_head = CASE WHEN number %% 2 = 0 THEN head_sha END,"
    " merge_base = CASE WHEN number %% 2 = 0 THEN 'develop' END,"
    " merge_facts = CASE WHEN number %% 2 = 0 THEN '{}'::jsonb END,"
    " merge_built_at = CASE WHEN number %% 2 = 0 THEN %(now)s - make_interval(secs => number %% 300) END"
    f" WHERE org_id = %(org)s AND state = 'open' AND number %% {MERGE_EVERY} = 0"
)
"""Some of the open pull requests ready for the hub's merge (`outside_merge.BUILD_DUE`, a row never built first), half
of them with a build of their head that was not asked yet (`outside_merge.CANDIDATES`), the other half never built."""
REQUEST_SEED = (
    "UPDATE hub.pull_record_pull SET merge_asked = head_sha, merge_built_at = %(now)s - interval '1 day'"
    f" WHERE org_id = %(org)s AND state = 'open' AND number %% {MERGE_EVERY} = 0 AND number %% 4 = 0",
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    f" idempotency_key, state, created_at, updated_at) SELECT {V7}, %(org)s, %(wg)s, p.repo, p.number, 'develop',"
    " p.head_sha, 'hub', 'records_outside', 'key-' || lpad(p.number::text, 8, '0'), 'queued', %(now)s, %(now)s"
    " FROM hub.pull_record_pull p WHERE p.merge_asked IS NOT NULL",
)
"""Half of those builds asked a day ago, each with its request that still waits (`outside_merge.LIVE`)."""


UNCHECKED_SEED = (
    "UPDATE hub.pull_record_pull SET facts = facts || jsonb_build_object('draft', number %% 2 = 0,"
    " 'head_sha', head_sha, 'checks', 'none', 'base_ref', 'develop'), merge_head = head_sha, merge_base = 'develop',"
    " merge_facts = '{}'::jsonb, merge_failure = 'held:no_checks', merge_built_at = %(now)s, merge_by = 'hub'"
    f" WHERE org_id = %(org)s AND state = 'open' AND number %% {MERGE_EVERY} = 1"
)
"""About a thousand finished pull requests held for a head without a check, half of them drafts, which stay in the
ranges of `outside_merge.FINISHED_LATER` for good."""


@pytest.mark.timing
def test_the_hubs_merge_outside_the_core_repositories_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    task, _session = ops.session()
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    owner.execute(MERGE_SEED, {"org": ops.desk.org, "now": now - timedelta(minutes=1)})
    for statement in REQUEST_SEED:
        owner.execute(statement, {"org": ops.desk.org, "wg": ops.desk.wg, "now": now})
    assert owner.execute(UNCHECKED_SEED, {"org": ops.desk.org, "now": now}).rowcount > 900
    seeded = (*SEEDED, "hub.merge_request")
    owner.execute("ANALYZE " + ", ".join(seeded))
    quiet(migrated_db, *seeded)
    took: dict[str, list[float]] = {}
    for _round in range(ROUNDS):
        ops.hub.clock.advance(1)
        _merge_jobs(ops, took)
    for case, found in took.items():
        print(f"{case}: {len(found)} calls, slowest {max(found):.1f} ms, median {sorted(found)[len(found) // 2]:.1f}")
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a statement took {slowest:.1f} ms ({took})"


def _merge_jobs(ops: Ops, took: dict[str, list[float]]) -> None:
    """The statements of the reader pass's build and of the job `records.outside_merge`, as they send them, and the ask
    of the merge executor (`requests.enqueue_automatic` with `requests.OUTSIDE_PULL`)."""
    now = ops.hub.clock()
    stale = now - timedelta(seconds=hubfacts.MAX_AGE_S)
    with ops.hub.pool.connection() as connection, connection.transaction():
        due = {"org": ops.desk.org, "stale": stale, "limit": outside_merge.PER_PASS}
        found, ms = _timed(partial(connection.execute, outside_merge.BUILD_DUE, due))
        rows = found.fetchall()
        assert len(rows) == outside_merge.PER_PASS
        took.setdefault("build due", []).append(ms)
        kept = outside_merge.keep_params(rows[0], None, "moved", now)
        _cursor, ms = _timed(partial(connection.execute, outside_merge.KEEP, kept))
        took.setdefault("keep", []).append(ms)
        fresh = {"fresh": stale, "limit": outside_merge.LIMIT}
        found, ms = _timed(partial(connection.execute, outside_merge.CANDIDATES, fresh))
        candidates = found.fetchall()
        assert len(candidates) == outside_merge.LIMIT
        took.setdefault("candidates", []).append(ms)
        found, ms = _timed(partial(connection.execute, outside_merge.HELD, (candidates[0][0],)))
        row = found.fetchone()
        assert row is not None
        took.setdefault("merge held", []).append(ms)
        found, ms = _timed(partial(connection.execute, outside_merge.REQUESTED, (row[0],)))
        assert found.fetchone() is not None
        took.setdefault("requested", []).append(ms)
        found, ms = _timed(partial(connection.execute, outside_merge.ROW, (row[1], row[3], row[4])))
        assert found.fetchone() is not None
        took.setdefault("row", []).append(ms)
        pulled = {"org": row[1], "wg": row[2], "repo": row[3], "number": row[4]}
        found, ms = _timed(partial(connection.execute, requests.OUTSIDE_PULL, pulled))
        assert found.fetchone() is not None
        took.setdefault("outside pull", []).append(ms)
        head = {"id": row[0], "head": row[5], "failure": "held:review2", "who": "hub", "person": False}
        _cursor, ms = _timed(partial(connection.execute, outside_merge.HOLD, head))
        took.setdefault("hold", []).append(ms)
        _cursor, ms = _timed(partial(connection.execute, outside_merge.ASKED, head))
        took.setdefault("asked", []).append(ms)
        _orgs, ms = _timed(partial(outside_hold.moved, connection))
        took.setdefault("hold moved", []).append(ms)
        _unchecked(connection, row, now, took)


def _unchecked(connection: Any, row: Any, now: datetime, took: dict[str, list[float]]) -> None:
    """The statements of the hold of a head without any check, after its read and after a record that finished it."""
    found, ms = _timed(partial(connection.execute, outside_merge.UNCHECKED, (row[0],)))
    assert found.fetchone() == (None,)
    took.setdefault("unchecked", []).append(ms)
    connection.execute(
        "UPDATE hub.pull_record_pull SET merge_asked = NULL, facts = facts || %s WHERE id = %s",
        (Jsonb({"checks": "none", "base_ref": "develop"}), row[0]),
    )
    found, ms = _timed(partial(connection.execute, outside_merge.UNCHECKED, (row[0],)))
    assert found.fetchone() == ("hold",)
    took.setdefault("unchecked, to hold", []).append(ms)
    later = {"org": row[1], "after": UUID(int=0), "limit": outside_merge.LIMIT}
    found, ms = _timed(partial(connection.execute, outside_merge.FINISHED_LATER, later))
    assert [one for one, _later in found.fetchall()] == [row[0]]
    took.setdefault("finished later", []).append(ms)
    failed = outside_checks.Said(str(row[5]), ended=True, passed=False)
    told_rows, ms = _timed(partial(outside_checks.delivered, connection, [row[1]], str(row[3]), failed, now))
    assert told_rows == [(row[0], row[5])]
    took.setdefault("first check named", []).append(ms)
    _cursor, ms = _timed(partial(connection.execute, outside_merge.BARE, {"id": row[0], "now": now}))
    took.setdefault("bare", []).append(ms)
    connection.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:no_checks' WHERE id = %s", (row[0],))
    connection.execute("SAVEPOINT told")
    told_check = {"id": row[0], "head": row[5], "now": now}
    written, ms = _timed(partial(connection.execute, outside_merge.CHECK_TOLD, told_check))
    assert written.rowcount == 1
    took.setdefault("first check ends a hold", []).append(ms)
    connection.execute("ROLLBACK TO SAVEPOINT told")
    connection.execute(
        "UPDATE hub.pull_record_pull SET merge_by = 'person', facts = facts || %s WHERE id = %s",
        (Jsonb({"own_branch": True}), row[0]),
    )
    found, ms = _timed(partial(connection.execute, outside_merge.OWN_BRANCH_HELD, (row[0],)))
    assert found.fetchone() is not None
    took.setdefault("own branch held", []).append(ms)
    _cursor, ms = _timed(partial(connection.execute, outside_merge.CHECKED, (row[0],)))
    took.setdefault("checked", []).append(ms)
    appeared = {"id": row[0], "head": row[5], "now": now}
    written, ms = _timed(partial(connection.execute, outside_merge.APPEARED, appeared))
    assert written.rowcount == 1
    took.setdefault("first check written", []).append(ms)
    ended = {**appeared, "fast": timedelta(seconds=outside_read.READ_SECONDS)}
    written, ms = _timed(partial(connection.execute, outside_merge.CHECK_ENDED, ended))
    assert written.rowcount == 1
    took.setdefault("check that ended orders a read", []).append(ms)


OWNER_EVERY = 4
OWNER_SEED = (
    "UPDATE hub.pull_record_pull SET facts = facts || jsonb_build_object('draft', false, 'head_sha', head_sha),"
    " merge_head = head_sha, merge_base = 'develop', merge_facts = '{}'::jsonb,"
    f" merge_failure = CASE WHEN number %% {OWNER_EVERY} = 0 THEN NULL ELSE 'held:person' END,"
    f" merge_built_at = CASE WHEN number %% {OWNER_EVERY} = 0 THEN %(now)s - interval '5 minutes'"
    " ELSE %(now)s - interval '20 minutes' - make_interval(secs => number %% 300) END,"
    f" updated_at = CASE WHEN number %% {OWNER_EVERY} = 0 THEN %(now)s - interval '1 minute'"
    " ELSE %(now)s - interval '1 day' END"
    f" WHERE org_id = %(org)s AND state = 'open' AND number %% {MERGE_EVERY} = 0",
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
    " SELECT %(wg)s, 1, substr(md5(p.id::text) || md5(p.number::text), 1, 42) || 'A', p.org_id, p.repo, p.number,"
    " 'device', %(now)s - interval '1 day' FROM hub.pull_record_pull p"
    f" WHERE p.org_id = %(org)s AND p.state = 'open' AND p.number %% {MERGE_EVERY} = 0",
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    f" SELECT {V7}, ln.wg_id, ln.epoch, ln.tag, %(task)s, %(session)s, 'created', %(sealed)s, ln.named_at,"
    " ln.named_at FROM hub.pr_link_pull ln WHERE ln.org_id = %(org)s",
    "INSERT INTO hub.pull_record_created (operation_id, org_id, pull_id, kept_at)"
    " SELECT i.id, %(org)s, row_number() OVER (), i.at FROM hub.pr_involvement i WHERE i.task_id = %(task)s",
    "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %(org)s"
    " AND principal_id = (SELECT owner_id FROM hub.task WHERE id = %(task)s)",
    "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
    " SELECT %(org)s, t.owner_id, 'user', 'admin', 0 FROM hub.task t WHERE t.id = %(task)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = %(org)s AND m.principal_id = t.owner_id)",
    "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at)"
    " SELECT %(org)s, owner_id, owner_id, %(now)s - interval '30 minutes' FROM hub.task WHERE id = %(task)s",
)
"""Every open pull request ready for the hub's merge is one an admin whose pull requests the hub merges at once created
through a named link (`owners.OUTSIDE`, the owner's decision of 2026-12-28), named half an hour ago: three of four
built after the naming and held for a person (a fork or a base outside the list, `held:person`), older than every other
build, so `outside_merge.BUILD_DUE` asks `owners.NAMED_SINCE` of each before it finds one due; the fourth changed after
its build, due."""


@pytest.mark.timing
def test_the_hubs_merge_of_an_owners_pull_requests_outside_the_core_repositories_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    task, session = ops.session()
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    for statement in OWNER_SEED:
        owner.execute(statement, {**params, "session": session, "sealed": "A" * 379})
    held = owner.execute(
        "SELECT count(*) FROM hub.pull_record_pull WHERE org_id = %s AND merge_failure = 'held:person'",
        (ops.desk.org,),
    ).fetchone()
    assert held is not None
    assert held[0] > 700
    involved = ("hub.pr_link_pull", "hub.pr_involvement", "hub.pull_record_created")
    seeded = (*SEEDED, *involved, "hub.org_merge_owner", "hub.org_member")
    owner.execute("ANALYZE " + ", ".join(seeded))
    quiet(migrated_db, *seeded)
    took: dict[str, list[float]] = {}
    for _round in range(ROUNDS):
        ops.hub.clock.advance(1)
        _owner_jobs(ops, took)
    for case, found in took.items():
        print(f"{case}: {len(found)} calls, slowest {max(found):.1f} ms, median {sorted(found)[len(found) // 2]:.1f}")
    # the two statements with `owners.OUTSIDE` as pieces of measured work (ADR-3753, Review 1 of #4172, finding 3)
    measured_work("merge_owners.outside_build_due", max(took["owner build due"]) / 1000, "outside_merge.BUILD_DUE")
    measured_work("merge_owners.outside_row", max(took["owner row"]) / 1000, "outside_merge.ROW")


def _owner_jobs(ops: Ops, took: dict[str, list[float]]) -> None:
    """The reader pass's `outside_merge.BUILD_DUE` past the owner's rows held for a person, its build of the row found
    (`outside_merge.KEEP`), and the job's `outside_merge.ROW` of one held row, which names it the owner's."""
    now = ops.hub.clock()
    stale = now - timedelta(seconds=hubfacts.MAX_AGE_S)
    with ops.hub.pool.connection() as connection, connection.transaction():
        due = {"org": ops.desk.org, "stale": stale, "limit": outside_merge.PER_PASS}
        found, ms = _timed(partial(connection.execute, outside_merge.BUILD_DUE, due))
        rows = found.fetchall()
        took.setdefault("owner build due", []).append(ms)
        assert len(rows) == outside_merge.PER_PASS
        assert rows[0][2] % OWNER_EVERY == 0, rows
        connection.execute(outside_merge.KEEP, outside_merge.keep_params(rows[0], None, "moved", now))
        named = connection.execute(
            "SELECT repo, number FROM hub.pull_record_pull WHERE org_id = %s AND merge_failure = 'held:person'"
            " AND number > %s ORDER BY number LIMIT 1",
            (ops.desk.org, rows[0][2]),
        ).fetchone()
        assert named is not None
        found, ms = _timed(partial(connection.execute, outside_merge.ROW, (ops.desk.org, *named)))
        row = found.fetchone()
        took.setdefault("owner row", []).append(ms)
        since = now - outside_missing.SINCE
        asked = {"org": ops.desk.org, "since": since, "limit": outside_missing.LIMIT}
        found, ms = _timed(partial(connection.execute, outside_missing.MISSING, asked))
        assert found.fetchall() == []  # every created pull request has its row
        took.setdefault("created without a row", []).append(ms)
        assert row is not None
        assert row[outside_merge.OWNED] is False  # outside the core repositories never (`owners.OUTSIDE`, #4172)


LINK_TASKS, UNNAMED = 20, 500
LINK_SEED = (
    # each pull request with its named link of one of the other tasks, every tenth set `off`
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT p.wg_id, 1,"
    " substr(md5(p.id::text) || md5(p.number::text), 1, 42) || 'A', (%(tasks)s::uuid[])[1 + p.number %% %(count)s],"
    " gen_random_uuid(), %(now)s FROM hub.pull_record_pull p WHERE p.org_id = %(org)s",
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
    " SELECT p.wg_id, 1, substr(md5(p.id::text) || md5(p.number::text), 1, 42) || 'A', p.org_id, p.repo, p.number,"
    " 'device', %(now)s FROM hub.pull_record_pull p WHERE p.org_id = %(org)s",
    # links without a name of the task every row belongs to, none `off`: all of them are looked at
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %(wg)s, 2,"
    " substr(md5(n::text) || md5((n + 7)::text), 1, 42) || 'A', %(task)s, gen_random_uuid(), %(now)s"
    f" FROM generate_series(1, {UNNAMED}) n",
    "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
    " SELECT n.wg_id, n.epoch, n.tag, CASE WHEN n.number %% 10 = 0 THEN 'off' ELSE 'inherit' END, '{}', %(user)s,"
    " %(now)s FROM hub.pr_link_pull n",
    "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
    " SELECT l.wg_id, l.epoch, l.tag, 'inherit', '{}', %(user)s, %(now)s FROM hub.pr_link l WHERE l.epoch = 2",
    # the lists count the links still open of a workgroup anew at each setting: one in ten, and those without a name,
    # which is four times those of `contexts/test_pr_links_timing.py`, where that statement is measured
    "UPDATE hub.pr_link_state s SET state = 'ended', reason = 'closed' FROM hub.pr_link_pull n"
    " WHERE s.wg_id = n.wg_id AND s.epoch = n.epoch AND s.tag = n.tag AND n.number %% 10 <> 0",
    # every open pull request is ready for the merge with an old build: with an `off` held for it, else for good
    "UPDATE hub.pull_record_pull SET facts = facts || jsonb_build_object('draft', false, 'head_sha', head_sha),"
    " merge_head = head_sha, merge_base = 'develop', merge_facts = '{}'::jsonb,"
    " merge_failure = CASE WHEN number %% 10 = 0 THEN 'held:opt_out' ELSE 'held:release_base' END,"
    " merge_built_at = %(now)s - interval '20 minutes', updated_at = %(now)s - interval '1 day'"
    " WHERE org_id = %(org)s AND state = 'open'",
)
"""The links of the pull requests with their names and settings (`requests.OUTSIDE_OFF`)."""
TIE_SEED = (
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at) SELECT gen_random_uuid(), %(org)s,"
    " found.repo, %(now)s, %(now)s FROM (SELECT DISTINCT repo FROM hub.pull_record_pull WHERE org_id = %(org)s) found",
    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
    f" SELECT {V7}, ln.wg_id, ln.epoch, ln.tag, %(task)s, gen_random_uuid(), 'pushed', repeat('A', 379), %(now)s,"
    " %(now)s FROM hub.pr_link_pull ln WHERE ln.org_id = %(org)s",
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)"
    " SELECT i.id, ln.org_id, r.id, ln.number, i.task_id, i.session_id, gen_random_uuid(), 'pushed', 'operation', i.at"
    " FROM hub.pr_involvement i JOIN hub.pr_link_pull ln USING (wg_id, epoch, tag)"
    " JOIN hub.core_repo r ON r.org_id = ln.org_id AND r.full_name = ln.repo WHERE i.role = 'pushed'",
)
"""The organization listed the repositories once and every named link is tied to its pull request from then, so each
search for an `off` also follows the ties (`requests.TIED_LINKS`)."""
TIES = ("hub.core_repo", "hub.pr_involvement", "hub.core_pull_task")


@pytest.mark.timing
def test_the_opt_out_of_any_link_outside_the_core_repositories_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The statements that look for an `off` of any link: `outside_merge.ROW`, the merge executor's
    `requests.PULL_OFF`, `outside_merge.BUILD_DUE` and `requests.RELEASE` over every row held for an `off` (Review 1
    of #4723), the settings of 50 links as a report reads them (`store.links`) and a person's take-back
    (`store._TAKE_BACK_NAMED`), each on another pull request per round."""
    task, _session = ops.session()
    tasks = [ops.session()[0] for _ in range(LINK_TASKS)]
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    for statement in (*LINK_SEED, *TIE_SEED):
        owner.execute(statement, {**params, "tasks": tasks, "count": LINK_TASKS, "user": ops.scene.writer.id})
    seeded = (*SEEDED, "hub.pr_link", "hub.pr_link_state", "hub.pr_link_pull", "hub.pr_link_auto_merge", *TIES)
    owner.execute("ANALYZE " + ", ".join(seeded))
    quiet(migrated_db, *seeded)
    links = owner.execute("SELECT wg_id::text, epoch, tag, repo, number FROM hub.pr_link_pull LIMIT 1000").fetchall()
    took: dict[str, list[float]] = {}
    with ops.hub.pool.connection() as connection:
        for round_ in range(ROUNDS):
            wg, epoch, link_tag, repo, number = links[round_ * 50]
            found, ms = _timed(partial(connection.execute, outside_merge.ROW, (ops.desk.org, repo, number)))
            row = found.fetchone()
            assert row is not None
            assert row[outside_merge.OFF] is (number % 10 == 0)
            took.setdefault("row", []).append(ms)
            pull = {"org": ops.desk.org, "repo": repo, "number": number}
            found, ms = _timed(partial(connection.execute, f"SELECT {requests.PULL_OFF}", pull))
            assert found.fetchone() == (number % 10 == 0,)
            took.setdefault("executor", []).append(ms)
            stale = now - timedelta(seconds=hubfacts.MAX_AGE_S)
            due = {"org": ops.desk.org, "stale": stale, "limit": outside_merge.PER_PASS}
            found, ms = _timed(partial(connection.execute, outside_merge.BUILD_DUE, due))
            assert found.fetchall() == []
            took.setdefault("build due, all held", []).append(ms)
            found, ms = _timed(partial(connection.execute, requests.RELEASE, {"org": ops.desk.org}))
            # the first round before any take-back: every `off` stands; each later one ends what the last took back
            assert round_ > 0 or found.fetchall() == []
            took.setdefault("release, all held", []).append(ms)
            keys = [(key[0], key[1], key[2]) for key in links[round_ * 50 : round_ * 50 + 50]]
            shown, ms = _timed(partial(store.links, connection, keys))
            assert len(shown) == 50
            took.setdefault("report", []).append(ms)
            key = {"wg": wg, "epoch": epoch, "tag": link_tag}
            setting = {"setting": "inherit", "user": ops.scene.writer.id, "now": now}
            _cursor, ms = _timed(partial(connection.execute, store._TAKE_BACK_NAMED, {**setting, **key}))
            took.setdefault("take back", []).append(ms)
    # Review 2 of #4791: the two statements of the owner's case above, here past the links' settings and no row due
    measured_work("outside_hold.opt_out_build_due", max(took["build due, all held"]) / 1000, "outside_merge.BUILD_DUE")
    measured_work("outside_hold.opt_out_row", max(took["row"]) / 1000, "outside_merge.ROW")
    _within(took)


def _within(took: dict[str, list[float]]) -> None:
    """Print the figures and hold each call to the bound."""
    for case, times in took.items():
        print(f"{case}: {len(times)} calls, slowest {max(times):.1f} ms, median {sorted(times)[len(times) // 2]:.1f}")
    slowest = max(max(times) for times in took.values())
    assert slowest <= BOUND_MS, f"a call took {slowest:.1f} ms ({took})"


ONE_UNNAMED = (
    "UPDATE hub.pr_link_auto_merge SET setting = 'inherit' WHERE setting = 'off'",
    "UPDATE hub.pr_link_auto_merge SET setting = 'off' WHERE (wg_id, epoch, tag) ="
    " (SELECT wg_id, epoch, tag FROM hub.pr_link WHERE epoch = 2 ORDER BY tag DESC LIMIT 1)",
)
"""No named link is `off` any more; of the task's `UNNAMED` unnamed links the last one alone is."""


@pytest.mark.timing
def test_holds_of_one_unnamed_link_among_many_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4723: every pull request held for an `off` rests on one of the `UNNAMED` unnamed links of the task
    they share, the case in which each row's own search walks all of them; measured are the statements that ask it of
    one row and the one that asks it of all of them (`requests.RELEASE`), which ends none or as many as it may."""
    task, _session = ops.session()
    tasks = [ops.session()[0] for _ in range(LINK_TASKS)]
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    for statement in (*LINK_SEED, *TIE_SEED):
        owner.execute(statement, {**params, "tasks": tasks, "count": LINK_TASKS, "user": ops.scene.writer.id})
    for statement in ONE_UNNAMED:
        owner.execute(statement)
    seeded = (*SEEDED, "hub.pr_link", "hub.pr_link_state", "hub.pr_link_pull", "hub.pr_link_auto_merge", *TIES)
    owner.execute("ANALYZE " + ", ".join(seeded))
    quiet(migrated_db, *seeded)
    held = owner.execute(
        "SELECT repo, number FROM hub.pull_record_pull WHERE merge_failure = 'held:opt_out' ORDER BY number"
    ).fetchall()
    assert len(held) > 1000
    unnamed = owner.execute("SELECT wg_id, epoch, tag FROM hub.pr_link_auto_merge WHERE setting = 'off'").fetchall()
    assert len(unnamed) == 1
    due = {
        "org": ops.desk.org,
        "stale": now - timedelta(seconds=hubfacts.MAX_AGE_S),
        "limit": outside_merge.PER_PASS,
    }
    release = {"org": ops.desk.org}
    took: dict[str, list[float]] = {}
    with ops.hub.pool.connection() as connection:
        for repo, number in held[:ROUNDS]:
            found, ms = _timed(partial(connection.execute, outside_merge.ROW, (ops.desk.org, repo, number)))
            row = found.fetchone()
            assert row is not None
            assert row[outside_merge.OFF] is True
            took.setdefault("one unnamed: row", []).append(ms)
            for case, statement, values in (
                ("build due", outside_merge.BUILD_DUE, due),
                ("release, none ends", requests.RELEASE, release),
            ):
                found, ms = _timed(partial(connection.execute, statement, values))
                assert found.fetchall() == []  # the one `off` holds them all
                took.setdefault(f"one unnamed: {case}", []).append(ms)
            left, ms = _timed(partial(outside_follow.still, ops.hub.pool, UUID(str(ops.desk.org))))
            assert left == frozenset()
            took.setdefault("one unnamed: what is left, none", []).append(ms)
        # Review 2 of #4791: the held rows by their index, never by a walk of the table
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + requests.RELEASE, release).fetchall())
    assert "Seq Scan on pull_record_pull" not in plan, plan
    assert "using pull_record_pull_opt_out" in plan, plan
    _ended_at_once(ops, owner, monkeypatch, unnamed[0], took)
    _within(took)


def _ended_at_once(
    ops: Ops,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    key: tuple[Any, ...],
    took: dict[str, list[float]],
) -> None:
    """Review 2 of #4791: the one `off` `key` that holds them all ends, and as many holds as one statement ends go with
    it, each through the triggers of the row; the statement alone and the whole request of the person's setting."""
    still = "SELECT count(*) FROM hub.pull_record_pull WHERE merge_failure = 'held:opt_out'"
    off = "UPDATE hub.pr_link_auto_merge SET setting = %s WHERE (wg_id, epoch, tag) = (%s, %s, %s)"
    hold = (
        "UPDATE hub.pull_record_pull SET merge_failure = 'held:opt_out'"
        " WHERE state = 'open' AND merge_failure IS NULL AND number %% 10 = 0 AND org_id = %s"
    )
    held = cast(tuple[int], owner.execute(still).fetchone())[0]
    put = partial(
        ops.scene.writer.browser.put,
        f"/v1/workgroups/{key[0]}/pr-links/{key[1]}/{key[2]}/auto-merge",
        json={"setting": "inherit"},
    )
    for _round in range(ROUNDS):
        owner.execute(off, ("inherit", *key))
        with ops.hub.pool.connection() as connection:
            found, ms = _timed(partial(connection.execute, requests.RELEASE, {"org": ops.desk.org}))
            assert len(found.fetchall()) == requests.RELEASE_ROWS
        took.setdefault(f"{requests.RELEASE_ROWS} holds end", []).append(ms)
        owner.execute(hold, (ops.desk.org,))
        owner.execute(off, ("off", *key))
        assert owner.execute(still).fetchone() == (held,)
        whole = f"{requests.RELEASE_ROWS} holds end, the whole request"
        took.setdefault(whole, []).append(_at_the_hub(monkeypatch, put, "/auto-merge"))
        assert owner.execute(still).fetchone() == (held - requests.RELEASE_ROWS,)
        owner.execute(hold, (ops.desk.org,))


HELD_BY_HUB = (
    "UPDATE hub.pull_record_pull SET facts = facts || jsonb_build_object('base_ref', 'develop'),"
    " merge_failure = 'held:pr_text', merge_by = 'hub' WHERE org_id = %(org)s AND state = 'open' AND number %% 10 = 0"
)
"""Every tenth open pull request is held for its text, and the hub merges it once that is repaired."""
ROLE_LATER = (
    "UPDATE hub.task SET owner_id = %(person)s WHERE id = %(task)s",
    "UPDATE hub.pull_record_pull SET by_person = true WHERE org_id = %(org)s AND merge_by = 'hub'",
)
"""The task that created every pull request is that of a member, so each is left to a person until the role changes."""


@pytest.mark.timing
def test_who_can_merge_many_held_pull_requests_follows_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4788: one unnamed link of the one task, or the role of its person, decides who merges each of the
    held pull requests. Measured are `outside_follow.FOLLOW` when it changes none and as many as it may, each through
    the triggers of the row, the whole request of the setting and the whole append of the role."""
    task, session = ops.session()
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    tasks = [ops.session()[0] for _ in range(LINK_TASKS)]
    for statement in (*LINK_SEED, *TIE_SEED):
        owner.execute(statement, {**params, "tasks": tasks, "count": LINK_TASKS, "user": ops.scene.writer.id})
    owner.execute("UPDATE hub.pr_link_auto_merge SET setting = 'inherit' WHERE setting = 'off'")
    for statement in OWNER_SEED[2:5]:  # the creation of each by the one task and its person as an admin
        owner.execute(statement, {**params, "session": session, "sealed": "A" * 379})
    owner.execute(HELD_BY_HUB, {"org": ops.desk.org})
    links = ("hub.pr_link", "hub.pr_link_state", "hub.pr_link_pull", "hub.pr_link_auto_merge")
    seeded = (*SEEDED, *links, *TIES)
    owner.execute("ANALYZE " + ", ".join(seeded))
    quiet(migrated_db, *seeded)
    who = "SELECT hold_by, count(*) FROM hub.pull_record_pull WHERE hold = 'held:pr_text' GROUP BY 1 ORDER BY 1"
    [(merger, held)] = owner.execute(who).fetchall()
    assert merger == "hub"
    assert held > 1000
    moved = [("hub", held - outside_follow.FOLLOW_ROWS), ("person", outside_follow.FOLLOW_ROWS)]
    wg, epoch, tag_ = _one_unnamed(owner)
    setting = "UPDATE hub.pr_link_auto_merge SET setting = %s WHERE (wg_id, epoch, tag) = (%s, %s, %s)"
    back = "UPDATE hub.pull_record_pull SET by_person = false WHERE by_person"
    path = f"/v1/workgroups/{wg}/pr-links/{epoch}/{tag_}/auto-merge"
    follow = {"org": ops.desk.org}
    took: dict[str, list[float]] = {}
    for _round in range(ROUNDS):
        for case, value, rows in (("none", "inherit", 0), ("as many as it may", "off", outside_follow.FOLLOW_ROWS)):
            owner.execute(setting, (value, wg, epoch, tag_))
            with ops.hub.pool.connection() as connection:
                found, ms = _timed(partial(connection.execute, outside_follow.FOLLOW, follow))
                assert found.rowcount == rows
                took.setdefault(f"who can merge follows, {case}", []).append(ms)
            left, ms = _timed(partial(outside_follow.still, ops.hub.pool, UUID(str(ops.desk.org))))
            assert len(left) == (held - rows if rows else 0)  # of the more than 1,000 held rows the rest, by its IDs
            took.setdefault(f"what is left, {case}", []).append(ms)
        assert owner.execute(who).fetchall() == moved
        owner.execute(back)
        owner.execute(setting, ("inherit", wg, epoch, tag_))
        put = partial(ops.scene.writer.browser.put, path, json={"setting": "off"})
        took.setdefault("the whole setting", []).append(_at_the_hub(monkeypatch, put, "/auto-merge"))
        assert owner.execute(who).fetchall() == moved
        owner.execute(back)
        owner.execute(setting, ("inherit", wg, epoch, tag_))
    _by_its_index(ops)
    _judged_again(ops, owner, took)
    _roles(ops, owner, monkeypatch, task, took)
    _admitted(ops, owner, task, took)
    _within(took)
    # Review 2 of #4956: a pass that changes nothing reads every row, so it may be the slower one
    slowest = max(max(times) for case, times in took.items() if case.startswith("who can merge follows")) / 1000
    measured_work("outside_hold.follow", slowest, f"the slower of no row and {outside_follow.FOLLOW_ROWS} at once")


def _by_its_index(ops: Ops) -> None:
    """`outside_follow.FOLLOW` reads the held rows by their index, never by a walk of the table."""
    with ops.hub.pool.connection() as connection:
        lines = connection.execute("EXPLAIN " + outside_follow.FOLLOW, {"org": ops.desk.org}).fetchall()
    plan = "\n".join(str(row[0]) for row in lines)
    assert "Seq Scan on pull_record_pull" not in plan, plan
    assert "pull_record_pull_hub_merges" in plan, plan


def _judged_again(ops: Ops, owner: psycopg.Connection[Any], took: dict[str, list[float]]) -> None:
    """The statements of `outside_merge.judge_again` while every held row waits for it, each round a whole
    transaction of it; nothing is left of a round in the next one."""
    owner.execute("UPDATE hub.pull_record_pull SET merge_by = NULL WHERE hold IS NOT NULL")
    for _round in range(ROUNDS):
        with ops.hub.pool.connection() as connection, connection.transaction():
            found, ms = _timed(partial(connection.execute, outside_merge.AGAIN, {"org": ops.desk.org}))
            rows = found.fetchall()
            assert len(rows) == outside_merge.AGAIN_ROWS
            took.setdefault("judge again, the rows", []).append(ms)
            for row_id, repo, number, hold in rows:
                merger, ms = _timed(partial(outside_merge.merger_at, connection, ops.desk.org, repo, number, hold))
                took.setdefault("judge again, one row", []).append(ms)
                assert merger is not None
                kept = {"id": row_id, "who": merger[1], "person": merger[2]}
                _cursor, ms = _timed(partial(connection.execute, outside_merge.JUDGED, kept))
                took.setdefault("judge again, one write", []).append(ms)
    owner.execute("UPDATE hub.pull_record_pull SET merge_by = 'hub' WHERE hold IS NOT NULL")


def _admitted(ops: Ops, owner: psycopg.Connection[Any], task: str, took: dict[str, list[float]]) -> None:
    """Every held row is held for the role of the one person: `outside_follow.ADMIT` while the person is a member, and
    as many holds as it may end once the person is an admin."""
    owner.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:not_admin' WHERE merge_failure LIKE 'held:%'")
    role = (
        "UPDATE hub.org_member SET role = %s WHERE org_id = %s AND kind = 'user'"
        " AND principal_id = (SELECT owner_id FROM hub.task WHERE id = %s)"
    )
    for _round in range(ROUNDS):
        for case, value, rows in (("none", "member", 0), ("as many as it may", "admin", requests.RELEASE_ROWS)):
            owner.execute(role, (value, ops.desk.org, task))
            with ops.hub.pool.connection() as connection:
                found, ms = _timed(partial(connection.execute, outside_follow.ADMIT, {"org": ops.desk.org}))
                assert len(found.fetchall()) == rows
            took.setdefault(f"holds for a role end, {case}", []).append(ms)


def _one_unnamed(owner: psycopg.Connection[Any]) -> tuple[Any, ...]:
    """The last of the `UNNAMED` links without a name of the task every pull request belongs to."""
    last = "SELECT wg_id, epoch, tag FROM hub.pr_link WHERE epoch = 2 ORDER BY tag DESC LIMIT 1"
    return cast(tuple[Any, ...], owner.execute(last).fetchone())


def _at_the_hub(monkeypatch: pytest.MonkeyPatch, call: Callable[[], Any], route: str) -> float:
    """The time of the one request `call` sends to `route`, which the hub answers 200, at the hub in ms; its longest
    statements are printed."""
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    answer = call()
    assert answer.status_code == 200, answer.text
    snapshot = figures.snapshot()
    [found] = [one for one in snapshot.routes if one.route.endswith(route)]
    longest = sorted((one for one in snapshot.statements if one.owner.endswith(route)), key=lambda one: -one.seconds)
    parts = "; ".join(f"{one.seconds * 1000:.1f} ms {one.shape.text[:60]!r}" for one in longest[:6])
    whole = sum(one.seconds for one in longest) * 1000
    print(f"{route}: {found.largest * 1000:.1f} ms, {whole:.1f} ms in {len(longest)} statements: {parts}")
    return float(found.largest * 1000)


def _roles(
    ops: Ops, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, task: str, took: dict[str, list[float]]
) -> None:
    """Each round another member becomes an admin, whose task created all the held pull requests: the whole append."""
    draft, admin = ops.scene.draft, ops.scene.admin
    left = "SELECT count(*) FROM hub.pull_record_pull WHERE by_person"
    for _round in range(ROUNDS):
        person = ops.scene.world.user()
        ops.scene.world.join(draft, person)
        for statement in ROLE_LATER:
            owner.execute(statement, {"person": person.id, "task": task, "org": ops.desk.org})
        before = cast(tuple[int], owner.execute(left).fetchone())[0]
        draft.add("role", admin, subject=person.id, role="admin")
        took.setdefault("the whole append of a role", []).append(
            _at_the_hub(monkeypatch, partial(draft.post, admin), "/log")
        )
        assert owner.execute(left).fetchone() == (before - outside_follow.FOLLOW_ROWS,)


FAN = 200
"""The links of one pull request under as many key epochs, each set `off` (`FAN_SEED`)."""
FAN_SEED = (
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT %(wg)s, 10 + n,"
    " substr(md5(n::text) || md5((n + 9)::text), 1, 42) || 'A', %(task)s, gen_random_uuid(), %(now)s"
    f" FROM generate_series(1, {FAN}) n",
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
    " SELECT wg_id, epoch, tag, %(org)s, %(repo)s, 1, 'device', %(now)s FROM hub.pr_link WHERE epoch > 10",
    "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
    " SELECT wg_id, epoch, tag, 'off', '{}', %(user)s, %(now)s FROM hub.pr_link WHERE epoch > 10",
)


@pytest.mark.timing
def test_a_persons_setting_that_takes_back_many_offs_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4723: the whole request of a person's `inherit` that takes back the `off` of `FAN` - 1 other links
    of the pull request, each audited under the shared audit lock; the first test's take-back found no other link.
    Measured at the hub (`agent_hub.http.timing`), every request, the first one included: the test client's own start
    before its first request is no time of the hub."""
    task, _session = ops.session()
    now = ops.hub.clock()
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": now, "facts": Jsonb(FACTS)}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "repo": REPO})
    for statement in FAN_SEED:
        owner.execute(statement, {**params, "repo": REPO, "user": ops.scene.writer.id})
    seeded = (*SEEDED, "hub.pr_link", "hub.pr_link_state", "hub.pr_link_pull", "hub.pr_link_auto_merge")
    owner.execute("ANALYZE " + ", ".join(seeded))
    quiet(migrated_db, *seeded)
    [(wg, epoch, link_tag)] = owner.execute("SELECT wg_id, epoch, tag FROM hub.pr_link WHERE epoch = 11").fetchall()
    path = f"/v1/workgroups/{wg}/pr-links/{epoch}/{link_tag}/auto-merge"
    put = partial(ops.scene.writer.browser.put, path, json={"setting": "inherit"})
    left = "SELECT count(*) FROM hub.pr_link_auto_merge WHERE setting = 'off'"
    took: dict[str, list[float]] = {}
    for _round in range(ROUNDS):
        assert owner.execute(left).fetchone() == (FAN,)
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        answer = put()
        assert (answer.status_code, answer.json()["setting"]) == (200, "inherit")
        [route] = [found for found in figures.snapshot().routes if found.route.endswith("/auto-merge")]
        took.setdefault(f"take back {FAN - 1}, the whole request", []).append(route.largest * 1000)
        assert owner.execute(left).fetchone() == (0,)
        owner.execute("UPDATE hub.pr_link_auto_merge SET setting = 'off'")
    _within(took)


def _report(
    figures: timing.Timings,
    took: dict[str, list[float]],
    ran: tuple[str, ...] = (outside.LISTED, outside_ready.READY, outside_ready.MARK),
) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound; `ran` are the
    statements the route must have sent."""
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == OPERATIONS]
    hub = max((found.largest for found in snapshot.routes if f"{found.method} {found.route}" == OPERATIONS), default=0)
    longest = max(statements, key=lambda kept: kept.largest)
    digests = {kept.shape.digest for kept in statements}
    for statement in ran:
        assert timing.shape_of(statement).digest in digests, digests
    print(
        f"{OPERATIONS}: slowest {hub * 1000:.1f} ms at the hub; {sum(kept.count for kept in statements)} statements,"
        f" the longest {longest.largest * 1000:.1f} ms ({longest.shape.text[:150]!r})"
    )
    assert hub * 1000 <= BOUND_MS, f"{OPERATIONS}: a request took {hub * 1000:.1f} ms at the hub"
    assert longest.largest * 1000 <= BOUND_MS, f"{OPERATIONS}: a statement over {BOUND_MS} ms: {longest}"
    for case, found in took.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} calls, slowest {max(found):.1f} ms, median {median:.1f}")
    assert snapshot.failures == 0
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a call took {slowest:.1f} ms ({took})"
