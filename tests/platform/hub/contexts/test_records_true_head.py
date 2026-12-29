"""U-HUB-records (ADR-4405): a review record at the head GitHub names, and the record of another task's pull request,
through the device API on a real PostgreSQL:

- the row of a pull request outside the core repositories lags behind GitHub: a finished read of the session's task that
  is registered for exactly this pull request moves it with the accepted verdict, by the hub's own time of the read and
  with the trust of a registered push, which the hub's next read corrects;
- a read of another pull request, an unfinished one, one of another task and a time the device names move nothing, and
  neither does a refused or repeated verdict; every moved head is audited;
- without such a read the verdict waits (`503` with `Retry-After`) for an observation the hub makes on its own schedule:
  `stale_head` when that names another head, stored at its named head otherwise, at the latest after `WAIT`;
- no verdict makes the hub read GitHub;
- a pull request of another task takes the record of a task of an admin of the organization, audited with both, and
  answers every other task `other_task` with the task it belongs to;
- a core pull request waits for the reader's next reconciliation the same way;
- a record stored for a head the hub does not keep yet decides nothing, changes no column of the pull request's row and
  makes it due for no read, and counts from the transaction of each writer that moves the kept head to it, in core and
  outside repositories; its answer says so, and the same verdict with a newer read makes it count;
- it counts there only where a verdict of that moment would be accepted: never as the review of a head without a
  changed file and never for a task the pull request left; a record that does not count holds no run;
- a start of checks stored on such a record reaches no controller before the record counts;
- neither a restart nor other verdicts move the end of a wait.

Red on the old state: another head than the kept one was `stale_head` at once, and the session of another task got
`not_core`, whoever owned it."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from agent_hub import features
from agent_hub.crypto.encoding import format_time
from agent_hub.operations import review_records
from agent_hub.prflow import start
from agent_hub.pulls import handoff
from agent_hub.pulls import store as pull_store
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.records import awaited, outside, outside_read
from tests.platform.hub.cistart.support import ask, device_end, device_open
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import OTHER, TAG, done, involve
from tests.platform.hub.contexts.test_ready_outside_hub import ANSWER, Installation, Reader, by_admin, context
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, fresh_budget, noted, rows
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import (
    ACCEPTED,
    REVIEW_COLUMNS,
    pull_counts,
    read_pull,
    record_reviews,
    refused,
    seed,
    told,
    verdict,
)
from tests.platform.hub.operations.test_review_records import REPO as CORE

__all__ = ["fresh_budget"]
ON = features.Switches("local", frozenset(features.FEATURES))
PULL: dict[str, Any] = {"repo": REPO, "number": 544, "findings": []}
GRACE_S = 301
"""A little more than `agent_hub.records.outside.GRACE`."""
READ = "github.get_pull_request"


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def created(ops: Ops, *, read: bool = True) -> tuple[str, str]:
    """The task and session that created `REPO#544` at `HEAD`, which the hub's first read (`read`) named as well."""
    task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert not read or reads(ops, HEAD) == 1
    return task, session


def seen(ops: Ops, session: str, head: str, *, tag: str = TAG) -> dict[str, str]:
    """`read` of a registration: a read of the session just now, registered and finished through the device API with its
    involvement in the pull request of `tag`, that showed `head` as the device says."""
    operation = done(ops, session, READ)
    assert involve(ops, session, operation, "read", tag=tag) == (200, {"replayed": False})
    return {"operation_id": operation, "head_sha": head}


def waits(ops: Ops, body: dict[str, Any], seconds: int = review_records.AGAIN_S) -> None:
    """The hub answers that the runner sends the registration again, and stores nothing."""
    before = ops.desk.rows("SELECT count(*) FROM hub.operation")
    response = ops.register(body)
    assert (response.status_code, response.headers["Retry-After"]) == (503, str(seconds)), response.text
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == before
    assert ops.desk.rows("SELECT count(*) FROM hub.pull_record") == [(0,)]


def reads(ops: Ops, head: str, *, changed: int | None = None, state: str | None = None) -> int:
    """One pass of the hub's own read, which GitHub answers with the pull request at `head`; the rows read."""
    answer = deepcopy(ANSWER)
    pull = answer["repository"]["pullRequest"]
    pull["headRefOid"] = pull["commits"]["nodes"][0]["commit"]["oid"] = head
    if changed is not None:
        pull["changedFiles"] = changed
    if state is not None:
        pull["state"] = state
    scope = Installation(ops.desk.org)
    return asyncio.run(outside_read.read_due(context(ops, ON), Reader(answer), scope, outside_read.Budget()))


