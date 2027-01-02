"""U-HUB-records (ADR-4405): a review record at the head GitHub names, and the record of another task's pull request,
through the device API on a real PostgreSQL:

- the row of a pull request outside the core repositories lags behind GitHub: a finished read of the session's task that
  is registered for exactly this pull request moves it with the accepted verdict, by the hub's own time of the read and
  with the trust of a registered push, which the hub's next read corrects;
- a read of another pull request, an unfinished one, one of another task and a time the device names move nothing, and
  neither does a refused or repeated verdict; every moved head is audited;
- without such a read the verdict waits (`503` with `Retry-After`) for an observation the hub makes on its own schedule:
  `stale_head` when that names another head, `head_not_seen` after `WAIT` and at once where nobody can name the head;
  both name the kept head, store nothing and hold no dedupe slot, so the same verdict given again is decided anew;
- no verdict makes the hub read GitHub, asked of the statements that choose what it reads: neither the wait, nor its
  refusal, nor a head the session's read moved, whose earlier reviews are compared only after the hub's own read or a
  registration names it, also one that arrives late;
- a pull request of another task takes the record of a task of an admin of the organization, audited with both, and
  answers every other task `other_task` with the task it belongs to;
- a core pull request waits for the reader's next reconciliation the same way;
- neither a restart nor other verdicts move the end of a wait;
- a read that named the head the row keeps already is kept with its accepted verdict, so no older read - of another
  task, another session or the hub - moves the row back, and it makes nothing due;
- a read of the hub that showed a head stands against every older read as well, also one the previous hub code wrote,
  before the migration or in a rollback, and one a failed read followed; a read without a head stands against nothing;
- a registration that arrives after the hub read its head still gives the row its task, also on a row from before the
  migration and one the previous hub code wrote;
- the previous hub code, after a rollback, reads nothing of GitHub for a head only a session's read named, and takes and
  passes over the registrations of such a row as of any other;
- what a read said of a head goes with that head, whichever hub writes the next one, so a registration of a rollback's
  delayed pushes is never held back by it (drawn histories: `test_records_head_histories.py`);
- the head GitHub named to the hub already (`hub.covered_pull`) decides a verdict without any read, and the registration
  of an older push that arrives after it does not take the head away (#5878).

Red on the old state: another head than the kept one was `stale_head` at once, and the session of another task got
`not_core`, whoever owned it."""

from __future__ import annotations

import asyncio
import importlib
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub import features
from agent_hub.crypto.encoding import format_time
from agent_hub.operations import review_records
from agent_hub.pulls import handoff, review_carry
from agent_hub.pulls.covered import store as covered_store
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.records import awaited, outside, outside_light, outside_merge, outside_read
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import OTHER, TAG, done, involve
from tests.platform.hub.contexts.test_ready_outside_hub import ANSWER, Installation, Reader, by_admin, context
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, fresh_budget, noted, rows
from tests.platform.hub.contexts.test_review_carry_outside import HUB_OFF, Outside, carried, judge
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import (
    ACCEPTED,
    read_pull,
    refused,
    seed,
    told,
    verdict,
)

__all__ = ["fresh_budget"]
ON = features.Switches("local", frozenset(features.FEATURES))
PULL: dict[str, Any] = {"repo": REPO, "number": 544, "findings": []}
GRACE_S = 301
"""A little more than `agent_hub.records.outside.GRACE`."""
READ = "github.get_pull_request"
BLOCKER = {"class": "merge_blocker", "harm": "data"}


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
    kept = "SELECT (SELECT count(*) FROM hub.operation), (SELECT count(*) FROM hub.pull_record)"
    before = ops.desk.rows(kept)
    response = ops.register(body)
    assert (response.status_code, response.headers["Retry-After"]) == (503, str(seconds)), response.text
    assert ops.desk.rows(kept) == before


def not_seen(kept: str = HEAD) -> tuple[Any, ...]:
    """The answer of a verdict whose head nobody named within the wait, with the head the hub keeps."""
    return "rejected", "params_invalid", {"refused": "head_not_seen", "head_sha": kept}, False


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


def left(ops: Ops) -> list[str | None]:
    """The head each decided verdict moved the row from, None for one that moved nothing."""
    return [head for (head,) in _details(ops, "review_record_moved")]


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
    assert (audited(ops), left(ops)) == ([("accepted", None, None, None)], [HEAD])
    # the read is no newer than itself: the same one never moves the row back
    waits(ops, verdict(ops, session, **PULL, head_sha=HEAD, read={**read, "head_sha": HEAD}))
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


