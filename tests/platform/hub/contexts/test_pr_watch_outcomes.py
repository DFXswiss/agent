"""U-HUB-contexts (ADR-608, amendment of 2026-12-12, point 6): the outcome of a link a device's `github.merge_base` made
is settled from the conflict watch, and its task is booked completed (`agent_hub.tasks.completion.settle_watched`, the
job `contexts.pr_watch_outcomes`).

Red on the old state: such a link (`involvement.register` -> `store.new_link`) got an outcome only from
`POST /v1/device/pr-outcomes`, which a device sends only for the links of its own `github.create_pull_request` - so
after the merge its task stayed "waiting for the merge" (`needs_decision/merge`) and was never booked completed.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import jobs
from agent_hub.db.pool import transaction
from agent_hub.operations import limits
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import OTHER, TAG, done, involve
from tests.platform.hub.contexts.test_pr_outcomes import idle, task_row
from tests.platform.hub.contexts.test_pr_watch import checkpoints_wg, item, report, watched
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

AT = "2026-12-12T10:00:00.000Z"


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def context_of(checkpoints: Checkpoints) -> Any:
    """What the jobs of `agent_hub.contexts.jobs` read of the hub's context; the switches are the test hub's own
    (`pulls_done` binds `task_todos` from them)."""
    hub = checkpoints.outbox.hub
    config = SimpleNamespace(device_online_seconds=120, features=hub.config.features)
    return SimpleNamespace(pool=hub.pool, clock=hub.clock, config=config)


def merge_base_link(ops: Ops) -> tuple[str, str]:
    """A task whose session ran `github.merge_base` on a pull request nothing linked: the row links it (point 6)."""
    checkpoints_wg[0] = str(ops.scene.wg)
    task, session = ops.session()
    operation = done(ops, session, "github.merge_base")
    assert involve(ops, session, operation, "resolved_conflicts") == (200, {"replayed": False})
    return task, session


def outcome(ops: Ops) -> tuple[Any, ...]:
    [found] = ops.desk.rows("SELECT outcome, outcome_at FROM hub.pr_link WHERE tag = %s", TAG)
    return tuple(found)


def outcomes(ops: Ops) -> list[tuple[Any, ...]]:
    return [(row[0], row[2], row[3]) for row in audit_rows(ops.desk, "pr.outcome")]


def checked_at(ops: Ops) -> Any:
    [(found,)] = ops.desk.rows("SELECT checked_at FROM hub.pr_link_watch WHERE tag = %s", TAG)
    return found


def test_a_merge_base_link_is_booked_merged_and_its_task_completed(
    checkpoints: Checkpoints, ops: Ops, caplog: pytest.LogCaptureFixture
) -> None:
    """merge_base -> link -> merged -> task completed: the watch's `merged` becomes the link's outcome (at the hub's
    time of that read, audited with the hub as actor) and the rule of `POST /v1/device/pr-outcomes` books the idle
    task."""
    caplog.set_level("INFO", logger="agent_hub.contexts")
    job = jobs.JOBS[2]
    assert (job.name, job.interval_seconds, job.run) == ("contexts.pr_watch_outcomes", 60.0, jobs.pr_watch_outcomes)
    context = context_of(checkpoints)
    task, session = merge_base_link(ops)
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [TAG]
    assert report(checkpoints, item(tag=TAG))[0] == 200
    idle(checkpoints, task, session)
    assert jobs.pr_watch_outcomes(context) == 0  # a conflict is no outcome
    assert task_row(checkpoints, task)["state"] == "idle"
    assert report(checkpoints, item("merged", tag=TAG))[0] == 200
    read = checked_at(ops)
    assert jobs.pr_watch_outcomes(context) == 1
    assert outcome(ops) == ("merged", read)
    assert outcomes(ops) == [("hub", TAG, {"epoch": 1, "outcome": "merged"})]
    found = task_row(checkpoints, task)
    assert (found["state"], found["status"], found["completed_by"]) == ("closed", "completed", "system")
    [close] = audit_rows(ops.desk, "task.close")
    assert (close[0], close[3]["reason"], close[3]["tag"], close[3]["outcome"]) == ("hub", "pulls_done", TAG, "merged")
    assert caplog.messages == ["contexts.pr_watch_outcomes booked=1"]
    assert jobs.pr_watch_outcomes(context) == 0  # booked once
    assert watched(checkpoints)["items"] == []


def test_a_closed_merge_base_link_opens_again_when_the_watch_reads_it(checkpoints: Checkpoints, ops: Ops) -> None:
    """A pull request may be reopened: a link the hub booked `closed` stays assigned while its task is open, and a later
    read `clean` or `conflict` makes it open again (`open`), as a device's `open` would; a working task stays open."""
    context = context_of(checkpoints)
    task, _session = merge_base_link(ops)
    assert report(checkpoints, item("closed", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1
    assert outcome(ops) == ("closed", checked_at(ops))
    assert task_row(checkpoints, task)["state"] == "working"  # the agent works: the rule waits
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [TAG]  # watched while it may reopen
    assert report(checkpoints, item("closed", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 0  # the same outcome again
    assert report(checkpoints, item("clean", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1
    assert outcome(ops) == (None, None)
    assert report(checkpoints, item(tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 0  # open stays open
    assert report(checkpoints, item("closed", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1
    assert [row[2]["outcome"] for row in outcomes(ops)] == ["closed", "open", "closed"]


def test_an_outcome_newer_than_the_watchs_read_wins(checkpoints: Checkpoints, ops: Ops) -> None:
    """An outcome recorded at or after the watch's read (here a device's `open` through `POST /v1/device/pr-outcomes`)
    is newer than that read: the job leaves it until the watch reads the pull request again."""
    context = context_of(checkpoints)
    task, session = merge_base_link(ops)
    assert report(checkpoints, item("closed", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1
    checkpoints.outbox.hub.clock.advance(1)
    reported = {"items": [{"session_id": session, "epoch": 1, "tag": TAG, "outcome": "open", "at": AT}]}
    assert error(checkpoints.client().post("/v1/device/pr-outcomes", json=reported))[0] == 200
    assert outcome(ops) == (None, None)
    assert jobs.pr_watch_outcomes(context) == 0  # the kept `closed` is older than the device's `open`
    assert report(checkpoints, item("closed", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1
    del task


def test_a_merge_base_link_is_no_fix_of_an_obligation(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review 1 of #1442: a link no device reports carries the hub's time of the watch's read for good, which says
    nothing of when GitHub merged it, so it never fixes an obligation of its task (ADR-1153, `obligations._FIX`), also
    when the watch read it after the Review 2 defect was seen."""
    context = context_of(checkpoints)
    checkpoints_wg[0] = str(ops.scene.wg)
    _task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created") == (200, {"replayed": False})
    resolved = done(ops, session, "github.merge_base")
    assert involve(ops, session, resolved, "resolved_conflicts", tag=OTHER) == (200, {"replayed": False})
    defects = {"session_id": session, "epoch": 1, "tag": TAG, "outcome": "merged", "at": AT}
    defects["reviews"] = {"review1": "ok", "review2": "defects"}
    answer = error(checkpoints.client().post("/v1/device/pr-outcomes", json={"items": [defects]}))
    assert (answer[0], answer[1]["items"][0]["obligation"]["state"]) == (200, "fix")
    checkpoints.outbox.hub.clock.advance(1)
    assert report(checkpoints, item("merged", tag=OTHER))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1  # booked after the defect was seen, at the hub's time of the read
    checkpoints.outbox.hub.clock.advance(1)
    answer = error(checkpoints.client().post("/v1/device/pr-outcomes", json={"items": [defects]}))
    assert (answer[0], answer[1]["items"][0]["obligation"]["state"]) == (200, "fix")
    assert ops.desk.rows("SELECT kind FROM hub.merge_obligation_step WHERE kind IN ('fixed', 'met')") == []


def test_a_link_its_device_has_not_reported_is_booked_and_waits_for_its_facts(
    checkpoints: Checkpoints, ops: Ops
) -> None:
    """A link whose session also created (or adopted) the pull request is its device's (`POST /v1/device/pr-outcomes`),
    but the watch's `merged` is booked while that device has not reported it (HOT-53, 2026-12-16): the merge then waits
    for the device's review facts (ADR-1153), the first, unread row of which the hub keeps; a closed task's link changes
    no more; a link that no longer needs a booking when its task is locked is left alone (`settle_watched` answers
    None)."""
    context = context_of(checkpoints)
    checkpoints_wg[0] = str(ops.scene.wg)
    task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created") == (200, {"replayed": False})
    merged = done(ops, session, "github.merge_base")
    assert involve(ops, session, merged, "resolved_conflicts") == (200, {"replayed": False})
    assert report(checkpoints, item("merged", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1
    assert outcome(ops) == ("merged", checked_at(ops))
    facts = "SELECT seq, review1, review2 FROM hub.merge_review WHERE tag = %s"
    assert ops.desk.rows(facts, TAG) == [(1, None, None)]
    assert jobs.pr_watch_outcomes(context) == 0  # booked once
    del task
    # a merge_base link whose task a person closed after the watch read it merged
    second, other = ops.session()
    operation = done(ops, other, "github.merge_base")
    assert involve(ops, other, operation, "resolved_conflicts", tag=OTHER) == (200, {"replayed": False})
    assert report(checkpoints, item("merged", tag=OTHER))[0] == 200
    hub = checkpoints.outbox.hub
    with transaction(hub.pool) as connection:
        assert completion.watched_outcomes(connection) == [(UUID(ops.scene.wg), 1, OTHER, UUID(second))]
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{second}/close", json={})
    assert closed.status_code == 200, closed.text
    assert jobs.pr_watch_outcomes(context) == 0
    with transaction(hub.pool) as connection:  # listed before the close, locked after it: nothing to book
        link = (UUID(ops.scene.wg), 1, OTHER, UUID(second))
        assert completion.settle_watched(connection, link, hub.clock(), Effects()) is None
    assert ops.desk.rows("SELECT outcome FROM hub.pr_link WHERE tag = %s", OTHER) == [(None,)]
