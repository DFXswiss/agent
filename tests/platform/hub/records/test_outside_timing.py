"""The calls of the records outside the core repositories answer within the maximum at a production-like volume (the
owner's rule for every Agent API endpoint, ADR-1191 section 6; switch `pull_records_all_repositories`,
`agent_hub.records.outside`), measured at the hub (`agent_hub.http.timing`) and from the client's call to its answer.

Volume: `PULLS` rows of `hub.pull_record_pull` of the organization, each with `RECORDS` review records (both runs at
earlier heads) and `TODOS` to-dos of their records; the measured pull request with `BUSY` earlier records and to-dos.

Measured, `ROUNDS` times each: the involvement row of a push that names the head (`POST /v1/device/pr-involvement`, the
row moves to the round's head), the review record of the round's head (`POST /v1/device/operations`, H3f outside,
accepted), the first page of its records with the row and the records of its head and the page after it, the first 10
records of its earlier heads with their total, the findings of the round's record, the first page of its to-dos, a
person's to-do of the task done by it at the round's head (`POST /v1/tasks/{task}/todos/{todo}/done`), and the device's
review facts of the round's head with and without the number and of the round's earlier head without it (`GET
/v1/device/core-reviews/...`, `agent_hub.pulls.device_reviews` outside the core list, #2433). After the rounds the
verdicts of a head the hub does not keep and of another task (`_true_heads`, ADR-4405), at a head GitHub named to the
hub already too, and the late registration of an older push (`_told_heads`, #5878). Every request and every
statement of those routes must hold the bound, no percentile (ADR-1191 section 2); the test prints the figures of the
hub call inventory. The test marked `timing` holds the bound; the test of every run (ADR-3753) makes one round of the
same calls beside a few pull requests, with the same answers and statements, and judges no time."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterator
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
from agent_hub.operations import limits, review_records
from agent_hub.records import outside, store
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
from tests.platform.hub.contexts.test_ready_outside_hub import by_admin
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

PULLS, RECORDS, TODOS, BUSY = 20_000, 4, 2, 400
ROUNDS = 20
BOUND_MS = maximum.DEFAULT_MS
GRACE_S = 301
"""A little more than `agent_hub.records.outside.GRACE`: a read of the session counts again after a push."""
REPO = "example-org/measured"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,
  updated_at, open_blockers, todos_left)
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), n, lpad(to_hex(n), 40, '0'), %(task)s,
  %(now)s - interval '1 day', %(now)s - interval '1 day', %(now)s - interval '1 day', 1, %(todos)s
FROM generate_series(1, %(pulls)s) n;
INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.id, p.number, 'review', lpad(to_hex(k), 40, 'f'), {V7}, %(task)s,
  %(now)s - make_interval(mins => k), 1 + k %% 2, 1, ARRAY['model-a'], 1, 1, 0
FROM hub.pull_record_pull p CROSS JOIN generate_series(1, %(records)s) k
WHERE p.org_id = %(org)s;
INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, record_id, record_position, pull_id,
  number, created_at, state, state_at)
SELECT {V7}, %(org)s, %(wg)s, %(task)s, row_number() OVER (ORDER BY r.id) + %(start)s, 'review', r.id, 1, r.pull_id,
  r.number, %(now)s, 'open', %(now)s
FROM hub.pull_record r WHERE r.org_id = %(org)s AND r.pull_id IS NOT NULL AND r.run = 1
"""
"""The other pull requests outside the core repositories, their records and to-dos."""
BUSY_RECORDS = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, at)
SELECT {V7}, p.org_id, p.wg_id, p.id, 1, 'notice', lpad(to_hex(k), 40, 'e'), %(now)s - make_interval(secs => k)
FROM hub.pull_record_pull p CROSS JOIN generate_series(1, %(busy)s) k
WHERE p.org_id = %(org)s AND p.repo = %(repo)s
"""
"""The earlier records of the measured pull request."""
COVERED = 120
COVERED_SEED = f"""
INSERT INTO hub.covered_repo (id, org_id, full_name, state, due_at, first_seen_at)
SELECT {V7}, %(org)s, CASE WHEN r = 1 THEN %(repo)s ELSE 'example-org/covered-' || r END, 'covered', %(now)s, %(now)s
FROM generate_series(1, %(covered)s) r;
INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,
  created_at, updated_at, changed_at)
SELECT {V7}, %(org)s, c.id, n, 'x', 'someone', true, 'open', 'develop', 'feature-' || n, lpad(to_hex(n), 40, '0'),
  %(now)s, %(now)s, %(now)s