def test_the_head_of_a_sessions_read_is_the_devices_word_until_the_hub_reads(ops: Ops) -> None:
    """The hub cannot know what GitHub answered the session, so a misreported head has the trust of a registered push:
    it never counts as the hub's own observation, which was one of the head before, and the hub's next read puts the row
    right."""
    task, session = created(ops)
    [(own,)] = ops.desk.rows("SELECT head_read_at FROM hub.pull_record_pull")
    assert own is not None
    ops.hub.clock.advance(GRACE_S)
    body = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
    assert told(ops.register(body).json()) == ACCEPTED
    assert ops.desk.rows("SELECT head_read_at FROM hub.pull_record_pull") == [(None,)]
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
    """A read from before the push, and one within the grace after it, may both have seen the old head."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    before = seen(ops, session, HEAD)
    ops.hub.clock.advance(GRACE_S)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    ops.hub.clock.advance(60)
    soon = seen(ops, session, HEAD)
    for run, read in ((1, before), (2, soon)):
        waits(ops, verdict(ops, session, **{**PULL, "run": run}, head_sha=HEAD, read=read))
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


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
    assert set(left(ops)) == {None}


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
    assert left(ops) == [None]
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
def test_a_verdict_whose_head_nobody_named_is_refused_and_nothing_is_stored(ops: Ops, why: str) -> None:
    """`head_not_seen` after `WAIT` (three minutes), and at once for a row the installation does not reach or the hub
    never read in its time. Red on the old state: the record was stored at a head the hub did not keep."""
    _task, session = created(ops, read=why == "waited")
    if why == "out of scope":
        ops.desk.execute("UPDATE hub.pull_record_pull SET state = %s", outside_read.OUT_OF_SCOPE)
    elif why == "never read":
        ops.hub.clock.advance(outside_read.NEW_SECONDS + 1)
    kept = ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p")
    found = [BLOCKER, {"class": "task_todo"}]
    body = verdict(ops, session, **{**PULL, "findings": found}, head_sha=NEWER, details=True)
    ops.hub.clock.advance(1)  # the read of `created` began before the verdict first came
    if why == "waited":
        waits(ops, body)
        ops.hub.clock.advance(review_records.WAIT.total_seconds() - 1)
        waits(ops, body)
        ops.hub.clock.advance(1)  # the wait ends at exactly `WAIT`
    assert told(ops.register(body).json()) == not_seen()
    assert told(ops.register(body).json()) == (*not_seen()[:3], True)  # a repetition of the registration names the same
    assert audited(ops) == [("head_not_seen", HEAD, None, None)]
    assert ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p") == kept
    for table in ("pull_record", "pull_finding", "task_todo_item"):
        assert ops.desk.rows(f"SELECT count(*) FROM hub.{table}") == [(0,)], table


@pytest.mark.parametrize("by", ["push", "read of the hub", "read of the session"])
def test_the_same_verdict_after_the_refusal_is_decided_anew(ops: Ops, by: str) -> None:
    """A refused registration holds no dedupe slot: the same verdict under a new operation is stored once a push, the
    hub's scheduled read or a read of the session names its head."""
    task, session = created(ops)
    ops.hub.clock.advance(1)
    first = verdict(ops, session, dedupe="same", **PULL, head_sha=NEWER, details=True)
    waits(ops, first)
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    assert told(ops.register(first).json()) == not_seen()
    ops.hub.clock.advance(GRACE_S)
    named: dict[str, Any] = {}
    if by == "push":
        assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    elif by == "read of the hub":
        due(ops)
        assert reads(ops, NEWER) == 1
    else:
        named = {"read": seen(ops, session, NEWER)}
    again = verdict(ops, session, dedupe="same", **PULL, head_sha=NEWER, details=True, **named)
    assert told(ops.register(again).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert ops.desk.rows("SELECT kind, head_sha, run FROM hub.pull_record") == [("review", NEWER, 1)]


def chosen(ops: Ops) -> tuple[list[Any], list[Any]]:
    """What the hub reads of GitHub outside the core repositories now, by the statements that choose it: the rows of the
    scheduled read (`outside_read.DUE`) and the runs whose review is compared (`review_carry.DUE_OUTSIDE`)."""
    now = ops.hub.clock()
    busy = now - timedelta(seconds=outside_read.READ_SECONDS)
    params = {"org": ops.desk.org, "now": now, "busy": busy, "recent": busy, "limit": 50}
    with ops.hub.pool.connection() as connection:
        rows_due = [row[2] for row in connection.execute(outside_read.DUE, params).fetchall()]
        compared = [item.run for item in review_carry.due_outside(connection, UUID(str(ops.desk.org)), now)]
    return rows_due, compared


PREVIOUS_DUE_OUTSIDE = (
    "SELECT p.org_id, p.id, p.repo, p.number, '', p.head_sha, x.run, x.id, x.head_sha, true FROM"
    " hub.pull_record_pull p CROSS JOIN LATERAL (SELECT n.*, bool_or(n.blockers > 0) OVER () AS blocked FROM"
    " (SELECT DISTINCT ON (y.run) y.run, y.id, y.head_sha, y.blockers, y.at FROM hub.pull_record y WHERE"
    " y.pull_id = p.id AND y.kind = 'review' ORDER BY y.run, y.at DESC, y.id DESC) n) x WHERE p.org_id = %(org)s"
    " AND p.head_at > %(since)s AND p.state IS DISTINCT FROM 'merged' AND NOT x.blocked AND x.head_sha <>"
    " p.head_sha AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = p.org_id AND r.full_name = p.repo"
    " AND r.unlisted_at IS NULL) AND NOT EXISTS (SELECT 1 FROM hub.pull_record_comparison c WHERE c.pull_id ="
    " p.id AND c.head_sha = p.head_sha AND c.run = x.run) ORDER BY x.at DESC, p.number DESC, x.run LIMIT"
    " %(limit)s"
)
"""The runs the hub before ADR-4405 compares (`review_carry.DUE_OUTSIDE` there), word for word."""


def previously(ops: Ops) -> list[tuple[int, str, str]]:
    """The runs that hub compares by reading GitHub, each with the reviewed head and the row's."""
    since = ops.hub.clock() - review_carry.OUTSIDE_WINDOW
    with ops.hub.pool.connection() as connection:
        found = connection.execute(PREVIOUS_DUE_OUTSIDE, {"org": ops.desk.org, "since": since, "limit": 200}).fetchall()
    return [(row[6], row[8], row[5]) for row in found]


def test_neither_a_wait_nor_a_moved_head_makes_the_hub_read(ops: Ops) -> None:
    """KONZEPT E-93, asked of the statements that choose what the hub reads: the row's turn stays half an hour away
    while a verdict waits, after its refusal and after the write that moves the head to the one a session's read
    named. The hub before ADR-4405 reads nothing for it either."""
    _task, session = created(ops)
    assert told(ops.register(verdict(ops, session, **{**PULL, "run": 2})).json()) == ACCEPTED
    now = ops.hub.clock()
    ops.desk.execute("UPDATE hub.pull_record_pull SET read_at = %s, read_due_at = %s", now, now + timedelta(minutes=30))
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert chosen(ops) == ([], [])
    body = verdict(ops, session, **PULL, head_sha=NEWER)
    waits(ops, body)
    assert chosen(ops) == ([], [])
    ops.hub.clock.advance(review_records.WAIT.total_seconds())
    assert told(ops.register(body).json()) == refused("head_not_seen")
    assert chosen(ops) == ([], [])
    ops.hub.clock.advance(GRACE_S)
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert outside.seen(connection, pull, NEWER, began=ops.hub.clock())
    assert ops.desk.rows("SELECT head_sha FROM hub.pull_record_pull") == [(NEWER,)]
    assert chosen(ops) == ([], [])
    assert previously(ops) == []


@pytest.mark.parametrize("then", ["read of the hub", "push"])
def test_the_reviews_of_the_left_head_are_compared_only_once_the_hub_or_a_push_names_the_new_one(
    ops: Ops, then: str
) -> None:
    """Review 2 stands at the head the row leaves with the session's read. The comparison of ADR-2930 reads GitHub, so a
    verdict alone never makes it due (KONZEPT E-93). Red on the old state: Review 2 was due at once."""
    _task, session = created(ops)
    for run in (1, 2):
        assert told(ops.register(verdict(ops, session, **{**PULL, "run": run})).json()) == ACCEPTED
    ops.hub.clock.advance(GRACE_S)
    assert chosen(ops)[1] == []
    moved = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
    assert told(ops.register(moved).json()) == ACCEPTED
    assert left(ops)[-1] == HEAD
    assert chosen(ops)[1] == []
    ops.hub.clock.advance(1)
    if then == "push":
        assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    else:
        due(ops)
        assert reads(ops, NEWER) == 1
    assert chosen(ops)[1] == [2]


@pytest.mark.parametrize("given", [1, 2, None], ids=["Review 1", "Review 2", "the move alone"])
def test_a_late_registration_of_the_head_a_session_named_makes_the_earlier_reviews_due(
    ops: Ops, given: int | None
) -> None:
    """Production's state, `pull_records_outside_hub` off, so the hub's own read never names the head. Both runs are
    clean at `HEAD`, the platform pushes `NEWER`, and a session's read moves the row there more than five minutes later
    with the review it gives, or by the write alone, before the push is registered. The registration makes every run
    without a review of `NEWER` due, by this hub's statement and by that of the hub before, and the review is carried
    over. It is ordered by the end of its own operation. Red on the old state: no run was due before the next push."""
    task, session = created(ops, read=False)
    for run in (1, 2):
        assert told(ops.register(verdict(ops, session, **{**PULL, "run": run})).json()) == ACCEPTED
    ops.hub.clock.advance(60)
    push = done(ops, session, "github.push")
    ended = ops.hub.clock()
    ops.hub.clock.advance(GRACE_S)
    if given is None:
        [(pull,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
        with ops.hub.pool.connection() as connection, connection.transaction():
            assert outside.seen(connection, pull, NEWER, began=ops.hub.clock())
    else:
        body = verdict(ops, session, **{**PULL, "run": given}, head_sha=NEWER, read=seen(ops, session, NEWER))
        assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    off, scope = context(ops, HUB_OFF), Installation(ops.desk.org)
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert asyncio.run(outside_read.read_due(off, Reader(ANSWER), scope, outside_read.Budget())) == 0
    assert (chosen(ops)[1], previously(ops), judge(ops, Outside(), review_carry.Pace())) == ([], [], 0)
    pushed = {"repo": REPO, "number": 544, "head_sha": NEWER}
    assert involve(ops, session, push, "pushed", pull=pushed) == (200, {"replayed": False})
    left_behind = [run for run in (1, 2) if run != given]
    assert sorted(chosen(ops)[1]) == left_behind
    assert sorted(previously(ops)) == [(run, HEAD, NEWER) for run in left_behind]
    assert ops.desk.rows("SELECT head_at, registered_at FROM hub.pull_record_pull") == [(ended, None)]
    previous(ops, session, "7" * 40, ended, taken=False)
    assert judge(ops, Outside(), review_carry.Pace()) == len(left_behind)
    assert carried(ops) == [(run, NEWER, HEAD) for run in left_behind]


def test_the_wait_is_three_minutes() -> None:
    """The bound ADR-4405 states: the runner sends a registration again for ten minutes."""
    assert review_records.WAIT.total_seconds() == 180
    assert review_records.AGAIN_S == 15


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
    """Core pull request #7 at `HEAD`, reconciled and read a minute ago by the hub's clock (a later read of the row
    would keep the reader's next one out, `pulls.store.write_pull`); its session and the reader's queue."""
    task, session = ops.session()
    repo = seed(ops, task)
    ops.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", ops.hub.clock() - timedelta(minutes=1))
    ops.desk.execute("UPDATE hub.core_pull SET read_at = %s", ops.hub.clock() - timedelta(minutes=1))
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
    assert left(ops) == [None]


@pytest.mark.parametrize("why", ["reconciled", "waited"])
def test_a_core_pull_request_is_stale_only_after_a_later_reconciliation(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """After the wait the same verdict is stored once the reader has seen its head; the refusal queues no read and moves
    nothing the hub builds or reads next by (`changed_at`)."""
    repo, session, queue = core(ops, monkeypatch)
    kept_row = ops.desk.rows("SELECT p::text FROM hub.core_pull p")
    body = verdict(ops, session, head_sha=NEWER, findings=[], details=True, dedupe="same")
    waits(ops, body)
    ops.hub.clock.advance(5 if why == "reconciled" else review_records.WAIT.total_seconds())
    if why == "reconciled":
        ops.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", ops.hub.clock())
        kept = {"refused": "stale_head", "head_sha": HEAD}
        assert told(ops.register(body).json()) == ("rejected", "params_invalid", kept, False)
        return
    assert told(ops.register(body).json()) == not_seen()
    assert ops.desk.rows("SELECT p::text FROM hub.core_pull p") == kept_row
    assert ops.desk.rows("SELECT count(*) FROM hub.pull_record") == [(0,)]
    assert queue.stats()["waiting"] == 0
    ops.hub.clock.advance(1)
    read_pull(ops, repo, records_decide=True, head=NEWER)
    again = verdict(ops, session, head_sha=NEWER, findings=[], details=True, dedupe="same")
    assert told(ops.register(again).json()) == ACCEPTED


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
    assert told(ops.register(body).json()) == refused("head_not_seen")


PREVIOUS_NOTE = (
    "INSERT INTO hub.pull_record_pull AS p (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
    " updated_at) VALUES (%(id)s, %(org)s, %(wg)s, %(repo)s, %(number)s, %(head)s, %(task)s, %(at)s, %(now)s, %(now)s)"
    " ON CONFLICT (org_id, repo, number) DO UPDATE SET wg_id = EXCLUDED.wg_id, head_sha = EXCLUDED.head_sha,"
    " task_id = EXCLUDED.task_id, head_at = EXCLUDED.head_at, updated_at = EXCLUDED.updated_at,"
    " open_blockers = CASE WHEN p.head_sha = EXCLUDED.head_sha THEN p.open_blockers ELSE"
    " COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = EXCLUDED.head_sha"
    " AND r.kind = 'review' AND r.run = 1), 0)"
    " + COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = EXCLUDED.head_sha"
    " AND r.kind = 'review' AND r.run = 2), 0) END"
    " WHERE p.head_at < EXCLUDED.head_at RETURNING id"
)
"""The registration as the hub before ADR-4405 writes it (`outside.NOTE` there), word for word."""


def previous(ops: Ops, session: str, head: str, at: datetime, *, taken: bool = True) -> None:
    """A registration of the session's task that the previous hub code writes, so without any column of ADR-4405;
    whether its statement changed the row (`taken`)."""
    task, wg = ops.scene.sessions[session]
    values = {"id": uuid4(), "org": ops.desk.org, "wg": wg, "task": task, "repo": REPO.lower(), "number": 544}
    with ops.hub.pool.connection() as connection, connection.transaction():
        written = connection.execute(PREVIOUS_NOTE, {**values, "head": head, "at": at, "now": ops.hub.clock()})
        assert (written.fetchone() is not None) == taken


@pytest.mark.parametrize("before", ["older row", "new row", "head a session's read named"])
def test_a_registration_that_arrives_after_the_hub_read_its_head_still_gives_the_row_its_task(
    ops: Ops, before: str
) -> None:
    """Task B pushes, the hub's own read sees the head a minute later, and only then B's registration arrives. It is
    compared with the registration before it, never with the read, so the pull request is B's: B gives the record and A
    does not. Red on the old state for a row from before the migration: the read had moved the time B's push lost to."""
    if before == "new row":
        task, session = created(ops)
    else:
        task, session = ops.session()
        previous(ops, session, HEAD, ops.hub.clock())
        assert reads(ops, HEAD) == 1
    due(ops)
    other, pusher = ops.session()
    push = done(ops, pusher, "github.push")
    ops.hub.clock.advance(60)
    if before == "head a session's read named":
        first = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
        assert told(ops.register(first).json()) == ACCEPTED
        ops.hub.clock.advance(1)
    assert reads(ops, NEWER) == 1
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    pull = {"repo": REPO, "number": 544, "head_sha": NEWER}
    assert involve(ops, pusher, push, "pushed", pull=pull) == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, NEWER, other, 0, 0)]
    theirs = verdict(ops, session, **{**PULL, "run": 2}, head_sha=NEWER, details=True)
    assert told(ops.register(theirs).json())[2] == {"refused": "other_task", "task_id": other}
    assert told(ops.register(verdict(ops, pusher, **{**PULL, "run": 2}, head_sha=NEWER)).json()) == ACCEPTED
    assert ops.desk.rows("SELECT task_id::text FROM hub.pull_record WHERE run = 2") == [(other,)]


def confirmed(ops: Ops) -> Any:
    """When the newest session's read named the head the row kept already."""
    [(at,)] = ops.desk.rows("SELECT head_confirmed_at FROM hub.pull_record_pull")
    return at


def accepted(ops: Ops, read: dict[str, Any]) -> Any:
    """When the hub accepted the read a verdict names; the runner asks GitHub only after it."""
    [(at,)] = ops.desk.rows("SELECT decided_at FROM hub.operation WHERE id = %s", read["operation_id"])
    return at


@pytest.mark.parametrize("first", ["the restored head", "the temporary head"])
def test_the_delayed_verdict_of_another_task_never_brings_a_left_head_back(ops: Ops, first: str) -> None:
    """The hub cannot read the repository. An admin's task reads the head of a push outside the platform, another such
    push restores the head before, and the task of the row reads and reviews that one. Whichever verdict comes first,
    the row and the device's facts end at the restored head. Red on the old state with the restored head first: its read
    was dropped, since it moved nothing, and the older read moved the row back."""
    task, session = created(ops, read=False)
    other, stranger = ops.session()
    by_admin(ops, other)
    ops.hub.clock.advance(GRACE_S)
    temporary = seen(ops, stranger, NEWER)
    ops.hub.clock.advance(60)
    restored = seen(ops, session, HEAD)
    ops.hub.clock.advance(1)
    ours = verdict(ops, session, **PULL, read=restored, details=True)
    theirs = verdict(ops, stranger, **PULL, head_sha=NEWER, read=temporary, details=True)
    if first == "the restored head":
        assert told(ops.register(ours).json()) == ACCEPTED
        assert told(ops.register(theirs).json()) == not_seen()
        assert ops.desk.rows("SELECT head_sha FROM hub.pull_record") == [(HEAD,)]
    else:
        assert told(ops.register(theirs).json()) == ACCEPTED
        assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
        assert told(ops.register(ours).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    answer = ops.fleet.client(ops.device).get(f"/v1/device/core-reviews/{REPO}/{HEAD}?number=544")
    assert answer.json()["pull"] == {"number": 544, "head_sha": HEAD}
    assert answer.json()["review1"]["counts"] is True


@pytest.mark.parametrize(
    "by", ["another session of the task", "an admin's task", "a read not yet registered", "older row"]
)
def test_whoever_confirms_the_kept_head_no_older_read_moves_it(ops: Ops, by: str) -> None:
    """The older read is one of the row's task here. A newer one still moves the row."""
    if by == "older row":
        task, session = ops.session()
        previous(ops, session, HEAD, ops.hub.clock())
    else:
        task, session = created(ops, read=False)
    other, second = ops.session()
    if by == "another session of the task":
        ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE id = %s", task, second)
        ops.scene.sessions[second] = ops.scene.sessions[session]
    else:
        by_admin(ops, other)
    ops.hub.clock.advance(GRACE_S)
    older = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER), details=True)
    ops.hub.clock.advance(60)
    if by == "a read not yet registered":
        named = {"operation_id": ops.decide(second, READ)[0], "head_sha": HEAD}
    else:
        named = seen(ops, second, HEAD)
    assert told(ops.register(verdict(ops, second, **PULL, read=named)).json()) == ACCEPTED
    assert confirmed(ops) == accepted(ops, named)
    ops.hub.clock.advance(1)
    assert told(ops.register(older).json()) == not_seen()
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    newer = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
    assert told(ops.register(newer).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


@pytest.mark.parametrize("wrong", ["another pull request", "another task", "another head", "failed", "no read"])
def test_only_a_read_of_this_pull_request_by_the_task_confirms_its_head(ops: Ops, wrong: str) -> None:
    """The verdict is stored all the same: the hub keeps its head."""
    _task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    named: dict[str, Any] = {}
    if wrong == "failed":
        operation = ops.decide(session, READ)[0]
        ops.finish(operation, "failed")
        named = {"read": {"operation_id": operation, "head_sha": HEAD}}
    elif wrong != "no read":
        reader = ops.session()[1] if wrong == "another task" else session
        tag = OTHER if wrong == "another pull request" else TAG
        named = {"read": seen(ops, reader, NEWER if wrong == "another head" else HEAD, tag=tag)}
    assert told(ops.register(verdict(ops, session, **PULL, **named)).json()) == ACCEPTED
    assert confirmed(ops) is None


def test_a_refused_or_repeated_verdict_confirms_nothing(ops: Ops) -> None:
    _task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    first = verdict(ops, session, dedupe="one", **PULL, read=seen(ops, session, HEAD))
    assert told(ops.register(first).json()) == ACCEPTED
    kept = ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p")
    assert confirmed(ops) is not None
    ops.hub.clock.advance(60)
    read = seen(ops, session, HEAD)
    assert told(ops.register(verdict(ops, session, **PULL, read=read)).json()) == refused("review_recorded")
    assert ops.register(verdict(ops, session, dedupe="one", **PULL, read=read)).json()["state"] == "duplicate"
    assert told(ops.register(first).json()) == (*ACCEPTED[:3], True)
    assert ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p") == kept


def test_the_hubs_own_read_from_before_a_confirmation_moves_nothing_and_its_next_one_does(ops: Ops) -> None:
    """The same order with the hub's own read: it began before the session's and is written after its verdict."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    began = ops.hub.clock()
    ops.hub.clock.advance(60)
    assert told(ops.register(verdict(ops, session, **PULL, read=seen(ops, session, HEAD))).json()) == ACCEPTED
    ops.hub.clock.advance(1)
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    row, facts = (pull, REPO.lower(), 544, None, None), {"head_sha": NEWER}
    late = outside_read.write_params(row, "open", facts, ops.hub.clock(), began=began)
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute(outside_read.WRITE, late)
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    due(ops)
    assert reads(ops, NEWER) == 1
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


def test_a_late_registration_of_a_left_head_takes_the_task_and_not_the_confirmed_head(ops: Ops) -> None:
    """Another task pushes, a push outside the platform restores the head before, the row's task reads and reviews it,
    and only then the first push is registered."""
    _task, session = created(ops)
    ops.hub.clock.advance(10)
    other, pusher = ops.session()
    push = done(ops, pusher, "github.push")
    ops.hub.clock.advance(GRACE_S)
    assert told(ops.register(verdict(ops, session, **PULL, read=seen(ops, session, HEAD))).json()) == ACCEPTED
    pull = {"repo": REPO, "number": 544, "head_sha": NEWER}
    assert involve(ops, pusher, push, "pushed", pull=pull) == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, HEAD, other, 0, 0)]


def test_a_registration_of_the_previous_hub_after_a_confirmation_names_the_head(ops: Ops) -> None:
    """A rollback: the previous hub code takes a push and leaves the time of the confirmation. After the upgrade a read
    from before the push moves nothing, one after its grace does."""
    task, session = created(ops, read=False)
    ops.hub.clock.advance(GRACE_S)
    assert told(ops.register(verdict(ops, session, **PULL, read=seen(ops, session, HEAD))).json()) == ACCEPTED
    left_head = seen(ops, session, HEAD)
    ops.hub.clock.advance(60)
    previous(ops, session, NEWER, ops.hub.clock())
    ops.hub.clock.advance(GRACE_S)
    late = verdict(ops, session, **{**PULL, "run": 2}, read=left_head, details=True)
    assert told(ops.register(late).json()) == not_seen(NEWER)
    body = verdict(ops, session, **PULL, head_sha="7" * 40, read=seen(ops, session, "7" * 40))
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, "7" * 40, task, 0, 0)]


def test_a_confirmation_alone_makes_no_read_and_no_comparison_due(ops: Ops) -> None:
    """KONZEPT E-93, asked of the statements that choose what the hub reads, where a comparison waits for the hub's own
    read: a session's read moved the row past two reviews. Neither the write alone nor a verdict that carries one makes
    it due, and the write changes no other column and keeps no version of the row."""
    _task, session = created(ops)
    for run in (1, 2):
        assert told(ops.register(verdict(ops, session, **{**PULL, "run": run})).json()) == ACCEPTED
    ops.hub.clock.advance(GRACE_S)
    moved = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
    assert told(ops.register(moved).json()) == ACCEPTED
    now = ops.hub.clock()
    later = now + timedelta(minutes=30)
    ops.desk.execute("UPDATE hub.pull_record_pull SET read_at = %s, read_due_at = %s", now, later)
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert chosen(ops) == ([], [])
    kept = (
        "SELECT to_jsonb(p) - 'head_confirmed_at', (SELECT count(*) FROM hub.row_history) FROM hub.pull_record_pull p"
    )
    before = ops.desk.rows(kept)
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with ops.hub.pool.connection() as connection, connection.transaction():
        outside.confirm(connection, pull, NEWER, began=ops.hub.clock())
    assert confirmed(ops) == ops.hub.clock()
    assert ops.desk.rows(kept) == before
    assert chosen(ops) == ([], [])
    for selector in (outside_read.DUE, review_carry.DUE_OUTSIDE, outside_merge.BUILD_DUE, outside_light.PENDING):
        assert "head_confirmed_at" not in selector
        assert "head_observed" not in selector
    marks = "SELECT head_at, head_read_at, head_seen_at, head_moved_at, read_at, read_due_at FROM hub.pull_record_pull"
    times = ops.desk.rows(marks)
    ops.hub.clock.advance(1)
    read = seen(ops, session, NEWER)
    second = verdict(ops, session, **{**PULL, "run": 2}, head_sha=NEWER, read=read)
    assert told(ops.register(second).json()) == ACCEPTED
    assert confirmed(ops) == accepted(ops, read)
    assert (ops.desk.rows(marks), chosen(ops)[1]) == (times, [])


PREVIOUS_READ = (
    "UPDATE hub.pull_record_pull SET state = COALESCE(%(state)s, state), facts = %(facts)s, read_at = %(now)s,"
    " read_due_at = CASE WHEN COALESCE(%(state)s, state) IN ('closed', 'out_of_scope') THEN"
    " CASE WHEN"
    " state IS NOT DISTINCT FROM COALESCE(%(state)s, state) AND facts IS NOT DISTINCT FROM %(facts)s"
    " AND updated_at < %(settled)s AND head_at < %(settled)s"
    " THEN 'infinity'::timestamptz ELSE %(now)s + %(slow)s::interval END"
    " WHEN"
    " state IS DISTINCT FROM COALESCE(%(state)s, state)"
    " OR facts IS DISTINCT FROM %(facts)s OR updated_at > %(recent)s OR head_at > %(recent)s"
    " OR (ready_head IS NOT NULL AND (ready_outcome IS NULL"
    " OR ready_outcome IN ('claimed', 'unconfirmed', 'compare', 'reverting')))"
    " OR (light_head IS NOT NULL AND (light_outcome IS NULL OR light_outcome = 'claimed'))"
    " OR (merge_head = head_sha AND merge_failure IS NULL AND merge_built_at > %(recent)s)"
    " THEN %(now)s + %(fast)s::interval"
    " WHEN %(facts)s::jsonb ->> 'checks' = 'pending' THEN %(now)s + %(pending)s::interval"
    " ELSE %(now)s + %(slow)s::interval END,"
    " ready_outcome = CASE WHEN ready_outcome = 'unconfirmed' AND ready_operation = %(asked)s"
    " AND %(facts)s::jsonb IS NOT NULL THEN 'compare' ELSE ready_outcome END,"
    " updated_at = CASE WHEN state IS DISTINCT FROM COALESCE(%(state)s, state) OR facts IS DISTINCT FROM %(facts)s"
    " THEN %(now)s ELSE updated_at END WHERE id = %(id)s"
)
"""The hub's own read as the hub before ADR-4405 writes it (`outside_read.WRITE` there), word for word."""


def observes(ops: Ops, head: str | None, *, state: str | None = "open", statement: Any = PREVIOUS_READ) -> None:
    """The hub's own read of the row now, by the previous hub or by `statement`: GitHub shows `head`, or the read fails
    or shows nothing (None)."""
    facts = None
    if head is not None:
        answer = deepcopy(ANSWER)
        pull = answer["repository"]["pullRequest"]
        pull["headRefOid"] = pull["commits"]["nodes"][0]["commit"]["oid"] = head
        state, facts = outside_read.facts_of(answer, REPO, 544)
        assert facts is not None
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    values = outside_read.write_params((row, REPO.lower(), 544, None, None), state, facts, ops.hub.clock())
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert connection.execute(statement, values).rowcount == 1


@pytest.mark.parametrize(
    "when", ["the first migration", "a rollback", "a rollback that failed since", "an upgrade that failed since"]
)
def test_no_older_read_moves_the_row_past_a_read_of_the_previous_hub(ops: Ops, when: str) -> None:
    """The session reads a temporary head, GitHub returns to the kept one, and the previous hub's read shows that one,
    which it writes into `facts` and `read_at` alone. The verdict on the temporary head comes after the upgrade: it
    waits, the reviews of the true head still count, and the hub's next read answers `stale_head`. A later read that
    fails, of either hub, takes nothing of that away. Red on the old state: the older read moved the row."""
    if when == "the first migration":
        task, session = ops.session()
        previous(ops, session, HEAD, ops.hub.clock())
    else:
        task, session = created(ops)
    assert told(ops.register(verdict(ops, session, **PULL)).json()) == ACCEPTED
    ops.hub.clock.advance(GRACE_S)
    older = seen(ops, session, NEWER)
    ops.hub.clock.advance(60)
    observes(ops, HEAD)
    if when.endswith("failed since"):
        ops.hub.clock.advance(61)
        observes(ops, None, state=None, statement=outside_read.WRITE if "upgrade" in when else PREVIOUS_READ)
    ops.hub.clock.advance(1)
    late = verdict(ops, session, **PULL, head_sha=NEWER, read=older, details=True)
    waits(ops, late)
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    answer = ops.fleet.client(ops.device).get(f"/v1/device/core-reviews/{REPO}/{HEAD}?number=544").json()
    assert (answer["pull"], answer["review1"]["counts"]) == ({"number": 544, "head_sha": HEAD}, True)
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert reads(ops, HEAD) == 1
    stale = {"refused": "stale_head", "head_sha": HEAD}
    assert told(ops.register(late).json()) == ("rejected", "params_invalid", stale, False)


@pytest.mark.parametrize("statement", [PREVIOUS_READ, outside_read.WRITE], ids=["previous hub", "this hub"])
@pytest.mark.parametrize("then", ["a later read", "failed", "out of scope"])
def test_a_later_read_moves_the_row_and_a_read_without_a_head_holds_nothing(
    ops: Ops, then: str, statement: Any
) -> None:
    """After a read of the hub that showed the kept head, a session's later one still moves the row. One of the hub that
    failed or reaches nothing says nothing of the head, so the record of an unreadable repository is stored."""
    task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    if then == "a later read":
        observes(ops, HEAD, statement=statement)
        ops.hub.clock.advance(1)
    read = seen(ops, session, NEWER)
    ops.hub.clock.advance(60)
    if then != "a later read":
        observes(ops, None, state=outside_read.OUT_OF_SCOPE if then == "out of scope" else None, statement=statement)
        ops.hub.clock.advance(1)
    assert told(ops.register(verdict(ops, session, **PULL, head_sha=NEWER, read=read)).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


def test_a_read_older_than_the_previous_hubs_confirms_nothing(ops: Ops) -> None:
    _task, session = created(ops)
    ops.hub.clock.advance(GRACE_S)
    read = seen(ops, session, HEAD)
    ops.hub.clock.advance(60)
    observes(ops, NEWER)
    assert told(ops.register(verdict(ops, session, **PULL, read=read)).json()) == ACCEPTED
    assert confirmed(ops) is None


@pytest.mark.parametrize("showed", ["the kept head", "the kept head, then failed", "another head"])
def test_a_late_registration_yields_only_to_a_read_of_the_previous_hub_that_showed_the_kept_head(
    ops: Ops, showed: str
) -> None:
    """The task of the late registration takes the row either way, and its head only where no later read of the hub
    showed the kept one."""
    created(ops)
    ops.hub.clock.advance(10)
    other, pusher = ops.session()
    push = done(ops, pusher, "github.push")
    ops.hub.clock.advance(GRACE_S)
    observes(ops, "7" * 40 if showed == "another head" else HEAD)
    if showed.endswith("failed"):
        ops.hub.clock.advance(61)
        observes(ops, None, state=None)
    pull = {"repo": REPO, "number": 544, "head_sha": NEWER}
    assert involve(ops, pusher, push, "pushed", pull=pull) == (200, {"replayed": False})
    kept = NEWER if showed == "another head" else HEAD
    assert rows(ops) == [(REPO.lower(), 544, kept, other, 0, 0)]


EVIDENCE = {
    "head_at": "head_at = %(at)s - interval '5 minutes'",
    "registered_at": "registered_at = %(at)s - interval '5 minutes', head_at = 'epoch'",
    "head_read_at": "head_read_at = %(at)s",
    "head_seen_at": "head_seen_at = %(at)s",
    "head_confirmed_at": "head_confirmed_at = %(at)s",
    "left_read_at": "left_read_at = %(at)s",
    "head_observed_at": "head_observed = 'x', head_observed_at = %(at)s",
    "a read that showed a head": """read_at = %(at)s, facts = '{"head_sha": "x"}'""",
    "a read that failed": "read_at = %(at)s",
}
"""Every time of the row that says when a head was named (ADR-4405, "Every time the row keeps"), and a failed read."""


@pytest.mark.parametrize("evidence", sorted(EVIDENCE))
def test_the_statement_and_the_registration_order_every_time_of_the_row_alike(ops: Ops, evidence: str) -> None:
    """`outside.MOVED` and `Held.moves` for a read from before, at and after each time; only a failed read orders
    nothing, and a read counts from exactly five minutes after a registration."""
    created(ops, read=False)
    at = ops.hub.clock() + timedelta(minutes=30)
    ops.desk.execute("UPDATE hub.pull_record_pull SET " + EVIDENCE[evidence].replace("%(at)s", "%s"), at)
    for seconds in (-1, 0, 1):
        values = {"seen": NEWER, "began": at + timedelta(seconds=seconds)}
        with ops.hub.pool.connection() as connection, connection.transaction():
            row = connection.execute(f"SELECT {outside.MOVED} FROM hub.pull_record_pull p", values).fetchone()
            held = outside.held(connection, UUID(str(ops.desk.org)), REPO, 544)
        assert row is not None
        assert held is not None
        moves = (
            seconds > 0
            or evidence == "a read that failed"
            or (seconds == 0 and evidence in ("head_at", "registered_at"))
        )
        assert (row[0], held.moves(values["began"])) == (moves, moves)


def named_by_a_session(ops: Ops, *runs: int) -> tuple[str, str]:
    """The task and session of a pull request reviewed clean at `HEAD` in `runs`, whose row a session's read with a
    clean Review 1 moved to `NEWER`, ten minutes after its registration."""
    task, session = created(ops, read=False)
    for run in runs:
        assert told(ops.register(verdict(ops, session, **{**PULL, "run": run})).json()) == ACCEPTED
    ops.hub.clock.advance(600)
    body = verdict(ops, session, **PULL, head_sha=NEWER, read=seen(ops, session, NEWER))
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    return task, session


@pytest.mark.parametrize("runs", [(1, 2), (2,), ()], ids=["both", "Review 2", "none"])
@pytest.mark.parametrize("since", ["nothing", "failed read", "registration that ended before the read"])
def test_the_previous_hub_reads_nothing_for_a_head_only_a_session_named(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, runs: tuple[int, ...], since: str
) -> None:
    """A rollback before the hub read the new head: the previous hub's pass compares reviews before it reads its rows
    (`agent_hub.pulls.reader`), by its own statement, and that comparison starts with GitHub's pull request. Red on the
    old state: the verdict had moved the head, so Review 2 of the head before was compared at once."""
    task, session = named_by_a_session(ops, *runs)
    if since == "registration that ended before the read":
        with ops.hub.pool.connection() as connection, connection.transaction():
            ended = ops.hub.clock() - timedelta(seconds=400)
            wg = ops.scene.sessions[session][1]
            place: dict[str, Any] = {"org": ops.desk.org, "wg": wg, "task": UUID(task), "pull": (REPO, 544)}
            assert outside.note(connection, **place, head="7" * 40, at=ended, now=ops.hub.clock(), by=uuid4())
        assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    elif since == "failed read":
        observes(ops, None, state=None)
    monkeypatch.setattr(review_carry, "DUE_OUTSIDE", PREVIOUS_DUE_OUTSIDE)
    github = Outside()
    assert judge(ops, github, review_carry.Pace()) == 0
    assert (github.asked, previously(ops)) == ([], [])


@pytest.mark.parametrize("then", ["a push", "the hub's read"])
def test_the_previous_hub_compares_again_once_a_registration_or_the_hub_names_the_head(ops: Ops, then: str) -> None:
    """As for every row: only the head a session alone named is left out."""
    _task, session = named_by_a_session(ops, 1, 2)
    ops.hub.clock.advance(1)
    if then == "a push":
        previous(ops, session, "7" * 40, ops.hub.clock())
        assert sorted(previously(ops)) == [(1, NEWER, "7" * 40), (2, HEAD, "7" * 40)]
    else:
        due(ops)
        assert reads(ops, NEWER) == 1
        assert previously(ops) == [(2, HEAD, NEWER)]
    assert ops.desk.rows("SELECT registered_at FROM hub.pull_record_pull") == [(None,)]


def test_the_previous_hub_orders_the_registrations_of_such_a_row_as_of_any_other(ops: Ops) -> None:
    """Its statement compares `head_at`, which the row has put aside: a registration that ended before the newest one or
    with it still changes nothing, a later one gives the row its task and head. The same on this hub."""
    task, _session = named_by_a_session(ops, 1, 2)
    [(registered,)] = ops.desk.rows("SELECT registered_at FROM hub.pull_record_pull")
    other, pusher = ops.session()
    kept = ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p")
    for ended in (registered - timedelta(seconds=1), registered):
        previous(ops, pusher, "7" * 40, ended, taken=False)
        with ops.hub.pool.connection() as connection, connection.transaction():
            wg = ops.scene.sessions[pusher][1]
            place: dict[str, Any] = {"org": ops.desk.org, "wg": wg, "task": UUID(other), "pull": (REPO, 544)}
            assert not outside.note(connection, **place, head="7" * 40, at=ended, now=ops.hub.clock(), by=uuid4())
    assert ops.desk.rows("SELECT p::text FROM hub.pull_record_pull p") == kept
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    later = registered + timedelta(seconds=1)
    previous(ops, pusher, "7" * 40, later)
    assert rows(ops) == [(REPO.lower(), 544, "7" * 40, other, 0, 0)]
    assert ops.desk.rows("SELECT head_at, registered_at FROM hub.pull_record_pull") == [(later, None)]


def test_an_unreadable_repository_keeps_and_shows_the_record_of_the_head_a_session_read(ops: Ops) -> None:
    """The case this decision began with: the App does not reach the repository, and a push outside the platform moved
    the head. The record counts for a device at once, and a rollback and the hub's vain read change nothing of it."""
    created(ops, read=False)
    observes(ops, None, state=outside_read.OUT_OF_SCOPE)
    ops.hub.clock.advance(GRACE_S)
    other, stranger = ops.session()
    by_admin(ops, other)
    body = verdict(ops, stranger, **PULL, head_sha=NEWER, read=seen(ops, stranger, NEWER))
    assert told(ops.register(body).json()) == ACCEPTED
    for statement in (PREVIOUS_READ, outside_read.WRITE):
        answer = ops.fleet.client(ops.device).get(f"/v1/device/core-reviews/{REPO}/{NEWER}?number=544").json()
        assert (answer["pull"], answer["review1"]["counts"]) == ({"number": 544, "head_sha": NEWER}, True)
        assert (chosen(ops)[1], previously(ops)) == ([], [])
        ops.hub.clock.advance(1)
        observes(ops, None, state=outside_read.OUT_OF_SCOPE, statement=statement)


def test_a_registration_of_the_previous_hub_is_the_newest_one_after_the_upgrade(ops: Ops) -> None:
    """A rollback: the hub's read moved the head, then the previous hub code writes registrations. It takes one that
    ended before that read, and after the upgrade its newest one decides: an older registration that arrives late moves
    nothing, and no read of the hub within the grace after it moves the head back."""
    created(ops)
    due(ops)
    other, pusher = ops.session()
    ended = ops.hub.clock()
    ops.hub.clock.advance(60)
    assert reads(ops, NEWER) == 1
    ops.hub.clock.advance(60)
    pushed = ops.hub.clock()
    [(wg,)] = ops.desk.rows("SELECT wg_id FROM hub.pull_record_pull")
    previous(ops, pusher, NEWER, ended)
    previous(ops, pusher, "f" * 40, pushed)
    ops.hub.clock.advance(60)
    late, _session = ops.session()
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not outside.note(
            connection,
            org=ops.desk.org,
            wg=wg,
            task=UUID(late),
            pull=(REPO, 544),
            head=NEWER,
            at=pushed - timedelta(seconds=30),
            now=ops.hub.clock(),
            by=uuid4(),
        )
    assert reads(ops, NEWER) == 1
    assert rows(ops) == [(REPO.lower(), 544, "f" * 40, other, 0, 0)]


def test_a_registration_restores_the_true_head_the_previous_hub_took_away(ops: Ops) -> None:
    """The App does not reach the repository. The registrations of a temporary push and of the push that restores the
    head are late; both runs review the restored head meanwhile, by reads of the session. In a rollback the previous hub
    applies the temporary push, and after the upgrade the other registration arrives. Red on the old state: the read
    that had confirmed the restored head kept the temporary one, and nothing could correct it, since both runs were
    recorded."""
    task, session = created(ops, read=False)
    observes(ops, None, state=outside_read.OUT_OF_SCOPE)
    ops.hub.clock.advance(60)
    done(ops, session, "github.push")
    ended = ops.hub.clock()
    ops.hub.clock.advance(60)
    restored = done(ops, session, "github.push")
    ops.hub.clock.advance(600)
    for run in (1, 2):
        read = seen(ops, session, HEAD)
        assert told(ops.register(verdict(ops, session, **{**PULL, "run": run}, read=read)).json()) == ACCEPTED
        assert confirmed(ops) == accepted(ops, read)
        ops.hub.clock.advance(1)
    previous(ops, session, NEWER, ended)
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    ops.hub.clock.advance(60)
    pull = {"repo": REPO, "number": 544, "head_sha": HEAD}
    assert involve(ops, session, restored, "pushed", pull=pull) == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    answer = ops.fleet.client(ops.device).get(f"/v1/device/core-reviews/{REPO}/{HEAD}?number=544").json()
    assert answer["pull"] == {"number": 544, "head_sha": HEAD}
    assert (answer["review1"]["counts"], answer["review2"]["counts"]) == (True, True)


# --- the head GitHub named to the hub already (`hub.covered_pull`, #5878) --------------------------------------------


OLDER = "7" * 40
"""The head of an older push whose registration reaches the hub late."""


def github_names(ops: Ops, head: str, **change: Any) -> datetime:
    """GitHub names `head` for the open pull request now, as a webhook delivery or the reader of the covered
    repositories keeps it; `change` are other values of the repository (`repo_state`, `taken`) or the pull request.
    GitHub's time."""
    now: datetime = ops.hub.clock()
    given = {"repo_state": "covered", "taken": None, "number": 544, "state": "open", "at": now} | change
    ops.desk.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, state, name_taken_at, due_at, first_seen_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, full_name) DO NOTHING",
        *(uuid4(), ops.desk.org, REPO.lower(), given["repo_state"], given["taken"], now, now),
    )
    [(repo,)] = ops.desk.rows("SELECT id FROM hub.covered_repo WHERE org_id = %s", ops.desk.org)
    ops.desk.execute(
        "INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, changed_at) VALUES (%s, %s, %s, %s, 'x', 'someone', true, %s, 'main', 'feature', %s,"
        " %s, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha,"
        " updated_at = EXCLUDED.updated_at",
        *(uuid4(), ops.desk.org, repo, given["number"], given["state"], head, now, given["at"], now),
    )
    return now


@pytest.mark.parametrize("row", ["read", "out of scope", "never read"])
def test_the_head_github_named_to_the_hub_decides_the_verdict_at_once(ops: Ops, row: str) -> None:
    """Red on the old state: the verdict waited three minutes for the hub's own read, or ended at once where that read
    does not reach the repository, with `head_not_seen` both times, while the hub held GitHub's head all along."""
    task, session = created(ops, read=row == "read")
    if row == "out of scope":
        observes(ops, None, state=outside_read.OUT_OF_SCOPE)
    elif row == "never read":
        ops.hub.clock.advance(outside_read.NEW_SECONDS + 1)
    ops.hub.clock.advance(1)
    named = github_names(ops, NEWER)
    ops.hub.clock.advance(1)
    body = verdict(ops, session, **PULL, head_sha=NEWER, details=True)
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    assert ops.desk.rows("SELECT head_sha, run FROM hub.pull_record") == [(NEWER, 1)]
    assert (audited(ops), left(ops)) == ([("accepted", None, None, None)], [HEAD])
    # GitHub's time, as the time of a head the hub's own read has not named yet
    assert ops.desk.rows("SELECT head_seen_at, head_read_at FROM hub.pull_record_pull") == [(named, None)]


@pytest.mark.parametrize(
    "why",
    [
        "another head",
        "closed",
        "merged",
        "another number",
        "no newer than the hub's read",
        "older than the name",
        "a row older than the name",
        "no longer covered",
    ],
)
def test_what_github_named_counts_only_for_exactly_this_open_pull_request_and_when_it_is_newer(
    ops: Ops, why: str
) -> None:
    task, session = created(ops)
    first = ops.hub.clock()
    ops.hub.clock.advance(10)
    changes: dict[str, dict[str, Any]] = {
        "closed": {"state": "closed"},
        "merged": {"state": "merged"},
        "another number": {"number": 545},
        "no newer than the hub's read": {"at": first},
        "older than the name": {"at": first + timedelta(seconds=1), "taken": first + timedelta(seconds=2)},
        "a row older than the name": {"taken": first + timedelta(seconds=1)},
        "no longer covered": {"repo_state": "not_installed"},
    }
    github_names(ops, OLDER if why == "another head" else NEWER, **changes.get(why, {}))
    waits(ops, verdict(ops, session, **PULL, head_sha=NEWER))
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]


