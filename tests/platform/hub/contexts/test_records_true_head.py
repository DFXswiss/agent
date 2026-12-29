"""U-HUB-records (ADR-4405): a review record at the head GitHub names, and the record of another task's pull request,
through the device API on a real PostgreSQL:

- the row of a pull request outside the core repositories lags behind GitHub: the read of the session the registration
  names moves it, and the record is stored; without one the verdict waits for the hub's own read (`503` with
  `Retry-After`), which decides it - stored at the head it named, `stale_head` otherwise;
- no read moves the row back to an older head, and a named operation that is no such read of the task moves nothing;
- a pull request of another task takes the record of a task of an admin of the organization, audited with both, and
  answers every other task `other_task` with the task it belongs to;
- a core pull request waits for the reader's queued read the same way.

Red on the old state: another head than the kept one was `stale_head` at once, and the session of another task got
`not_core`, whoever owned it."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from agent_hub import features
from agent_hub.operations import review_records
from agent_hub.pulls import handoff
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.records import awaited, outside_read
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import done
from tests.platform.hub.contexts.test_ready_outside_hub import ANSWER, Installation, Reader, by_admin, context
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REBASED, REPO, fresh_budget, noted, rows
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, refused, seed, told, verdict

__all__ = ["fresh_budget"]
ON = features.Switches("local", frozenset(features.FEATURES))
PULL: dict[str, Any] = {"repo": REPO, "number": 544, "findings": []}
AT = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
GRACE_S = 301
"""A little more than `agent_hub.records.outside.GRACE`."""


@pytest.fixture(autouse=True)
def fresh_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The verdicts and rows that wait live in the hub's memory: each test starts with none."""
    monkeypatch.setattr(awaited, "FIRST", awaited.Times())
    monkeypatch.setattr(awaited, "ROWS", awaited.Times())


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def created(ops: Ops, *, read: bool = True) -> tuple[str, str]:
    """The task and session that created `REPO#544` at `HEAD`, which the hub's first read (`read`) named as well."""
    task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert not read or reads(ops, HEAD) == 1
    return task, session


def seen(ops: Ops, session: str, head: str, op_type: str = "github.get_pull_request") -> dict[str, str]:
    """`read` of a registration: an operation of the session just now that showed `head`."""
    return {"operation_id": done(ops, session, op_type), "head_sha": head}


def waits(ops: Ops, body: dict[str, Any], seconds: int) -> None:
    """The hub answers that the runner sends the registration again, and stores nothing."""
    before = ops.desk.rows("SELECT count(*) FROM hub.operation")
    response = ops.register(body)
    assert (response.status_code, response.headers["Retry-After"]) == (503, str(seconds)), response.text
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == before
    assert ops.desk.rows("SELECT count(*) FROM hub.pull_record") == [(0,)]


def reads(ops: Ops, head: str) -> int:
    """One pass of the hub's own read, which GitHub answers with the pull request at `head`; the rows read."""
    answer = deepcopy(ANSWER)
    pull = answer["repository"]["pullRequest"]
    pull["headRefOid"] = pull["commits"]["nodes"][0]["commit"]["oid"] = head
    scope = Installation(ops.desk.org)
    return asyncio.run(outside_read.read_due(context(ops, ON), Reader(answer), scope, outside_read.Budget()))


def audited(ops: Ops) -> list[tuple[Any, ...]]:
    """The details of H3f of each decided verdict: the reason or `accepted`, the head, the task and the admin."""
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT detail->>'review_record', detail->>'review_record_head', detail->>'review_record_task',"
        " detail->>'review_record_admin' FROM hub.audit WHERE target_kind = 'operation'"
        " AND detail->>'type' = 'review.verdict' ORDER BY seq"
    )
    return found