FROM hub.covered_repo c CROSS JOIN generate_series(1, 1 + %(pulls)s / %(covered)s) n WHERE c.org_id = %(org)s
"""
"""What GitHub's deliveries named to the hub: the covered repositories with their open pull requests, one of them the
measured one."""
SEEDED = ("hub.pull_record_pull", "hub.pull_record", "hub.task_todo_item")
FINDINGS = "GET /v1/orgs/{org}/records/{record}/findings"
"""The findings of a record outside the core repositories: the record, its row's name (`store.OUTSIDE_NAMES`, primary
key) and the organization's list (`outside.LISTED`, `core_repo_listed_name`), then its findings."""
REVIEWS = "GET /v1/device/core-reviews/{owner}/{name}/{head}"
"""The device's review facts of a head outside the core list: whether the device's one organization lists the
repository, the row by number or head, and the review records of the row's head."""
ROUTES = (
    "POST /v1/device/pr-involvement",
    "POST /v1/device/operations",
    "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records",
    FINDINGS,
    "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos",
    "POST /v1/tasks/{task}/todos/{todo}/done",
    REVIEWS,
)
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
"""The fixtures of the contexts suites (`tests/platform/hub/contexts/conftest.py`), taken as
`tests/platform/hub/records/test_outside_hub_timing.py` takes them: for this module alone."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def _head(round_: int) -> str:
    return f"c{round_:039x}"


def _timed[T](call: Callable[[], T]) -> tuple[T, float]:
    """The answer of `call` and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = call()
    return response, (time.perf_counter() - start) * 1000


def _calls(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> tuple[timing.Timings, dict[str, list[float]]]:
    """`ROUNDS` rounds of the calls on the seeded volume, each judged by its answer and its statements; the figures at
    the hub and from the client in ms."""
    task, session = ops.session()
    # the measured pull request: created by the session's task (not measured), with its busy history
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": 1, "head_sha": _head(ROUNDS + 1)}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": ops.hub.clock(), "todos": TODOS}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "records": RECORDS, "start": 0})
    owner.execute(BUSY_RECORDS, {**params, "busy": BUSY, "repo": REPO})
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    quiet(migrated_db, *SEEDED)
    base = f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/1"
    reader, writer = ops.scene.reader.browser, ops.scene.writer.browser
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {}
    for round_ in range(ROUNDS):
        ops.hub.clock.advance(1)
        head = _head(round_)
        pushed = done(ops, session, "github.push")
        answer, ms = _timed(partial(involve, ops, session, pushed, "pushed", pull={**pull, "head_sha": head}))
        assert answer == (200, {"replayed": False})
        took.setdefault("pushed", []).append(ms)
        body = verdict(ops, session, repo=REPO, number=1, head_sha=head)
        registered, ms = _timed(partial(ops.register, body))
        assert told(registered.json()) == ACCEPTED
        took.setdefault("record", []).append(ms)
        first, ms = _timed(partial(reader.get, base + "/records"))
        assert first.status_code == 200, first.text
        assert first.json()["pull"]["head_sha"] == head
        assert [item["head_sha"] for item in first.json()["head_records"]] == [head]
        took.setdefault("records", []).append(ms)
        later, ms = _timed(partial(reader.get, base + "/records", params={"before": first.json()["next"]}))
        assert later.status_code == 200, later.text
        took.setdefault("records before", []).append(ms)
        earlier, ms = _timed(partial(reader.get, base + "/records", params={"limit": "10", "heads": "earlier"}))
        assert earlier.status_code == 200, earlier.text
        assert (len(earlier.json()["records"]), earlier.json()["total"]) == (10, BUSY + RECORDS + round_)
        took.setdefault("records of the earlier heads", []).append(ms)
        took.setdefault("findings", []).append(_findings(reader, ops.desk.org, first.json()))
        todos, ms = _timed(partial(reader.get, base + "/todos"))
        assert todos.status_code == 200, todos.text
        took.setdefault("todos", []).append(ms)
        took.setdefault("todo done", []).append(_todo_done(writer, task, head))
        _device_reads(ops.fleet.client(ops.device), head, _head(ROUNDS + 1), took)
    _true_heads(ops, owner, session, took)
    _reads_the_list(figures)
    _reads_the_rows(figures)
    assert figures.snapshot().failures == 0
    return figures, took