def test_a_row_the_hub_read_as_merged_takes_no_head_github_named_later(ops: Ops) -> None:
    _task, session = created(ops, read=False)
    assert reads(ops, HEAD, state="MERGED") == 1
    ops.hub.clock.advance(1)
    github_names(ops, NEWER)
    answer = ops.register(verdict(ops, session, **PULL, head_sha=NEWER)).json()
    assert told(answer) == refused("stale_head")


def test_a_head_github_named_outweighs_an_older_read_that_names_another_one(ops: Ops) -> None:
    """The hub's read after the verdict first came still named the old head (`stale_head`); the push was just later."""
    task, session = created(ops)
    due(ops)
    body = verdict(ops, session, **PULL, head_sha=NEWER)
    waits(ops, body)
    ops.hub.clock.advance(1)
    assert reads(ops, HEAD) == 1
    ops.hub.clock.advance(1)
    github_names(ops, NEWER)
    assert told(ops.register(body).json()) == ACCEPTED
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]


def test_a_verdict_refused_for_its_own_facts_moves_no_head_github_named(ops: Ops) -> None:
    task, session = created(ops)
    ops.hub.clock.advance(1)
    github_names(ops, NEWER)
    wrong = {**PULL, "findings": [{"class": "merge_blocker"}]}
    assert told(ops.register(verdict(ops, session, **wrong, head_sha=NEWER)).json()) == refused("harm_missing")
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    assert left(ops) == [None]