def due(ops: Ops) -> None:
    """The row's turn in the reader's schedule comes, as it does without any request."""
    ops.hub.clock.advance(outside_read.QUIET_SECONDS + 1)


def audited(ops: Ops) -> list[tuple[Any, ...]]:
    """The details of H3f of each decided verdict: the reason or `accepted`, the head, the task and the admin."""
    return _details(ops, "review_record", "review_record_head", "review_record_task", "review_record_admin")


def heads(ops: Ops) -> list[tuple[Any, ...]]:
    """The head each decided verdict moved the row from, and the one the hub kept beside the record's."""
    return _details(ops, "review_record_moved", "review_record_unseen")


def _details(ops: Ops, *names: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT detail FROM hub.audit WHERE target_kind = 'operation' AND detail->>'type' = 'review.verdict'"
        " ORDER BY seq"
    )
    return [tuple(row[0].get(name) for name in names) for row in found]


def test_the_read_of_the_session_moves_a_lagging_row_and_the_record_is_stored(ops: Ops) -> None:
    """A push outside the platform moved the head: the session read it, so its verdict stands there; the audit names
    the head the row left."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    read = seen(ops, session, NEWER)
    body = verdict(ops, session, **PULL, head_sha=NEWER, read=read, details=True)
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert ops.desk.rows("SELECT head_sha, run FROM hub.pull_record") == [(NEWER, 1)]
    assert (audited(ops), heads(ops)) == ([("accepted", None, None, None)], [(HEAD, None)])
    # the read is no newer than itself: the same one never moves the row back
    old = verdict(ops, session, **PULL, head_sha=HEAD, read={**read, "head_sha": HEAD}, details=True)
    # at the head the hub's newest read named: the record is stored and counts for nothing, as the answer says
    uncounted_at = {"accepted": True, "counts": False, "head_sha": NEWER}
    assert told(ops.register(old).json()) == ("accepted", None, uncounted_at, False)
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert heads(ops)[-1] == (None, NEWER)


def test_the_head_of_a_sessions_read_is_the_devices_word_until_the_hub_reads(ops: Ops) -> None:
    """The hub cannot know what GitHub answered the session, so a misreported head has the trust of a registered push:
    it never counts as the hub's own observation, and the hub's next read puts the row right."""
    task, session = created(ops)
    [(own,)] = ops.desk.rows("SELECT head_read_at FROM hub.pull_record_pull")
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
    assert told(ops.register(body).json()) == ACCEPTED
    assert ops.desk.rows("SELECT head_read_at FROM hub.pull_record_pull") == [(own,)]
    ops.hub.clock.advance(1)
    due(ops)
    assert reads(ops, HEAD) == 1
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]


@pytest.mark.parametrize(
    "wrong", ["another pull request", "unfinished", "no involvement", "another task", "another head"]
)
def test_only_a_finished_read_of_exactly_this_pull_request_by_the_task_moves_the_row(ops: Ops, wrong: str) -> None:
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    if wrong == "another pull request":
        read = seen(ops, session, NEWER, tag=OTHER)
    elif wrong == "unfinished":
        read = {"operation_id": ops.decide(session, READ)[0], "head_sha": NEWER}
    elif wrong == "no involvement":
        read = {"operation_id": done(ops, session, READ), "head_sha": NEWER}
    elif wrong == "another task":
        read = seen(ops, ops.session()[1], NEWER)
    else:
        read = seen(ops, session, "7" * 40)
    waits(ops, verdict(ops, session, **PULL, head_sha=NEWER, read=read))
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]


def test_the_time_of_a_read_is_the_hubs_and_not_the_devices(ops: Ops) -> None:
    """A read within the grace after a push may have seen the old head. A device whose clock is 100 seconds ahead names
    a time after the grace for it; the hub counts when it decided the read itself."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    ops.hub.clock.advance(GRACE_S - 60)
    ahead = format_time(ops.hub.clock() + timedelta(seconds=100))
    asked = ops.request(session, READ) | {"requested_at": ahead}
    assert ops.register(asked).json() == {"state": "accepted"}
    operation = str(asked["operation_id"])
    ops.finish(operation)
    assert involve(ops, session, operation, "read") == (200, {"replayed": False})
    read = {"operation_id": operation, "head_sha": HEAD}
    ops.register(verdict(ops, session, **PULL, head_sha=HEAD, read=read))
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