def test_the_read_of_the_session_moves_a_lagging_row_and_the_record_is_stored(ops: Ops) -> None:
    """A push outside the platform moved the head: the session read it, so its verdict stands there."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    read = seen(ops, session, NEWER)
    body = verdict(ops, session, **PULL, head_sha=NEWER, read=read, details=True)
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert ops.desk.rows("SELECT head_sha, run FROM hub.pull_record") == [(NEWER, 1)]
    assert audited(ops) == [("accepted", None, None, None)]
    # the head the row left is stale from now on, whoever names it: the newest read of the row is newer
    old = verdict(ops, session, **PULL, head_sha=HEAD, read={**read, "head_sha": HEAD}, details=True)
    assert ops.register(old).status_code == 503


def test_no_read_moves_the_row_back_to_an_older_head(ops: Ops) -> None:
    """A read from before the push, and one within the grace after it, may both have seen the old head."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    before = seen(ops, session, HEAD)
    ops.hub.clock.advance(GRACE_S)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    waits(ops, verdict(ops, session, **PULL, head_sha=HEAD, read=before), review_records.AGAIN_S)
    ops.hub.clock.advance(60)
    soon = seen(ops, session, HEAD)
    waits(ops, verdict(ops, session, **PULL, head_sha=HEAD, read=soon), review_records.AGAIN_S)
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


def test_an_operation_that_is_no_read_of_the_task_moves_nothing(ops: Ops) -> None:
    task, session = created(ops)
    _other, stranger = ops.session()
    ops.hub.clock.advance(GRACE_S)
    wrong = (
        seen(ops, session, NEWER, "github.list_reviews"),  # no read of the pull request
        seen(ops, stranger, NEWER),  # of another task
        seen(ops, session, REBASED),  # it showed another head
    )
    for read in wrong:
        waits(ops, verdict(ops, session, **PULL, head_sha=NEWER, read=read), review_records.AGAIN_S)
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]


def test_without_a_read_of_the_session_the_hub_reads_and_the_same_verdict_is_stored(ops: Ops) -> None:
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, session, **PULL, head_sha=NEWER, details=True)
    waits(ops, body, review_records.AGAIN_S)
    assert len(awaited.ROWS.waiting()) == 1
    ops.hub.clock.advance(1)
    assert reads(ops, NEWER) == 1  # asked for, so it does not wait for the row's turn
    assert awaited.ROWS.waiting() == []
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    ops.hub.clock.advance(1)
    assert told(ops.register(body).json()) == ACCEPTED


def test_a_head_the_hubs_read_does_not_name_is_stale_and_the_answer_names_the_kept_one(ops: Ops) -> None:
    _task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, session, **PULL, head_sha=NEWER, details=True)
    waits(ops, body, review_records.AGAIN_S)
    ops.hub.clock.advance(1)
    assert reads(ops, HEAD) == 1
    answer = ops.register(body).json()
    assert told(answer) == ("rejected", "params_invalid", {"refused": "stale_head", "head_sha": HEAD}, False)
    assert told(ops.register(body).json()) == (*told(answer)[:3], True)  # a repetition names the same
    assert audited(ops) == [("stale_head", HEAD, None, None)]


@pytest.mark.parametrize("why", ["waited", "out of scope", "never read"])
def test_a_verdict_does_not_wait_for_a_read_that_does_not_come(ops: Ops, why: str) -> None:
    """After `WAIT`, for a row the installation does not reach and for one the hub never read in its time the verdict
    is refused, and an older runner, which does not name `details`, gets the reason alone."""
    _task, session = created(ops, read=why == "waited")
    if why == "out of scope":
        ops.desk.execute("UPDATE hub.pull_record_pull SET state = %s", outside_read.OUT_OF_SCOPE)
    elif why == "never read":
        ops.hub.clock.advance(outside_read.NEW_SECONDS + 1)
    body = verdict(ops, session, **PULL, head_sha=NEWER)
    ops.hub.clock.advance(1)  # the read of `created` began before the verdict first came
    if why == "waited":
        waits(ops, body, review_records.AGAIN_S)
        ops.hub.clock.advance(review_records.WAIT.total_seconds() + 1)
    assert told(ops.register(body).json()) == refused("stale_head")


def test_another_tasks_pull_request_names_its_task_to_a_member(ops: Ops) -> None:
    """Red on the old state: `not_core`, whose text says that the hub keeps no row."""
    task, _session = created(ops)
    _other, stranger = ops.session()
    body = verdict(ops, stranger, **PULL, details=True)
    answer = ops.register(body).json()
    assert told(answer) == ("accepted", None, {"refused": "other_task", "task_id": task}, False)
    assert told(ops.register(body).json()) == (*told(answer)[:3], True)
    older = verdict(ops, stranger, **PULL, run=2)
    assert told(ops.register(older).json()) == ("accepted", None, {"refused": "other_task"}, False)
    assert ops.desk.rows("SELECT count(*) FROM hub.pull_record") == [(0,)]
    assert audited(ops) == [("other_task", None, task, None)] * 2


