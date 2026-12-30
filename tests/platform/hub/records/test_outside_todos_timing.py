"""The to-dos of review records outside the core repositories answer within the maximum at a production-like volume (the
owner's rule for every Agent API endpoint, ADR-1191 section 6; #2434, switches `pull_records_all_repositories`,
`finding_classes` and `task_todos`), measured at the hub (`agent_hub.http.timing`) and from the client's call to its
answer.

Volume: the seed of `tests/platform/hub/records/test_outside_timing.py` - `PULLS` rows of `hub.pull_record_pull` of the
organization, each with `RECORDS` review records, and one open review to-do of the measured task per Review 1 record of
them (`PULLS` x `RECORDS` / 2 to-dos that name a row instead of a repository) -, and the measured pull request
`REPO#1`, created by the measured task.

Measured, `ROUNDS` times each, on a new head of the measured pull request pushed by its task (not measured), through
`POST /v1/device/operations`: a Review 1 record whose `task_todo` finding opens a to-do of the row's task (the listing
with the responsible task, `review.RESPONSIBLE_LISTED`, which finds none, then the task of the row read by keys
without a lock, `review.RESPONSIBLE_OUTSIDE`, held with the session's task, the listing of the decision,
`review_records.REPO_LISTED`, its facts and the row held after them), the same verdict of a session of another task
(`other_task`, the row's task read and held as well), a verdict of a pull request without a row (`not_core`, the task
of a row read and found none), `task.todo_list` of the measured task with to-dos outside on its first page (the names
of their rows, `store.OUTSIDE_NAMES`, one statement by primary key), `task.todo_done` of the round's to-do naming the
pull request outside at the row's head, and a Review 2 record that opens it again; and `GET /v1/tasks/{task}/todos`,
its first page (to-dos outside) and the page of the round's to-dos. Every request and every statement of those routes
must hold the bound, no percentile (ADR-1191 section 2); the test prints the figures of the hub call inventory
(docs/platform/hub-call-inventory/V33.md and P-PR2291.md, the entries of the two routes). Marked `timing`: it runs
only in a measuring run."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
from agent_hub.operations import limits, review_records
from agent_hub.records import review, store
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
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, stored_none, told, verdict
from tests.platform.hub.quiet import quiet
from tests.platform.hub.records.test_outside_timing import PULLS, RECORDS, REPO, SEED, SEEDED, TODOS

ROUNDS = 20
BOUND_MS = maximum.DEFAULT_MS
SEEDED_TODOS = (PULLS + 1) * RECORDS // 2
"""The open review to-dos of the measured task the seed writes, one per Review 1 record of a row - the measured pull
request's row among them, created before the seed - at the positions 1 to this one."""
REGISTER = "POST /v1/device/operations"
TASK_LIST = "GET /v1/tasks/{task}/todos"
ROUTES = (REGISTER, TASK_LIST)
ROUND_TODO = (
    "SELECT t.id::text FROM hub.task_todo_item t JOIN hub.pull_record r ON r.id = t.record_id"
    " WHERE t.task_id = %s AND r.head_sha = %s AND r.kind = 'review' AND r.run = 1"
)
"""The to-do the round's Review 1 record opened (not measured)."""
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
    return f"d{round_:039x}"


class Clock:
    """The time of each request of a case, in ms, by the case's name."""

    def __init__(self) -> None:
        self.ms: dict[str, list[float]] = {}

    def __call__(self, case: str, call: Callable[[], Any]) -> Any:
        start = time.perf_counter()
        found = call()
        self.ms.setdefault(case, []).append((time.perf_counter() - start) * 1000)
        return found


def _registration(ops: Ops, session: str, op_type: str, field: dict[str, Any]) -> dict[str, Any]:
    """A new registration body of `op_type` with its clear field `task_todo`."""
    body = ops.request(session, op_type)
    body["task_todo"] = field
    return body


def _answer(ops: Ops, body: dict[str, Any]) -> dict[str, Any]:
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _seed(ops: Ops, owner: psycopg.Connection[Any], task: str, session: str) -> None:
    """The measured pull request created by the measured task (not measured), then the volume (module docstring)."""
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": 1, "head_sha": _head(ROUNDS + 1)}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": ops.hub.clock(), "todos": TODOS}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "records": RECORDS, "start": 0})
    owner.execute("ANALYZE " + ", ".join(SEEDED))


def _push(ops: Ops, session: str, head: str) -> None:
    """A push of the measured task moves the row to `head` (not measured)."""
    ops.hub.clock.advance(1)
    pushed = done(ops, session, "github.push")
    pull = {"repo": REPO, "number": 1, "head_sha": head}
    assert involve(ops, session, pushed, "pushed", pull=pull) == (200, {"replayed": False})


def _records(ops: Ops, clock: Clock, sessions: tuple[str, str], head: str) -> None:
    """The three review verdicts of a round (module docstring)."""
    session, stranger = sessions
    other = stored_none("other_task")
    cases = (
        ("record opens a to-do", verdict(ops, session, repo=REPO, number=1, head_sha=head), ACCEPTED),
        ("record of another task", verdict(ops, stranger, repo=REPO, number=1, head_sha=head), other),
        ("record without a row", verdict(ops, session, repo=REPO, number=2, head_sha=head), stored_none("not_core")),
    )
    for case, body, expected in cases:
        assert told(clock(case, partial(_answer, ops, body))) == expected, case