def test_a_head_github_named_makes_the_hub_read_nothing(ops: Ops) -> None:
    """KONZEPT E-93, as for a head a session's read named: neither the row nor the review of the left head is due."""
    _task, session = created(ops)
    assert told(ops.register(verdict(ops, session, **{**PULL, "run": 2})).json()) == ACCEPTED
    now = ops.hub.clock()
    ops.desk.execute("UPDATE hub.pull_record_pull SET read_at = %s, read_due_at = %s", now, now + timedelta(minutes=30))
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert outside.told(connection, pull, NEWER, began=ops.hub.clock())
        assert not outside.told(connection, pull, HEAD, began=ops.hub.clock())  # no newer than what the row knows
    assert ops.desk.rows("SELECT head_sha FROM hub.pull_record_pull") == [(NEWER,)]
    assert chosen(ops) == ([], [])
    assert previously(ops) == []


def late(ops: Ops, session: str, *, confirmed: bool = False) -> str:
    """A push of the session to `OLDER` whose end the hub has not got yet, a newer push outside the platform GitHub told
    the hub of, and a verdict at its head `NEWER` (which the hub's own read `confirmed`); the operation of the push."""
    pushed, _answer = ops.decide(session, "github.push")
    ops.hub.clock.advance(5)
    github_names(ops, NEWER)
    ops.hub.clock.advance(5)
    assert told(ops.register(verdict(ops, session, **PULL, head_sha=NEWER)).json()) == ACCEPTED
    ops.hub.clock.advance(5)
    if confirmed:
        ops.desk.execute("UPDATE hub.pull_record_pull SET read_due_at = %s", ops.hub.clock())
        assert reads(ops, NEWER) == 1
        ops.hub.clock.advance(5)
    return pushed