def _true_heads(ops: Ops, owner: psycopg.Connection[Any], session: str, took: dict[str, list[float]]) -> None:
    """The verdicts of ADR-4405, `ROUNDS` times each: one of a head the hub does not keep, which waits for its read
    (`503`) and is refused after the wait (`head_not_seen`), the same head with the session's own read of
    GitHub, which moves the row, one of another task (`other_task`), and one of another task of an admin with a
    later read of the kept head, which stores the record and the time of that read."""
    other, stranger = ops.session()
    # a row the hub reads, so a verdict of another head waits for that read
    owner.execute(
        "UPDATE hub.pull_record_pull SET state = 'open', read_at = %s WHERE org_id = %s AND repo = %s",
        (ops.hub.clock(), ops.desk.org, REPO),
    )
    for round_ in range(ROUNDS):
        ops.hub.clock.advance(GRACE_S)
        named: dict[str, Any] = {"repo": REPO, "number": 1, "head_sha": _head(ROUNDS + 2 + round_)}
        body = verdict(ops, session, **named)
        waiting, ms = _timed(partial(ops.register, body))
        assert waiting.status_code == 503, waiting.text
        took.setdefault("record that waits", []).append(ms)
        ops.hub.clock.advance(review_records.WAIT.total_seconds())
        ended, ms = _timed(partial(ops.register, body))
        assert told(ended.json())[2] == {"refused": "head_not_seen"}
        took.setdefault("record after the wait", []).append(ms)
        # a finished read registered for the same pull request, whose tag the hub compares (`outside.READ`)
        shown = done(ops, session, "github.get_pull_request")
        assert involve(ops, session, shown, "read") == (200, {"replayed": False})
        read = {"operation_id": shown, "head_sha": named["head_sha"]}
        body = verdict(ops, session, **named, read=read, details=True)
        moved, ms = _timed(partial(ops.register, body))
        assert told(moved.json()) == ACCEPTED
        took.setdefault("record of a head the session read", []).append(ms)
        by_admin(ops, other, admin=False)
        refused, ms = _timed(partial(ops.register, verdict(ops, stranger, **named, run=2)))
        assert told(refused.json())[2] == {"refused": "other_task"}
        took.setdefault("record of another task", []).append(ms)
        by_admin(ops, other)
        # with a later read of the head the row keeps now, whose time it keeps (`outside.CONFIRMING`, `outside.CONFIRM`)
        ops.hub.clock.advance(1)
        again = done(ops, stranger, "github.get_pull_request")
        assert involve(ops, stranger, again, "read") == (200, {"replayed": False})
        body = verdict(ops, stranger, **named, run=2, read={**read, "operation_id": again}, details=True)
        stored, ms = _timed(partial(ops.register, body))
        assert told(stored.json()) == ACCEPTED
        took.setdefault("record of an admin's other task", []).append(ms)
        [(kept, accepted)] = owner.execute(
            "SELECT p.head_confirmed_at, o.decided_at FROM hub.pull_record_pull p, hub.operation o"
            " WHERE p.org_id = %s AND p.repo = %s AND p.number = 1 AND o.id = %s",
            (ops.desk.org, REPO, again),
        ).fetchall()
        assert kept == accepted
    _told_heads(ops, owner, session, took)


def _told_heads(ops: Ops, owner: psycopg.Connection[Any], session: str, took: dict[str, list[float]]) -> None:
    """The verdict at a head GitHub named to the hub already (`outside.TOLD_AT`, `outside.TOLD`, #5878), and the
    registration of an older push that arrives after it and leaves the head (`outside.NOTE`), `ROUNDS` times each,
    beside `PULLS` open covered pull requests of `COVERED` repositories."""
    now = ops.hub.clock()
    for statement in COVERED_SEED.split(";"):
        owner.execute(statement, {"org": ops.desk.org, "now": now, "repo": REPO, "pulls": PULLS, "covered": COVERED})
    owner.execute("ANALYZE hub.covered_repo, hub.covered_pull")
    for round_ in range(ROUNDS):
        pushed, _answer = ops.decide(session, "github.push")
        ops.hub.clock.advance(1)
        head = _head(3 * ROUNDS + 2 + round_)  # past every head of `_true_heads`, also with one round
        owner.execute(
            "UPDATE hub.covered_pull p SET head_sha = %s, updated_at = %s FROM hub.covered_repo c"
            " WHERE c.id = p.repo_id AND c.org_id = %s AND c.full_name = %s AND p.number = 1",
            (head, ops.hub.clock(), ops.desk.org, REPO),
        )
        ops.hub.clock.advance(1)
        body = verdict(ops, session, repo=REPO, number=1, head_sha=head)
        moved, ms = _timed(partial(ops.register, body))
        assert told(moved.json()) == ACCEPTED
        took.setdefault("record of a head GitHub named", []).append(ms)
        ops.finish(pushed)
        older = {"repo": REPO, "number": 1, "head_sha": _head(4 * ROUNDS + 2 + round_)}
        answer, ms = _timed(partial(involve, ops, session, pushed, "pushed", pull=older))
        assert answer == (200, {"replayed": False})
        took.setdefault("pushed before the head of the record", []).append(ms)
        kept = "SELECT head_sha FROM hub.pull_record_pull WHERE org_id = %s AND repo = %s AND number = 1"
        assert owner.execute(kept, (ops.desk.org, REPO)).fetchall() == [(head,)]


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_the_calls_outside_the_core_repositories_answer_their_own_rows_and_ask_the_core_list_for_the_name(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The findings and the device's read ask the core list only whether it lists the repository's name
    (`outside.LISTED`); the answers come from the rows of `hub.pull_record_pull` and what hangs on them."""
    # more earlier records than one page, so the page after the first one holds the rest
    for name, small in {"PULLS": 3, "BUSY": 60, "ROUNDS": 1}.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    _calls(ops, owner, migrated_db, monkeypatch)


@pytest.mark.timing
def test_every_call_outside_the_core_repositories_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _report(*_calls(ops, owner, migrated_db, monkeypatch))


def _todo_done(writer: Any, task: str, head: str) -> float:
    """The time in ms in which a person's to-do of the task (its creation is not measured) is done by the pull request
    at the round's head."""
    added = writer.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()})
    assert added.status_code == 200, added.text
    path = f"/v1/tasks/{task}/todos/{added.json()['todo']['id']}/done"
    marked, ms = _timed(partial(writer.post, path, json={"repo": REPO, "number": 1, "head_sha": head}))
    assert marked.status_code == 200, marked.text
    return ms