def _todos(ops: Ops, clock: Clock, session: str, todo: str, head: str) -> None:
    """The list, the done and the reopening of the round's to-do (module docstring)."""
    listing = _registration(ops, session, "task.todo_list", {})
    listed = clock("task.todo_list", partial(_answer, ops, listing))
    assert all(item["pull"]["repo"] is not None for item in listed["todo"]["todos"]), listed  # every one names a row
    fields: dict[str, Any] = {"todo_id": todo, "repo": REPO, "number": 1, "head_sha": head}
    doing = _registration(ops, session, "task.todo_done", fields)
    marked = clock("task.todo_done outside", partial(_answer, ops, doing))
    assert marked["todo"]["todo"]["state"] == "done", marked
    reopen = [{"class": "task_todo", "reopens": todo}]
    body = verdict(ops, session, repo=REPO, number=1, head_sha=head, run=2, findings=reopen)
    assert told(clock("review 2 reopens a to-do", partial(_answer, ops, body))) == ACCEPTED


def _pages(ops: Ops, clock: Clock, task: str) -> None:
    """The first page of the task's list (to-dos outside) and the page of the rounds' to-dos."""
    reader = ops.scene.writer.browser
    path = f"/v1/tasks/{task}/todos"
    first = clock("task list", partial(reader.get, path))
    assert first.status_code == 200, first.text
    assert all(item["pull"]["repo"] is not None for item in first.json()["todos"])
    later = clock("task list after", partial(reader.get, path, params={"after": SEEDED_TODOS - 10}))
    assert later.status_code == 200, later.text
    assert later.json()["todos"][-1]["pull"]["repo"] == REPO


def _round(ops: Ops, owner: psycopg.Connection[Any], clock: Clock, seeded: tuple[str, str, str], round_: int) -> None:
    task, session, stranger = seeded
    head = _head(round_)
    _push(ops, session, head)
    _records(ops, clock, (session, stranger), head)
    row = owner.execute(ROUND_TODO, (task, head)).fetchone()
    assert row is not None
    _todos(ops, clock, session, str(row[0]), head)
    _pages(ops, clock, task)


@pytest.mark.timing
def test_every_call_of_the_todos_outside_the_core_repositories_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    _other, stranger = ops.session()
    _seed(ops, owner, task, session)
    quiet(migrated_db, *SEEDED)
    seeded = (task, session, stranger)
    _round(ops, owner, Clock(), seeded, ROUNDS + 2)  # the warm-up, not measured
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()
    for round_ in range(ROUNDS):
        _round(ops, owner, clock, seeded, round_)
    _reads_by_keys(figures)
    _report(figures, clock)


def _reads_by_keys(figures: timing.Timings) -> None:
    """The new path ran: the listings (`review.RESPONSIBLE_LISTED`, `review_records.REPO_LISTED`) and the task of the
    row (`review.RESPONSIBLE_OUTSIDE`) in the registration, and the names of the rows (`store.OUTSIDE_NAMES`) in the
    registration and in the task's list, compared by the hub's shape digest."""
    shapes = {(kept.owner, kept.shape.digest) for kept in figures.snapshot().statements}
    assert (REGISTER, timing.shape_of(review.RESPONSIBLE_LISTED).digest) in shapes
    assert (REGISTER, timing.shape_of(review_records.REPO_LISTED).digest) in shapes
    assert (REGISTER, timing.shape_of(review.RESPONSIBLE_OUTSIDE).digest) in shapes
    assert (REGISTER, timing.shape_of(store.OUTSIDE_NAMES).digest) in shapes
    assert (TASK_LIST, timing.shape_of(store.OUTSIDE_NAMES).digest) in shapes


def _report(figures: timing.Timings, clock: Clock) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound."""
    snapshot = figures.snapshot()
    for route in ROUTES:
        statements = [kept for kept in snapshot.statements if kept.owner == route]
        hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == route)
        longest = max(statements, key=lambda kept: kept.largest)
        print(
            f"{route}: slowest {hub * 1000:.1f} ms at the hub; {sum(kept.count for kept in statements)} statements,"
            f" the longest {longest.largest * 1000:.1f} ms ({longest.shape.text[:150]!r})"
        )
        assert hub * 1000 <= BOUND_MS, f"{route}: a request took {hub * 1000:.1f} ms at the hub"
        assert longest.largest * 1000 <= BOUND_MS, f"{route}: a statement over {BOUND_MS} ms: {longest}"
    for case, found in clock.ms.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} requests, slowest {max(found):.1f} ms, median {median:.1f}")
    assert snapshot.failures == 0
    slowest = max(max(found) for found in clock.ms.values())
    assert slowest <= BOUND_MS, f"a request took {slowest:.1f} ms ({clock.ms})"