@pytest.mark.parametrize("confirmed", [False, True], ids=["by GitHub's word alone", "after the hub's read"])
def test_a_late_registration_of_an_older_push_leaves_the_head_of_the_record(ops: Ops, confirmed: bool) -> None:
    """The end of an older push reaches the hub after the verdict. Red on the old state: the time it reached the hub
    made it the newest word, so the row went back to the head of that push and the record stood at no head."""
    task, session = created(ops)
    ops.hub.clock.advance(60)
    pushed = late(ops, session, confirmed=confirmed)
    ops.finish(pushed)
    pull = {"repo": REPO, "number": 544, "head_sha": OLDER}
    assert involve(ops, session, pushed, "pushed", pull=pull) == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, NEWER, task, 0, 0)]
    [(by,)] = ops.desk.rows("SELECT noted_by::text FROM hub.pull_record_pull")
    assert by == pushed  # the registration counts all the same, for the task and the order of the next ones
    answer = ops.fleet.client(ops.device).get(f"/v1/device/core-reviews/{REPO}/{NEWER}?number=544").json()
    assert answer["review1"]["counts"] is True


@pytest.mark.parametrize("why", ["a later push", "GitHub names it no more"])
def test_a_push_github_may_have_taken_later_still_moves_the_head(ops: Ops, why: str) -> None:
    task, session = created(ops)
    ops.hub.clock.advance(60)
    pushed = late(ops, session)
    if why == "a later push":
        pushed, _answer = ops.decide(session, "github.push")
    else:
        github_names(ops, OLDER)
    ops.hub.clock.advance(5)
    ops.finish(pushed)
    pull = {"repo": REPO, "number": 544, "head_sha": OLDER}
    assert involve(ops, session, pushed, "pushed", pull=pull) == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, OLDER, task, 0, 0)]