def test_a_task_of_an_admin_records_another_tasks_pull_request(ops: Ops) -> None:
    """The record decides as one of the row's task - it counts in the row, and its to-do opens there -, names the giving
    task, and the audit names the task passed over and the admin."""
    task, _session = created(ops)
    other, stranger = ops.session()
    by_admin(ops, other)
    findings = [{"class": "merge_blocker", "harm": "data"}, {"class": "task_todo"}]
    assert told(ops.register(verdict(ops, stranger, **{**PULL, "findings": findings})).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 1, 1)]
    assert ops.desk.rows("SELECT task_id::text, session_id::text FROM hub.pull_record") == [(other, stranger)]
    assert ops.desk.rows("SELECT task_id::text FROM hub.task_todo_item") == [(task,)]
    owner = str(ops.scene.writer.id)
    assert audited(ops) == [("accepted", None, task, owner)]
    # a former admin's task is a member's again
    by_admin(ops, other, admin=False)
    assert told(ops.register(verdict(ops, stranger, **PULL, run=2)).json())[2] == {"refused": "other_task"}


def test_a_task_of_an_admin_waits_for_the_true_head_as_well(ops: Ops) -> None:
    created(ops)
    other, stranger = ops.session()
    by_admin(ops, other)
    ops.hub.clock.advance(GRACE_S)
    read = seen(ops, stranger, NEWER)
    assert told(ops.register(verdict(ops, stranger, **PULL, head_sha=NEWER, read=read)).json()) == ACCEPTED


def core(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, str, DirtyQueue]:
    """Core pull request #7 at `HEAD`, read a minute ago; its session and the reader's queue."""
    task, session = ops.session()
    repo = seed(ops, task)
    ops.desk.execute("UPDATE hub.core_pull SET read_at = %s", ops.hub.clock() - timedelta(minutes=1))
    queue = DirtyQueue()
    monkeypatch.setattr(handoff, "QUEUE", queue)
    return repo, session, queue


def test_a_core_pull_request_waits_for_the_queued_read(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, session, queue = core(ops, monkeypatch)
    body = verdict(ops, session, head_sha=NEWER, findings=[])
    waits(ops, body, review_records.CORE_AGAIN_S)
    assert queue.stats()["waiting"] == 1
    ops.hub.clock.advance(5)
    ops.desk.execute(
        "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s", NEWER, ops.hub.clock(), repo
    )
    assert told(ops.register(body).json()) == ACCEPTED


@pytest.mark.parametrize("why", ["read", "waited", "not read"])
def test_a_core_pull_request_the_read_leaves_at_its_head_is_stale(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    _repo, session, _queue = core(ops, monkeypatch)
    body = verdict(ops, session, head_sha=NEWER, findings=[], details=True)
    if why == "not read":
        ops.desk.execute(
            "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now()"
        )
    else:
        waits(ops, body, review_records.CORE_AGAIN_S)
        ops.hub.clock.advance(5 if why == "read" else review_records.CORE_WAIT.total_seconds() + 1)
    if why == "read":
        ops.desk.execute("UPDATE hub.core_pull SET read_at = %s", ops.hub.clock())
    kept = {"refused": "stale_head", "head_sha": HEAD}
    assert told(ops.register(body).json()) == ("rejected", "params_invalid", kept, False)


def test_the_waiting_times_are_bounded() -> None:
    """`awaited.Times`: at most `limit` entries, each for `KEPT_FOR`, the oldest out first."""
    times, idents = awaited.Times(limit=2), [uuid4() for _ in range(3)]
    for index, ident in enumerate(idents):
        assert times.first(ident, AT + timedelta(seconds=index)) == AT + timedelta(seconds=index)
    assert times.waiting() == idents[1:]
    assert times.first(idents[1], AT + timedelta(seconds=9)) == AT + timedelta(seconds=1)
    assert times.first(idents[0], AT + awaited.KEPT_FOR + timedelta(minutes=1)) > AT
    assert times.waiting() == [idents[0]]
    times.drop(idents[0])
    times.drop(idents[0])
    assert times.waiting() == []