def test_no_read_moves_the_row_back_to_an_older_head(ops: Ops) -> None:
    """A read from before the push, and one within the grace after it, may both have seen the old head. The verdict of
    the old head is stored there and counts nothing for the new one."""
    task, session = created(ops, read=False)
    ops.hub.clock.advance(GRACE_S)
    before = seen(ops, session, HEAD)
    ops.hub.clock.advance(GRACE_S)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    ops.hub.clock.advance(60)
    soon = seen(ops, session, HEAD)
    findings = [{"class": "merge_blocker", "harm": "data"}]
    for run, read in ((1, before), (2, soon)):
        asked = {**PULL, "findings": findings, "run": run}
        assert told(ops.register(verdict(ops, session, **asked, head_sha=HEAD, read=read)).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert heads(ops) == [(None, NEWER)] * 2


def test_a_refused_or_repeated_verdict_moves_no_head(ops: Ops) -> None:
    """The head moves in the transaction of an accepted verdict alone. A verdict refused for its own facts, one the
    dedupe slot holds and the repetition of an accepted one leave the row where it is."""
    task, session = created(ops)
    first = verdict(ops, session, dedupe="one", **PULL)
    assert told(ops.register(first).json()) == ACCEPTED
    ops.hub.clock.advance(GRACE_S)
    read = seen(ops, session, NEWER)
    wrong = {**PULL, "findings": [{"class": "merge_blocker"}]}
    assert told(ops.register(verdict(ops, session, **wrong, head_sha=NEWER, read=read)).json()) == refused(
        "harm_missing"
    )
    twice = verdict(ops, session, dedupe="one", **PULL, head_sha=NEWER, read=read)
    assert ops.register(twice).json()["state"] == "duplicate"
    assert told(ops.register(first).json()) == (*ACCEPTED[:3], True)
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    assert [found for found in heads(ops) if found != (None, None)] == []


def test_a_verdict_makes_nobody_read_and_the_hubs_scheduled_read_decides_it(ops: Ops) -> None:
    """KONZEPT E-93: the row is not read before its turn; the read of its turn names the head."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    due(ops)
    body = verdict(ops, session, **PULL, head_sha=NEWER, details=True)
    waits(ops, body)
    ops.hub.clock.advance(1)
    assert reads(ops, NEWER) == 1
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    waited = ops.desk.rows("SELECT read_due_at FROM hub.pull_record_pull")
    assert told(ops.register(body).json()) == ACCEPTED
    assert heads(ops) == [(None, None)]
    other = verdict(ops, session, **{**PULL, "run": 2}, head_sha="7" * 40)
    ops.hub.clock.advance(1)
    waits_again = ops.register(other)
    assert waits_again.status_code == 503
    assert ops.desk.rows("SELECT read_due_at FROM hub.pull_record_pull") == waited
    assert reads(ops, "7" * 40) == 0


def test_a_head_the_hubs_later_read_does_not_name_is_stale_and_the_answer_names_the_kept_one(ops: Ops) -> None:
    _task, session = created(ops)
    due(ops)
    body = verdict(ops, session, **PULL, head_sha=NEWER, details=True)
    waits(ops, body)
    ops.hub.clock.advance(1)
    assert reads(ops, HEAD) == 1
    answer = ops.register(body).json()
    assert told(answer) == ("rejected", "params_invalid", {"refused": "stale_head", "head_sha": HEAD}, False)
    assert told(ops.register(body).json()) == (*told(answer)[:3], True)  # a repetition names the same
    assert audited(ops) == [("stale_head", HEAD, None, None)]


@pytest.mark.parametrize("why", ["waited", "out of scope", "never read"])
def test_a_verdict_does_not_wait_for_a_read_that_does_not_come(ops: Ops, why: str) -> None:
    """After `WAIT` (three minutes), and at once for a row the installation does not reach or the hub never read in its
    time, the record is stored at the head it names; the audit names the head the hub keeps, whose counts stay."""
    task, session = created(ops, read=why == "waited")
    if why == "out of scope":
        ops.desk.execute("UPDATE hub.pull_record_pull SET state = %s", outside_read.OUT_OF_SCOPE)
    elif why == "never read":
        ops.hub.clock.advance(outside_read.NEW_SECONDS + 1)
    findings = [{"class": "merge_blocker", "harm": "data"}]
    body = verdict(ops, session, **{**PULL, "findings": findings}, head_sha=NEWER)
    ops.hub.clock.advance(1)  # the read of `created` began before the verdict first came
    if why == "waited":
        waits(ops, body)
        ops.hub.clock.advance(review_records.WAIT.total_seconds() - 1)
        waits(ops, body)
        ops.hub.clock.advance(1)  # the wait ends at exactly `WAIT`
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    assert ops.desk.rows("SELECT head_sha, blockers FROM hub.pull_record") == [(NEWER, 1)]
    assert heads(ops) == [(None, HEAD)]


def test_the_wait_is_three_minutes() -> None:
    """The bound ADR-4405 states: the runner sends a registration again for ten minutes."""
    assert review_records.WAIT.total_seconds() == 180
    assert review_records.AGAIN_S == 15


def test_a_clean_record_the_hub_had_not_seen_starts_the_light_checks_once_it_keeps_the_head(ops: Ops) -> None:
    """The record is stored before the hub knows its head; the scheduled read that names it moves the row, counts the
    record and asks for the light checks, once."""
    task, session = created(ops)
    body = verdict(ops, session, **PULL, head_sha=NEWER)
    ops.hub.clock.advance(GRACE_S)
    waits(ops, body)
    ops.hub.clock.advance(review_records.WAIT.total_seconds() + 1)
    assert told(ops.register(body).json()) == ACCEPTED
    marked = "SELECT head_sha, light_head FROM hub.pull_record_pull"
    assert ops.desk.rows(marked) == [(HEAD, None)]
    due(ops)
    assert reads(ops, NEWER) == 1
    assert ops.desk.rows(marked) == [(NEWER, NEWER)]
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    first = ops.desk.rows("SELECT light_at FROM hub.pull_record_pull")
    due(ops)
    assert reads(ops, NEWER) == 1
    assert ops.desk.rows("SELECT light_at FROM hub.pull_record_pull") == first


def test_a_head_without_a_change_is_refused_also_before_the_row_keeps_it(ops: Ops) -> None:
    """The hub's newest read names the head a session pushed elsewhere, unchanged against its base, but lies within the
    grace after a registered push and moves nothing: the session's own later read would move the row there."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    assert noted(ops, session, "github.push", "pushed", head=HEAD) == (200, {"replayed": False})
    ops.hub.clock.advance(61)
    assert reads(ops, NEWER, changed=0) == 1
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
    assert told(ops.register(body).json()) == refused("no_change_yet")
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]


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
    """Core pull request #7 at `HEAD`, reconciled a minute ago; its session and the reader's queue."""
    task, session = ops.session()
    repo = seed(ops, task)
    ops.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", ops.hub.clock() - timedelta(minutes=1))
    queue = DirtyQueue()
    monkeypatch.setattr(handoff, "QUEUE", queue)
    return repo, session, queue