def _device_reads(device: Any, head: str, earlier: str, took: dict[str, list[float]]) -> None:
    """The device's review facts of the round's head with and without the number (the row and the Review 1 record of
    the round) and of the head the pull request was created at without it (no row has it any more: the comments
    decide)."""
    base = f"/v1/device/core-reviews/{REPO}"
    for case, target in (("reviews", f"{base}/{head}?number=1"), ("reviews by head", f"{base}/{head}")):
        answer, ms = _timed(partial(device.get, target))
        assert answer.status_code == 200, answer.text
        assert answer.json()["pull"] == {"number": 1, "head_sha": head}
        assert answer.json()["review1"]["counts"] is True
        took.setdefault(case, []).append(ms)
    answer, ms = _timed(partial(device.get, f"{base}/{earlier}"))
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"records": False, "reason": "not_core"}
    took.setdefault("reviews of no row", []).append(ms)


def _reads_the_rows(figures: timing.Timings) -> None:
    """The device's read outside the core list runs every statement of `agent_hub.records.outside` it names (compared
    by the hub's shape digest of each statement, `timing.shape_of`), so `_report` holds each of them to the bound."""
    digests = {kept.shape.digest for kept in figures.snapshot().statements if kept.owner == REVIEWS}
    for statement in (outside.LISTED, outside.BY_NUMBER, outside.BY_HEAD, outside.REVIEWS):
        assert timing.shape_of(statement).digest in digests, digests


def _findings(reader: Any, org: object, first: dict[str, Any]) -> float:
    """The time of the findings of the round's record (the record of its head on the first page) in ms."""
    record = first["head_records"][0]["id"]
    findings, ms = _timed(partial(reader.get, f"/v1/orgs/{org}/records/{record}/findings"))
    assert findings.status_code == 200, findings.text
    assert findings.json()["record"]["id"] == record
    return ms


def _reads_the_list(figures: timing.Timings) -> None:
    """The findings of an outside record read its row's name (`store.OUTSIDE_NAMES`) and the organization's list
    (`outside.LISTED`), not `store.COORDINATED`, compared by the hub's shape digest of each statement
    (`timing.shape_of`): both are among the statements `_report` holds to the bound, and `store.COORDINATED` is not."""
    digests = {kept.shape.digest for kept in figures.snapshot().statements if kept.owner == FINDINGS}
    assert timing.shape_of(store.OUTSIDE_NAMES).digest in digests, digests
    assert timing.shape_of(outside.LISTED).digest in digests, digests
    assert timing.shape_of(store.COORDINATED).digest not in digests, digests


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound."""
    snapshot = figures.snapshot()
    for route in ROUTES:
        statements = [kept for kept in snapshot.statements if kept.owner == route]
        hub = max((found.largest for found in snapshot.routes if f"{found.method} {found.route}" == route), default=0)
        longest = max(statements, key=lambda kept: kept.largest)
        print(
            f"{route}: slowest {hub * 1000:.1f} ms at the hub; {sum(kept.count for kept in statements)} statements,"
            f" the longest {longest.largest * 1000:.1f} ms ({longest.shape.text[:150]!r})"
        )
        assert hub * 1000 <= BOUND_MS, f"{route}: a request took {hub * 1000:.1f} ms at the hub"
        assert longest.largest * 1000 <= BOUND_MS, f"{route}: a statement over {BOUND_MS} ms: {longest}"
    for case, found in took.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} requests, slowest {max(found):.1f} ms, median {median:.1f}")
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a request took {slowest:.1f} ms ({took})"