def test_the_records_read_the_covered_repositories_by_the_words_of_their_store() -> None:
    assert outside.COVERED_STATES == covered_store.READ_STATES
    assert outside.NAME_SINCE == covered_store.SINCE


OWN_TIMES = ("head_read_at", "head_seen_at", "head_confirmed_at", "head_moved_at")
"""The times that say when a read named the head the row keeps, without naming it."""


@pytest.mark.parametrize("by", ["previous hub", "registration", "session's read", "hub's read"])
@pytest.mark.parametrize("time", OWN_TIMES)
def test_every_time_of_a_head_goes_with_it_and_still_orders_the_reads(ops: Ops, time: str, by: str) -> None:
    """Whoever writes the new head, in the same write: only what that write itself read is left, no read older than the
    lost time moves the row back, and a later one does."""
    _task, session = created(ops, read=False)
    at = ops.hub.clock() + timedelta(seconds=GRACE_S)
    ops.desk.execute(f"UPDATE hub.pull_record_pull SET {time} = %s", at)
    ops.hub.clock.advance(GRACE_S + 1)
    now = ops.hub.clock()
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    if by == "previous hub":
        previous(ops, session, NEWER, at - timedelta(seconds=GRACE_S - 1))
    elif by == "registration":
        assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    elif by == "session's read":
        with ops.hub.pool.connection() as connection, connection.transaction():
            assert outside.seen(connection, pull, NEWER, began=now)
    else:
        observes(ops, NEWER, statement=outside_read.WRITE)
    [(head, *times)] = ops.desk.rows(f"SELECT head_sha, {', '.join(OWN_TIMES)} FROM hub.pull_record_pull")
    assert head == NEWER
    kept = {"session's read": {"head_seen_at"}, "hub's read": {"head_read_at", "head_moved_at"}}.get(by, set())
    assert dict(zip(OWN_TIMES, times, strict=True)) == {name: now if name in kept else None for name in OWN_TIMES}
    with ops.hub.pool.connection() as connection, connection.transaction():
        held = outside.held(connection, UUID(str(ops.desk.org)), REPO, 544)
    assert held is not None
    assert held.newest >= at
    assert not held.moves(at)
    assert held.moves(now + timedelta(seconds=GRACE_S))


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
    assert ops.desk.rows("SELECT head_sha, run, blockers FROM hub.pull_record") == [(NEWER, 1, 0)]