def test_a_core_pull_request_waits_for_the_next_reconciliation_and_queues_no_read(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, session, queue = core(ops, monkeypatch)
    body = verdict(ops, session, head_sha=NEWER, findings=[])
    waits(ops, body)
    assert queue.stats()["waiting"] == 0
    ops.hub.clock.advance(5)
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", NEWER, repo)
    assert told(ops.register(body).json()) == ACCEPTED
    assert heads(ops) == [(None, None)]


@pytest.mark.parametrize("why", ["reconciled", "waited"])
def test_a_core_pull_request_is_stale_only_after_a_later_reconciliation(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    _repo, session, _queue = core(ops, monkeypatch)
    body = verdict(ops, session, head_sha=NEWER, findings=[], details=True)
    waits(ops, body)
    ops.hub.clock.advance(5 if why == "reconciled" else review_records.WAIT.total_seconds())
    if why == "reconciled":
        ops.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", ops.hub.clock())
        kept = {"refused": "stale_head", "head_sha": HEAD}
        assert told(ops.register(body).json()) == ("rejected", "params_invalid", kept, False)
        return
    stored = {"accepted": True, "counts": False, "head_sha": HEAD}
    assert told(ops.register(body).json()) == ("accepted", None, stored, False)
    assert heads(ops) == [(None, HEAD)]


@pytest.mark.parametrize("what", ["restart", "pressure"])
def test_neither_a_restart_nor_other_verdicts_move_the_end_of_a_wait(ops: Ops, what: str) -> None:
    """Red on the old state: the time a verdict first came lived in the memory of the hub, which a restart lost and the
    thousand and first waiting verdict pushed out; the verdict then waited its three minutes anew."""
    _task, session = created(ops)
    ops.hub.clock.advance(1)
    body = verdict(ops, session, **PULL, head_sha=NEWER)
    waits(ops, body)
    if what == "restart":
        importlib.reload(awaited)
    elif hasattr(awaited, "FIRST"):  # the old state: as many other verdicts as it kept
        for _ in range(vars(awaited)["KEPT_MAX"]):
            awaited.FIRST.first(uuid4(), ops.hub.clock())
    else:
        ops.desk.execute(
            "INSERT INTO hub.pull_record_wait SELECT gen_random_uuid(), %s, %s FROM generate_series(1, 1500)",
            ops.desk.org,
            ops.hub.clock(),
        )
    ops.hub.clock.advance(review_records.WAIT.total_seconds() - 1)
    waits(ops, body)
    ops.hub.clock.advance(1)
    assert told(ops.register(body).json()) == ACCEPTED


def unseen_core(ops: Ops, monkeypatch: pytest.MonkeyPatch, **change: Any) -> tuple[Any, str, DirtyQueue]:
    """`core` with a review record of #7 at `NEWER` that was accepted after the whole wait, and nothing queued."""
    monkeypatch.setattr(pull_store, "review2_model", lambda repo, base: None)
    repo, session, queue = core(ops, monkeypatch)
    body = verdict(ops, session, head_sha=NEWER, **change)
    waits(ops, body)
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    assert told(ops.register(body).json()) == ACCEPTED
    return repo, session, queue


BLOCKER = {"class": "merge_blocker", "harm": "data"}


def counting(ops: Ops) -> tuple[Any, ...]:
    """What the hub counts of the review records of #7: the merge blockers at its head, the review columns, the review
    rows and, of `REVIEW_COLUMNS`, whether each run stands on the head."""
    on_head = ops.desk.rows("SELECT review1_on_head, review2_on_head FROM hub.core_pull")[0]
    return pull_counts(ops)[2], ops.desk.rows(REVIEW_COLUMNS)[0], record_reviews(ops), tuple(map(bool, on_head))


def test_a_core_record_the_wait_ended_for_decides_nothing_and_queues_no_read(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-93 also after the timeout. Red on the old state: the record went through `store.decide_review`, which
    wrote a review row and put the pull request into the reader's queue."""
    _repo, session, queue = unseen_core(ops, monkeypatch, findings=[BLOCKER, {"class": "task_todo"}])
    assert queue.stats() == {"waiting": 0, "reading": 0, "dropped": 0}
    assert counting(ops) == (0, (0, None, None, 0, None, None), [], (False, False))
    # of the first record of a run at a head it stays the one, also while it counts for nothing
    second = verdict(ops, session, head_sha=NEWER, findings=[])
    ops.register(second)
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    assert told(ops.register(second).json()) == refused("review_recorded")
    assert queue.stats()["waiting"] == 0


def by_reader(ops: Ops, repo: Any, head: str) -> None:
    ops.hub.clock.advance(1)
    read_pull(ops, repo, records_decide=True, head=head)


def by_delivery(ops: Ops, repo: Any, head: str) -> None:
    """A webhook delivery of #7 at `head`, handed to the hub without a call to GitHub."""
    ops.hub.clock.advance(1)
    now = datetime.now(UTC) + timedelta(days=3650)  # GitHub's time, newer than the one `seed` wrote
    fields = {
        "title": "Invented change",
        "author": "dev-one",
        "draft": True,
        "labels": [],
        "state": "open",
        "base": "develop",
        "head": "feature",
        "head_sha": head,
        "created_at": now,
        "updated_at": now,
        "merged_by": None,
        "merged_at": None,
        "closed_at": None,
    }
    with ops.hub.pool.connection() as connection, connection.transaction():
        (listed,) = [found for found in handoff.listed_repos(connection, CORE) if found.id == repo]
        assert handoff.write_pull(connection, listed, 7, fields=fields, seq=1, now=ops.hub.clock())


@pytest.mark.parametrize("move", [by_reader, by_delivery])
def test_a_core_record_counts_from_the_transaction_that_moves_the_head_to_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, move: Callable[[Ops, Any, str], None]
) -> None:
    """The writer of the kept head makes the record count with it - its blocker, its review row and the review columns -
    and asks for no read; the finding keeps the to-do it opened."""
    repo, _session, queue = unseen_core(ops, monkeypatch, findings=[BLOCKER, {"class": "task_todo"}])
    assert ops.desk.rows("SELECT todos_left FROM hub.core_pull") == [(0,)]
    move(ops, repo, "7" * 40)  # another head than the record's: still nothing
    assert counting(ops)[0] == 0
    assert counting(ops)[2] == []
    if move is by_delivery:
        ops.desk.execute("UPDATE hub.core_pull SET updated_at = now()")
    move(ops, repo, NEWER)
    assert counting(ops) == (
        1,
        (1, "defects", NEWER, 0, None, None),
        [(1, NEWER, "defects", 1, None, None)],
        (True, False),
    )
    assert queue.stats()["waiting"] == 0
    given = ops.desk.rows("SELECT run, session_id, task_id, passes, models FROM hub.pull_record")
    assert len(given) == 2
    assert given[0] == given[1]
    # what follows from a review in time follows from the moment it began to count
    [(counts,), (first,)] = ops.desk.rows("SELECT at FROM hub.pull_record ORDER BY kind")
    assert first < counts
    assert counts == ops.hub.clock()
    assert ops.desk.rows("SELECT at FROM hub.core_review") == [(counts,)]
    found = ops.desk.rows("SELECT position, class, harm, todo_id FROM hub.pull_finding ORDER BY position, record_id")
    assert found[0] == found[1]
    assert found[2] == found[3]
    assert ops.desk.rows("SELECT todos_left FROM hub.core_pull") == [(1,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.task_todo_item") == [(1,)]
    # a second move to the head writes nothing again
    if move is by_delivery:
        ops.desk.execute("UPDATE hub.core_pull SET updated_at = now()")
    move(ops, repo, "7" * 40)
    if move is by_delivery:
        ops.desk.execute("UPDATE hub.core_pull SET updated_at = now()")
    move(ops, repo, NEWER)
    assert ops.desk.rows("SELECT count(*) FROM hub.pull_record") == [(2,)]


def outside_reviews(ops: Ops) -> tuple[Any, ...]:
    """What every reader of the review records of `REPO#544` finds: its kept blockers, those Ready and the merge read
    and the review records the device reads, at the kept head."""
    with ops.hub.pool.connection() as connection:
        row = connection.execute(
            f"SELECT p.open_blockers, {outside.BLOCKERS_1}, {outside.BLOCKERS_2}, p.id, p.head_sha"
            " FROM hub.pull_record_pull p"
        ).fetchone()
        assert row is not None
        found = connection.execute(outside.REVIEWS, (row[3], row[4])).fetchall()
    return row[0], row[1], row[2], [(run, blockers) for run, blockers, _models, _at in found]


NOTHING: tuple[Any, ...] = (0, None, None, [])


@pytest.mark.parametrize("by", ["push", "read of the hub", "read of a session"])
def test_an_outside_record_counts_from_the_statement_that_moves_the_head_to_it(ops: Ops, by: str) -> None:
    """Each of the three writers of the row's head makes the record count with it. Red on the old state: the stored row
    was an ordinary review record, told apart from a counting one by its audit row alone."""
    _task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, session, **{**PULL, "findings": [BLOCKER]}, head_sha=NEWER)
    waits(ops, body)
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    assert told(ops.register(body).json()) == ACCEPTED
    assert outside_reviews(ops) == NOTHING
    assert ops.desk.rows("SELECT count(*) FROM hub.pull_record WHERE kind IN ('review', 'carried_review')") == [(0,)]
    if by == "push":
        assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    elif by == "read of the hub":
        due(ops)
        assert reads(ops, NEWER) == 1
    else:
        ops.hub.clock.advance(1)
        clean = {**PULL, "run": 2}
        moved = verdict(ops, session, **clean, head_sha=NEWER, read=seen(ops, session, NEWER))
        assert told(ops.register(moved).json()) == ACCEPTED
        assert outside_reviews(ops) == (1, 1, 0, [(1, 1), (2, 0)])
        return
    assert outside_reviews(ops) == (1, 1, None, [(1, 1)])


def uncounted(ops: Ops, session: str, **change: Any) -> dict[str, Any]:
    """A clean Review 1 of `NEWER`, given with a read two minutes after a push: stored, and it counts for nothing."""
    ops.hub.clock.advance(GRACE_S)
    assert noted(ops, session, "github.push", "pushed", head=HEAD) == (200, {"replayed": False})
    ops.hub.clock.advance(120)
    asked = {**PULL, "head_sha": NEWER, "details": True, **change}
    body = verdict(ops, session, dedupe="same", **asked, read=seen(ops, session, NEWER))
    stored = {"accepted": True, "counts": False, "head_sha": HEAD}
    assert told(ops.register(body).json()) == ("accepted", None, stored, False)
    assert told(ops.register(body).json()) == ("accepted", None, stored, True)  # a repetition answers the same
    assert outside_reviews(ops) == NOTHING
    return asked


def test_a_repeated_verdict_with_a_newer_read_makes_the_stored_record_count(ops: Ops) -> None:
    """Red on the old state: the repetition was `duplicate` or `review_recorded` and moved nothing, so in a repository
    the hub cannot read the record counted for nothing for good."""
    task, session = created(ops)
    asked = uncounted(ops, session)
    ops.hub.clock.advance(GRACE_S)
    # another result does not replace the stored one, and moves nothing
    other = {**asked, "findings": [BLOCKER]}
    differs = verdict(ops, session, **other, read=seen(ops, session, NEWER))
    assert told(ops.register(differs).json()) == refused("review_recorded")
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    again = verdict(ops, session, dedupe="same", **asked, read=seen(ops, session, NEWER))
    assert told(ops.register(again).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert outside_reviews(ops) == (0, 0, None, [(1, 0)])
    [(first,)] = ops.desk.rows("SELECT id::text FROM hub.pull_record WHERE kind <> 'review'")
    assert _details(ops, "review_record", "review_record_moved", "review_record_confirmed")[-1] == (
        "accepted",
        HEAD,
        first,
    )
    # it counts as one given at the kept head: the light checks of the head are asked for
    assert ops.desk.rows("SELECT light_head FROM hub.pull_record_pull") == [(NEWER,)]
    assert told(ops.register(verdict(ops, session, **asked)).json()) == refused("review_recorded")


@pytest.mark.parametrize("why", ["another workgroup", "another key", "older than the tag"])
def test_an_admins_read_counts_where_the_hub_cannot_compare_the_tags(ops: Ops, why: str) -> None:
    """The tag of a pull request is made with the key of a workgroup in one epoch, so a read of an administrator's task
    in another workgroup never carries that of the row's registration. Red on the old state: it moved nothing."""
    task, _session = created(ops)
    if why == "older than the tag":
        ops.desk.execute("UPDATE hub.pull_record_pull SET noted_by = NULL")
    else:
        changed = "wg_id = gen_random_uuid()" if why == "another workgroup" else "epoch = epoch + 1"
        ops.desk.execute(
            f"UPDATE hub.pr_involvement SET {changed}, tag = %s WHERE id = (SELECT noted_by FROM hub.pull_record_pull)",
            OTHER,
        )
    other, stranger = ops.session()
    by_admin(ops, other)
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, stranger, **PULL, head_sha=NEWER, read=seen(ops, stranger, NEWER), details=True)
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert outside_reviews(ops) == (0, 0, None, [(1, 0)])


def unseen_outside(ops: Ops, **change: Any) -> tuple[str, str]:
    """A review record of `REPO#544` at `NEWER` that was accepted after the whole wait, while the row keeps `HEAD`; the
    task and its session."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, session, **{**PULL, **change}, head_sha=NEWER)
    waits(ops, body)
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    assert told(ops.register(body).json()) == ACCEPTED
    return task, session


def kinds(ops: Ops) -> list[str]:
    return [row[0] for row in ops.desk.rows("SELECT kind FROM hub.pull_record ORDER BY at, id")]


def test_an_unseen_record_outside_leaves_the_row_and_its_turn_as_they_are(ops: Ops) -> None:
    """KONZEPT E-93, asked of the statement that chooses the rows the hub reads (`outside_read.DUE`). Red on the old
    state: the counts of the record moved `updated_at`, which made the row due."""
    _task, session = created(ops)
    body = verdict(ops, session, **{**PULL, "findings": [BLOCKER, {"class": "task_todo"}]}, head_sha=NEWER)
    ops.hub.clock.advance(1)
    waits(ops, body)
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    now = ops.hub.clock()
    # the hub read the row a moment ago, and its next turn is half an hour away
    ops.desk.execute("UPDATE hub.pull_record_pull SET read_at = %s, read_due_at = %s", now, now + timedelta(minutes=30))
    kept = ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p")
    ops.hub.clock.advance(1)
    assert told(ops.register(body).json()) == ACCEPTED
    assert ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p") == kept
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert reads(ops, NEWER) == 0
    # its turn comes: the record counts with its to-do
    due(ops)
    assert reads(ops, NEWER) == 1
    assert rows(ops)[0][2:3] + rows(ops)[0][4:] == (NEWER, 1, 1)


def test_an_unseen_core_record_leaves_the_row_as_it_is(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """`changed_at` of a core pull request chooses what the hub builds and reads next, so nothing moves it."""
    _repo, session, queue = core(ops, monkeypatch)
    body = verdict(ops, session, head_sha=NEWER, findings=[BLOCKER, {"class": "task_todo"}])
    waits(ops, body)
    kept = ops.desk.rows("SELECT p::text FROM hub.core_pull p")
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    assert told(ops.register(body).json()) == ACCEPTED
    assert ops.desk.rows("SELECT p::text FROM hub.core_pull p") == kept
    assert queue.stats()["waiting"] == 0


def test_a_review_of_a_head_without_a_change_never_counts_outside(ops: Ops) -> None:
    """The read that moves the row finds that the head changes no file: a verdict of that moment is refused, so the
    record does not count either, and asks for no light checks. Red on the old state: it decided."""
    _task, session = unseen_outside(ops)
    due(ops)
    assert reads(ops, NEWER, changed=0) == 1
    assert rows(ops)[0][2] == NEWER
    assert told(ops.register(verdict(ops, session, **PULL, head_sha=NEWER)).json()) == refused("no_change_yet")
    assert (outside_reviews(ops), kinds(ops)) == (NOTHING, ["unseen_review"])
    assert ops.desk.rows("SELECT light_head FROM hub.pull_record_pull") == [(None,)]
    # its base moved on, so the head changes a file now: the review of nothing still counts for nothing, and holds no run
    due(ops)
    assert reads(ops, NEWER) == 1
    assert (outside_reviews(ops), kinds(ops)) == (NOTHING, ["unseen_review"])
    assert told(ops.register(verdict(ops, session, **PULL, head_sha=NEWER)).json()) == ACCEPTED
    assert outside_reviews(ops) == (0, 0, None, [(1, 0)])


def test_a_review_of_a_core_head_without_a_change_never_counts(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, session, queue = unseen_core(ops, monkeypatch, findings=[])
    ops.hub.clock.advance(1)
    read_pull(ops, repo, records_decide=True, head=NEWER, changed=0)
    clean: dict[str, Any] = {"head_sha": NEWER, "findings": []}
    assert told(ops.register(verdict(ops, session, **clean)).json()) == refused("no_change_yet")
    assert counting(ops) == (0, (0, None, None, 0, None, None), [], (False, False))
    ops.hub.clock.advance(1)
    read_pull(ops, repo, records_decide=True, head=NEWER, changed=1)
    assert (counting(ops)[2], kinds(ops), queue.stats()["waiting"]) == ([], ["unseen_review"], 0)
    assert told(ops.register(verdict(ops, session, **clean)).json()) == ACCEPTED
    assert counting(ops)[2] == [(1, NEWER, "no_defect", 0, None, None)]


def test_a_record_of_a_task_the_pull_request_left_counts_nothing_and_holds_no_run(ops: Ops) -> None:
    """The push that brings the head comes from another task, to which the pull request belongs from then on: a verdict
    of the first task would be `other_task`."""
    unseen_outside(ops)
    _other, pusher = ops.session()
    assert noted(ops, pusher, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    assert (outside_reviews(ops), kinds(ops)) == (NOTHING, ["unseen_review"])
    assert told(ops.register(verdict(ops, pusher, **PULL, head_sha=NEWER)).json()) == ACCEPTED
    assert outside_reviews(ops) == (0, 0, None, [(1, 0)])


def test_a_start_is_owed_from_the_time_of_the_confirmation(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """`agent_hub.prflow.start.overdue` counts its two minutes from the Review 1 record. Red on the old state: from the
    time it was given, so the head was overdue at the moment the record began to count."""
    repo, _session, _queue = unseen_core(ops, monkeypatch, findings=[])
    ops.hub.clock.advance(start.START_SECONDS)
    by_reader(ops, repo, NEWER)
    with ops.hub.pool.connection() as connection:
        found = connection.execute(start._STARTED, ("0", repo, 7, NEWER)).fetchone()
    assert found is not None
    assert found[0] == ops.hub.clock()


@pytest.mark.parametrize("changed", [None, 0], ids=["a change", "no change"])
def test_a_start_on_an_unseen_record_waits_until_the_record_counts(
    checkpoints: Checkpoints, ops: Ops, changed: int | None
) -> None:
    """The start of a member is stored on the clean Review 1 the hub cannot count yet, and is released with it alone:
    the hub keeping the head is not enough."""
    unseen_outside(ops)
    status, made = ask(checkpoints, ops.scene.writer, 544, repo=REPO, head_sha=NEWER, checks=["ci"])
    assert (status, made["awaits_head"]) == (200, True), made
    assert device_open(checkpoints)[1]["outside"] == []
    due(ops)
    assert reads(ops, NEWER, changed=changed) == 1
    found = [item["id"] for item in device_open(checkpoints)[1]["outside"]]
    assert found == ([made["id"]] if changed is None else [])
    assert device_end(checkpoints, made["id"], "taken")[0] == (200 if changed is None else 409)


def test_a_core_start_on_an_unseen_record_waits_until_the_record_counts(
    checkpoints: Checkpoints, ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _session, _queue = unseen_core(ops, monkeypatch, findings=[])
    status, made = ask(checkpoints, ops.scene.writer, 7, repo=CORE, head_sha=NEWER, checks=["e2e"])
    assert (status, made["awaits_head"]) == (200, True), made
    assert device_open(checkpoints)[1]["starts"] == []
    by_reader(ops, repo, NEWER)
    assert [item["id"] for item in device_open(checkpoints)[1]["starts"]] == [made["id"]]
