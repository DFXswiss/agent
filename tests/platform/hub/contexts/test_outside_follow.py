"""U-HUB-follow: the holds outside the core repositories follow their links and persons by events alone
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories"; `agent_hub.records.outside_follow`
and its job in `agent_hub.records.outside_merge`) on a real PostgreSQL, the findings of Review 2 of #4956:

- a row another transaction holds while a setting or a role changes is no lost event: the writer wakes the job, and the
  job looks again within a second until the row is free, never at its timer;
- what only the timed pass corrects is logged, and nothing else is;
- the hold of a pull request of no admin ends with the role of its person, without a build;
- a hold no judgement of who can merge it is kept of is judged again from the facts of its row;
- a head without any check is held right after the review record that finished it (Review 2 of #5207), and that hold
  ends with the first check a delivery names, a start of the light checks or a merge blocker (the reviews of #5294)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.automerge import hubfacts
from agent_hub.db.pool import transaction
from agent_hub.jobs import wakes
from agent_hub.merging import requests
from agent_hub.operations import limits
from agent_hub.pulls import frames as pull_frames
from agent_hub.pulls import handoff
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.records import outside_checks, outside_follow, outside_hold, outside_merge
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_merge_outside_hub import (
    ON,
    READ,
    asked,
    build,
    built,
    created_link,
    frames_sent,
    guardless,
    holds_audited,
    marks,
    merged,
    ready,
    set_to,
    shown,
)
from tests.platform.hub.contexts.test_ready_outside_hub import NUMBER, Installation, by_admin, context, kept, read
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, overview
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "frames_sent"]  # the fixtures of the modules they come from

FOUND = "found by the timed pass"
IN_DOUBT = "a wake came right after it"


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Iterator[Ops]:
    limits.configure()
    yield Ops(checkpoints.outbox, fleet)
    limits.configure()


@pytest.fixture(autouse=True)
def core(ops: Ops, core_org: CoreOrg) -> None:
    core_org(ops.scene.org)


@pytest.fixture
def retried(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The seconds after which the job asked for its next pass."""
    asked_for: list[float] = []

    def next_pass(name: str, seconds: float) -> None:
        assert name == outside_hold.FOLLOW_JOB
        asked_for.append(seconds)

    monkeypatch.setattr(outside_merge, "next_pass", next_pass)
    return asked_for


@dataclass
class Follower:
    """The job `records.outside_follow`: a call is one pass of it."""

    ops: Ops
    retried: list[float]
    caplog: pytest.LogCaptureFixture
    now: float = 1000.0
    """The clock of the process (`monotonic`): it stands still between two passes unless a test moves it."""

    def __call__(self) -> int:
        return outside_merge.follow(context(self.ops, ON))

    def named(self) -> list[logging.LogRecord]:
        """The lines so far that name a row only a timed pass found, of a lost event or in doubt."""
        return [record for record in self.caplog.records if FOUND in record.getMessage()]

    def too_late(self) -> None:
        """Let the time pass in which the wake of a row found before may still come."""
        self.now += outside_merge.WAKE_SECONDS + 0.1

    def lost(self) -> list[logging.LogRecord]:
        """`named` once no such wake comes any more, so also of the rows that still waited for their judgement."""
        self.too_late()
        outside_merge._lost(self.now, None)
        return self.named()


@pytest.fixture
def new_process(
    ops: Ops, retried: list[float], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Follower:
    """The job of a process that ran no pass yet."""
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Installation(ops.desk.org))
    monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())
    monkeypatch.setattr(outside_checks, "TOLD", outside_checks.Told())
    monkeypatch.setattr(outside_merge, "OWN", outside_checks.Told())
    follower = Follower(ops, retried, caplog)
    monkeypatch.setattr(outside_merge, "monotonic", lambda: follower.now)
    monkeypatch.setattr(outside_hold, "monotonic", lambda: follower.now)
    monkeypatch.setattr(outside_hold, "WOKEN", [])
    return follower


@pytest.fixture
def job(new_process: Follower) -> Follower:
    """The job of a process that ran one pass before."""
    new_process()
    assert new_process.retried == []
    return new_process


@contextmanager
def row_held(ops: Ops) -> Iterator[None]:
    """Another transaction holds the row and changes nothing of it, as a build that waits for its judgement does."""
    with ops.hub.pool.connection() as holder, holder.transaction():
        assert holder.execute("SELECT id FROM hub.pull_record_pull FOR NO KEY UPDATE").fetchall()
        yield


def sets(ops: Ops, setting: str) -> None:
    """A person's request that sets the link of the pull request."""
    wg, epoch, link_tag = created_link(ops)
    path = f"/v1/workgroups/{wg}/pr-links/{epoch}/{link_tag}/auto-merge"
    answer = ops.scene.writer.browser.put(path, json={"setting": setting})
    assert answer.status_code == 200, answer.text


def becomes(ops: Ops, role: str) -> None:
    """An admin's entry that gives the writer, whose task created the pull request, `role`."""
    draft, admin = ops.scene.draft, ops.scene.admin
    draft.add("role", admin, subject=ops.scene.writer.id, role=role)
    answer = draft.post(admin)
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize(
    "case",
    [
        (guardless(wording=False), "inherit", "off", ("pr_text", "hub"), ("pr_text", "person")),
        (guardless(wording=False), "off", "inherit", ("pr_text", "person"), ("pr_text", "hub")),
        (guardless(), "off", "inherit", ("opt_out", "person"), None),
    ],
    ids=["off", "inherit", "end"],
)
def test_a_setting_reaches_a_row_another_transaction_held(
    ops: Ops, job: Follower, frames_sent: list[str], case: tuple[Any, str, str, Any, Any]
) -> None:
    """Review 2 of #4956, its first merge blocker: the statements pass over such a row, and the writer woke nobody
    because nothing had moved, so the page named the wrong one until the timed pass."""
    facts, first, then, before, after = case
    ready(ops, facts)
    set_to(ops, created_link(ops), first)
    merged(ops)
    job()
    assert shown(ops) == before
    frames_sent.clear()
    with row_held(ops):
        woken = wakes(outside_hold.FOLLOW_JOB)
        sets(ops, then)
        assert wakes(outside_hold.FOLLOW_JOB) > woken
        for _try in range(len(outside_merge.RETRIES) + 1):
            job()
        assert (shown(ops), frames_sent) == (before, [])
    assert job.retried == [*outside_merge.RETRIES, outside_merge.RETRIES[-1]]
    job()
    assert (shown(ops), frames_sent) == (after, [str(ops.desk.org)])
    assert len(job.retried) == len(outside_merge.RETRIES) + 1  # nothing is left
    job()
    assert job.lost() == []


def test_a_role_reaches_a_row_another_transaction_held(ops: Ops, job: Follower, frames_sent: list[str]) -> None:
    kept(ops, admin=False)
    read(ops, READ)
    built(ops, guardless(wording=False))
    merged(ops)
    job()
    frames_sent.clear()
    with row_held(ops):
        becomes(ops, "admin")
        job()
        assert (shown(ops), job.retried) == (("pr_text", "person"), [outside_merge.RETRIES[0]])
    job()
    assert (shown(ops), frames_sent) == (("pr_text", "hub"), [str(ops.desk.org)])
    job()
    assert job.lost() == []


def test_the_pass_after_a_retry_begins_with_the_shortest_wait_again(ops: Ops, job: Follower) -> None:
    ready(ops, guardless(wording=False))
    merged(ops)
    for setting in ("off", "inherit"):
        with row_held(ops):
            sets(ops, setting)
            job()
        job()
    assert job.retried == [outside_merge.RETRIES[0]] * 2


@pytest.mark.parametrize("hold", ["pr_text", "opt_out"])
def test_what_only_the_timed_pass_corrects_is_logged_once(ops: Ops, job: Follower, hold: str) -> None:
    """Review 2 of #4956, its second merge blocker: such a correction was made in silence, so a lost event could not be
    found. It is judged by the first pass after `WAKE_SECONDS`, since a change may commit right before its wake."""
    ready(ops, guardless(wording=hold != "pr_text"))
    set_to(ops, created_link(ops), "inherit" if hold == "pr_text" else "off")
    merged(ops)
    job()
    job()
    set_to(ops, created_link(ops), "off" if hold == "pr_text" else "inherit")  # nobody is woken
    job()
    assert shown(ops) == (("pr_text", "person") if hold == "pr_text" else None)
    job()
    assert job.named() == []
    job.too_late()
    job()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    [line] = job.named()
    assert (line.levelno, line.getMessage()) == (logging.WARNING, outside_merge.LOST % row)
    job()
    assert len(job.lost()) == 1


def test_a_correction_after_its_wake_is_no_lost_event(ops: Ops, job: Follower) -> None:
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    set_to(ops, created_link(ops), "off")
    outside_hold.wake()
    for _pass in range(3):
        job()
    assert shown(ops) == ("pr_text", "person")
    assert job.lost() == []


def test_a_wake_right_after_the_timed_pass_leaves_its_correction_in_doubt(ops: Ops, job: Follower) -> None:
    """The change had committed right before the pass and its wake follows: it is named once, but not as lost."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    set_to(ops, created_link(ops), "off")
    job()
    outside_hold.wake()
    for _pass in range(2):
        job()
    [line] = job.lost()
    assert (line.levelno, IN_DOUBT in line.getMessage()) == (logging.WARNING, True)


def test_a_wake_of_another_row_right_after_the_timed_pass_hides_no_lost_event(ops: Ops, job: Follower) -> None:
    """Review 2 of #4999: two unrelated rows within `WAKE_SECONDS`. The event of the first one is lost, and the wake of
    the second one dropped it in silence."""
    ready(ops, guardless(wording=False))
    merged(ops)
    [(lost,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull SELECT (jsonb_populate_record(p, jsonb_build_object("
        "'id', gen_random_uuid(), 'number', p.number + 1))).* FROM hub.pull_record_pull p"
    )
    job()
    job()
    settled = "SELECT id, by_person FROM hub.pull_record_pull ORDER BY id"
    before = ops.desk.rows(settled)
    unsettle = "UPDATE hub.pull_record_pull SET by_person = NOT by_person WHERE (id = %s) = %s"
    ops.desk.execute(unsettle, lost, True)  # nobody is woken
    job()
    ops.desk.execute(unsettle, lost, False)
    outside_hold.wake()
    for _pass in range(2):
        job()
    assert ops.desk.rows(settled) == before  # both rows follow again
    assert [line.getMessage() for line in job.lost()] == [outside_merge.IN_DOUBT % lost]


def test_a_later_wake_of_another_change_hides_no_lost_event(ops: Ops, job: Follower) -> None:
    """Review 1 of #4999: any wake before the next pass dropped the corrected rows, so a hub with other changes never
    named a lost event."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    set_to(ops, created_link(ops), "off")  # nobody is woken
    job()
    assert shown(ops) == ("pr_text", "person")
    job.too_late()
    outside_hold.wake()
    job()
    [line] = job.named()
    assert IN_DOUBT not in line.getMessage()


UNSETTLE = "UPDATE hub.pull_record_pull SET by_person = NOT by_person WHERE id = %s"
"""A change of who can merge the row that nobody announces."""


@contextmanager
def one_held(ops: Ops, row: UUID) -> Iterator[None]:
    """`row_held` for one row of several."""
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.pull_record_pull WHERE id = %s FOR NO KEY UPDATE", (row,))
        yield


def test_a_retry_for_a_locked_row_judges_no_other_row_before_its_wake_can_come(ops: Ops, job: Follower) -> None:
    """Review 1 of #5711: the retry counts as a timed pass, and the next one judged what it had corrected a moment
    later, so a wake still on its way made no doubt any more."""
    ready(ops, guardless(wording=False))
    merged(ops)
    copies(ops, 1)
    job()
    job()
    [(held,), (changed,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull ORDER BY id")
    ops.desk.execute(UNSETTLE, held)
    outside_hold.wake()
    with one_held(ops, held):
        job()
        ops.desk.execute(UNSETTLE, changed)  # its wake is still on its way
        for wait in outside_merge.RETRIES[:2]:
            job.now += wait
            job()
        assert job.named() == []
        outside_hold.wake()
        job()
        assert [line.getMessage() for line in job.named()] == [outside_merge.IN_DOUBT % changed]
    job()
    assert len(job.lost()) == 1


def test_a_restart_before_the_judgement_keeps_each_find(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5735: the timed pass corrects a row, a retry 0.1 seconds later judges it not yet, and the hub
    restarts. The new process cannot find the corrected row again, so its line stands in the log before."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row, before)] = ops.desk.rows("SELECT id, by_person FROM hub.pull_record_pull")
    ops.desk.execute(UNSETTLE, row)  # nobody is woken

    def seen() -> list[tuple[int, str]]:
        """The lines that name the row, also those of its judgement."""
        return [(line.levelno, line.getMessage()) for line in job.caplog.records if str(row) in line.getMessage()]

    job()
    assert ops.desk.rows("SELECT by_person FROM hub.pull_record_pull") == [(before,)]
    assert seen() == [(logging.WARNING, outside_merge.SEEN % row)]
    job.now += outside_merge.RETRIES[0]
    job()
    monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())  # the restart
    for _pass in range(2):
        job.too_late()
        job()
    assert seen() == [(logging.WARNING, outside_merge.SEEN % row)]


def test_two_lost_events_of_one_row_right_after_each_other_are_both_named(ops: Ops, job: Follower) -> None:
    """Review 2 of #5735: the row was kept once, so the second correction within `WAKE_SECONDS` was never logged."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    for wait in outside_merge.RETRIES[:2]:
        ops.desk.execute(UNSETTLE, row)  # nobody is woken
        job.now += wait
        job()
    assert job.named() == []
    assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % row] * 2


def test_two_lost_events_of_one_row_within_one_pass_are_both_named(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5735: a full batch is followed by another one, and a row may change again between the two."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row, before)] = ops.desk.rows("SELECT id, by_person FROM hub.pull_record_pull")
    ops.desk.execute(UNSETTLE, row)  # nobody is woken
    follow = outside_follow.follow
    batches: list[int] = []

    def batch(connection: Any, org: UUID | None) -> list[UUID]:
        if len(batches) == 1:
            ops.desk.execute(UNSETTLE, row)  # the batch before has committed; nobody is woken
        found = follow(connection, org)
        batches.append(len(found))
        return found

    with monkeypatch.context() as patch:
        patch.setattr(outside_follow, "FOLLOW_ROWS", 1)  # one row fills a batch
        patch.setattr(outside_follow, "follow", batch)
        job()
    assert batches == [1, 1, 0]
    assert ops.desk.rows("SELECT by_person FROM hub.pull_record_pull") == [(before,)]
    assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % row] * 2


@pytest.mark.parametrize("restarted", [False, True], ids=["retry", "restart"])
@pytest.mark.parametrize("fails", ["before its write", "at its commit"])
def test_a_failure_in_a_later_batch_loses_no_find_and_names_none_twice(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch, fails: str, restarted: bool
) -> None:
    """Review 2 of #5735: the finds were logged once every batch was through, so a batch that failed, or the end of the
    process between two, lost those the batches before had written."""
    ready(ops, guardless(wording=False))
    merged(ops)
    copies(ops, 1)
    job()
    job()
    settled = "SELECT id, by_person FROM hub.pull_record_pull ORDER BY id"
    before = ops.desk.rows(settled)
    first, second = (row for row, _by in before)
    for row in (first, second):
        ops.desk.execute(UNSETTLE, row)  # nobody is woken
    follow, moved = outside_follow.follow, outside_hold.moved
    batches: list[int] = []

    def batch(connection: Any, org: UUID | None) -> list[UUID]:
        batches.append(1)
        if len(batches) == 2 and fails == "before its write":
            raise RuntimeError("the second batch fails")
        return follow(connection, org)

    def commit(connection: Any) -> list[UUID]:
        if len(batches) == 2:
            raise RuntimeError("the second batch fails")
        return moved(connection)

    def seen() -> list[str]:
        return [line.getMessage() for line in job.caplog.records if "behind without a wake" in line.getMessage()]

    limit = f"LIMIT {outside_follow.FOLLOW_ROWS}"
    assert limit in outside_follow.FOLLOW
    with monkeypatch.context() as patch:
        patch.setattr(outside_follow, "FOLLOW_ROWS", 1)  # one row fills a batch
        patch.setattr(outside_follow, "FOLLOW", outside_follow.FOLLOW.replace(limit, "LIMIT 1"))
        patch.setattr(outside_follow, "follow", batch)
        patch.setattr(outside_hold, "moved", commit)
        with pytest.raises(RuntimeError, match="the second batch fails"):
            job()
    named = [first] if fails == "before its write" else [first, second]
    assert seen() == [outside_merge.SEEN % row for row in named]
    if restarted:
        monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())
    job()
    assert ops.desk.rows(settled) == before
    found = named if restarted else [first, second]  # the first pass of a process names nothing
    assert seen() == [outside_merge.SEEN % row for row in found]
    lost = [] if restarted else [outside_merge.LOST % row for row in (first, second)]
    assert sorted(line.getMessage() for line in job.lost()) == lost
    job()
    assert len(job.lost()) == len(lost)


@pytest.mark.parametrize("refused", [True, False], ids=["another hold stays", "no hold stays"])
def test_one_lost_event_that_ends_a_hold_and_changes_who_merges_is_named_once(
    ops: Ops, job: Follower, refused: bool
) -> None:
    """Reviews of #5735: the end of the `off` ends `held:opt_out`, and where the refused light checks still hold the
    pull request, it also gives their hold back to the hub in the same transaction."""
    ready(ops, guardless())
    set_to(ops, created_link(ops), "off")
    merged(ops)
    if refused:
        ops.desk.execute(
            "UPDATE hub.pull_record_pull SET light_head = head_sha, light_at = %s, refused_by = 'hub',"
            " light_outcome = 'refused:github_403', facts = facts || '{\"checks\": \"failure\"}'",
            ops.hub.clock(),
        )
    job()
    job()
    assert shown(ops) == ("light_refused" if refused else "opt_out", "person")
    set_to(ops, created_link(ops), "inherit")  # nobody is woken
    job()
    assert shown(ops) == (("light_refused", "hub") if refused else None)
    [(row, failure)] = ops.desk.rows("SELECT id, merge_failure FROM hub.pull_record_pull")
    assert failure is None
    assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % row]


def both_wrong(ops: Ops, job: Follower) -> None:
    """Two rows whose `off` has ended, each still held for it and, for its refused light checks, left to a person."""
    ready(ops, guardless())
    set_to(ops, created_link(ops), "off")
    merged(ops)
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET light_head = head_sha, light_at = %s, refused_by = 'hub',"
        " light_outcome = 'refused:github_403', facts = facts || '{\"checks\": \"failure\"}'",
        ops.hub.clock(),
    )
    job()
    set_to(ops, created_link(ops), "inherit")
    copies(ops, 1)
    wg, epoch, link_tag = created_link(ops)
    # the other pull request has a link of its own, created by the same admin's task and named as it
    own = {"pr_link": "", "pr_link_pull": ", 'number', t.number + 1", "pr_involvement": ", 'id', gen_random_uuid()"}
    for table, more in own.items():
        ops.desk.execute(
            f"INSERT INTO hub.{table} SELECT (jsonb_populate_record(t, jsonb_build_object('tag', %s::text{more}))).*"
            f" FROM hub.{table} t WHERE t.wg_id = %s AND t.epoch = %s AND t.tag = %s",
            "B" * 42 + "A",
            wg,
            epoch,
            link_tag,
        )


@pytest.mark.parametrize("full", ["neither", "the rows that follow", "the holds that end"])
def test_one_announced_event_of_a_row_is_written_in_one_transaction(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch, full: str
) -> None:
    """Reviews of #5784: the end of an `off` ends the hold of a row and changes who can merge it. Where the limit of one
    of the two left the row to the next transaction, that one was named as a lost event although its wake had come."""
    both_wrong(ops, job)
    rows = "SELECT merge_failure, by_person FROM hub.pull_record_pull ORDER BY id"
    assert ops.desk.rows(rows) == [("held:opt_out", True)] * 2
    if full == "the rows that follow":  # the lower row takes the one place of `FOLLOW`
        ops.desk.execute(
            "UPDATE hub.pull_record_pull SET merge_failure = NULL WHERE id = (SELECT min(id::text)::uuid"
            " FROM hub.pull_record_pull)"
        )
    with row_held(ops):
        outside_hold.wake()
        job()
    with monkeypatch.context() as patch:
        if full == "the rows that follow":
            patch.setattr(outside_follow, "FOLLOW_ROWS", 1)
            patch.setattr(outside_follow, "FOLLOW", outside_follow.FOLLOW.replace("LIMIT 50", "LIMIT 1"))
        if full == "the holds that end":
            patch.setattr(requests, "RELEASE_ROWS", 1)
            patch.setattr(requests, "RELEASE", requests.RELEASE.replace("LIMIT 50", "LIMIT 1"))
        job()
    assert ops.desk.rows(rows) == [(None, False)] * 2
    assert job.lost() == []


def test_a_change_after_a_commit_whose_frames_failed_is_named_as_well(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5784: an error of the frames counted as one of the transaction, so the row it had written was
    excused once more and its next lost event was corrected in silence."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row, before)] = ops.desk.rows("SELECT id, by_person FROM hub.pull_record_pull")
    ops.desk.execute(UNSETTLE, row)  # nobody is woken
    with monkeypatch.context() as patch:
        patch.setattr(pull_frames, "send", no_frames)
        with pytest.raises(RuntimeError, match="the frames fail"):
            job()
    assert ops.desk.rows("SELECT by_person FROM hub.pull_record_pull") == [(before,)]
    ops.desk.execute(UNSETTLE, row)  # nobody is woken
    job()
    assert ops.desk.rows("SELECT by_person FROM hub.pull_record_pull") == [(before,)]
    assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % row] * 2


def no_frames(orgs: list[UUID]) -> None:
    if orgs:
        raise RuntimeError("the frames fail")


def test_a_finished_head_whose_frames_failed_is_written_and_named_once(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    finishes(ops, session)
    outside_hold.WOKEN.clear()  # as if the record had woken nobody
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with monkeypatch.context() as patch:
        patch.setattr(pull_frames, "send", no_frames)
        job()
    assert (shown(ops), job.retried) == (("no_checks", "hub"), [])
    job()
    assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % row]


@pytest.mark.parametrize("locked", [True, False], ids=["a timed pass", "a pass its wake began"])
def test_what_excuses_a_row_outlives_a_pass_that_fails(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch, locked: bool
) -> None:
    """Review 1 of #5784: the wake of the row came, and the pass that was to write it fails as a whole. Only its next
    change, which nobody announced, is a lost event."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row, before)] = ops.desk.rows("SELECT id, by_person FROM hub.pull_record_pull")
    ops.desk.execute(UNSETTLE, row)
    outside_hold.wake()
    if locked:  # the pass its wake began leaves the row to the timed one, which fails
        with row_held(ops):
            job()

    def broken(*_named: Any) -> None:
        raise RuntimeError("the pass fails")

    with monkeypatch.context() as patch:
        patch.setattr(outside_follow, "follow", broken)
        with pytest.raises(RuntimeError, match="the pass fails"):
            job()
    job()
    assert ops.desk.rows("SELECT by_person FROM hub.pull_record_pull") == [(before,)]
    assert job.lost() == []
    ops.desk.execute(UNSETTLE, row)  # nobody is woken
    job()
    assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % row]


def test_a_wake_noted_in_time_counts_before_it_reaches_the_job(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5735: the writer paused between the time of its wake and the wake itself, and a pass after the two
    seconds named the event as lost."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    ops.desk.execute(UNSETTLE, row)
    job()
    with monkeypatch.context() as patch:
        patch.setattr(outside_hold, "wake_job", lambda _name: False)  # not there yet
        outside_hold.wake()
    job.too_late()
    job()
    assert [line.getMessage() for line in job.named()] == [outside_merge.IN_DOUBT % row]


def test_a_wake_while_a_pass_runs_counts_from_its_own_time(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5735: the wake came in time, but the pass that ran meanwhile ended too late for the next one."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    ops.desk.execute(UNSETTLE, row)
    job()
    job.now += outside_merge.WAKE_SECONDS - 0.5
    judge = outside_merge.judge_again

    def slow(pool: Any, org: UUID) -> int:
        outside_hold.wake()
        job.now += 1.0
        outside_hold.wake()  # a later one does not take its place
        return judge(pool, org)

    with monkeypatch.context() as patch:
        patch.setattr(outside_merge, "judge_again", slow)
        job()
    assert job.named() == []
    job()
    assert [line.getMessage() for line in job.named()] == [outside_merge.IN_DOUBT % row]


@pytest.mark.parametrize("unwritten", ["locked", "failed", "failed at its commit"])
def test_a_finished_head_only_a_timed_pass_finds_is_named_while_it_is_unwritten(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch, unwritten: str
) -> None:
    """Review 1 of #5735: a record nobody announced, whose hold the pass cannot write, also where that shows only once
    the row was named (Review 1 of #5784)."""
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    finishes(ops, session)
    outside_hold.WOKEN.clear()  # as if the record had woken nobody
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")

    def broken(*_named: Any) -> None:
        raise RuntimeError("the write of this row fails")

    moved = outside_hold.moved

    def no_commit(connection: Any) -> list[UUID]:
        if connection.execute("SELECT hold FROM hub.pull_record_pull").fetchone() == ("held:no_checks",):
            raise RuntimeError("the commit of this row fails")
        return moved(connection)

    def passes() -> None:
        job()
        job.too_late()
        job()
        assert [line.getMessage() for line in job.named()] == [outside_merge.LOST % row]
        assert shown(ops) is None

    if unwritten == "locked":
        with row_held(ops):
            passes()
    else:
        with monkeypatch.context() as patch:
            if unwritten == "failed":
                patch.setattr(outside_merge, "_hold", broken)
            else:
                patch.setattr(outside_hold, "moved", no_commit)
            passes()
    job()
    assert shown(ops) == ("no_checks", "hub")
    assert len(job.lost()) == 1


@pytest.mark.parametrize("woken", [False, True], ids=["no wake", "a later wake of another change"])
def test_a_locked_row_only_the_timed_pass_finds_is_a_lost_event(ops: Ops, job: Follower, woken: bool) -> None:
    """Review 1 of #5711: a pass that began by a wake excused every row it could not write, also one a timed pass had
    found locked before without any wake."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    [(row, before)] = ops.desk.rows("SELECT id, by_person FROM hub.pull_record_pull")
    ops.desk.execute(UNSETTLE, row)  # nobody is woken
    with row_held(ops):
        job()
        job.too_late()
        if woken:
            outside_hold.wake()
        job()
        assert [line.getMessage() for line in job.named()] == [outside_merge.LOST % row]
    for _pass in range(2):
        job()
    assert ops.desk.rows("SELECT by_person FROM hub.pull_record_pull") == [(before,)]
    assert len(job.lost()) == 1


def test_the_first_pass_of_a_process_logs_nothing(ops: Ops, new_process: Follower) -> None:
    """What changed while no process listened is no defect of the event path."""
    ready(ops, guardless(wording=False))
    merged(ops)
    set_to(ops, created_link(ops), "off")
    outside_hold.WOKEN.clear()  # as no wake came since the process began
    for _pass in range(2):
        new_process()
    assert shown(ops) == ("pr_text", "person")
    assert (new_process.lost(), new_process.retried) == ([], [])


UNCHECKED = {**READ, "checks": "none"}
"""The hub's read of a pull request ready for its merge for whose head GitHub names no check."""


def passes_over(ops: Ops, row: UUID) -> None:
    """The reader's look at a row another transaction holds ends while that one goes on, and wakes the job."""
    woken = wakes(outside_hold.FOLLOW_JOB)
    look = threading.Thread(target=outside_merge.unchecked, args=(context(ops, ON), row), daemon=True)
    look.start()
    look.join(10)
    assert not look.is_alive(), "the reader waits for the row"
    assert wakes(outside_hold.FOLLOW_JOB) > woken


def finishes(ops: Ops, session: str) -> None:
    """The Review 2 record that finishes the head."""
    ops.hub.clock.advance(1)
    recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=2, findings=[])).json()
    assert told(recorded) == ACCEPTED


def test_the_record_that_finishes_a_head_without_checks_shows_its_hold_at_once(
    ops: Ops, job: Follower, frames_sent: list[str]
) -> None:
    """Review 2 of #5207 (KONZEPT E-105): only a read of GitHub wrote this hold, so the page named no reason until the
    next one. The record wakes the job, which reads nothing of GitHub."""
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    job()
    assert shown(ops) is None  # its Review 2 is still missing
    frames_sent.clear()
    woken = wakes(outside_hold.FOLLOW_JOB)
    finishes(ops, session)
    assert wakes(outside_hold.FOLLOW_JOB) > woken
    job()
    assert (shown(ops), frames_sent) == (("no_checks", "hub"), [str(ops.desk.org)])
    for _pass in range(2):
        job()
    assert frames_sent == [str(ops.desk.org)]
    assert holds_audited(ops) == [("no_checks", "hub")]
    assert (job.retried, job.lost()) == ([], [])


@pytest.mark.parametrize("facts", [READ, {**READ, "checks": "pending"}, {**UNCHECKED, "draft": True}, None])
def test_a_record_holds_no_head_for_a_check_it_has_or_that_lacks_more(
    ops: Ops, job: Follower, facts: dict[str, Any] | None
) -> None:
    _task, session = kept(ops, review2=False)
    read(ops, facts)
    finishes(ops, session)
    job()
    assert shown(ops) is None


def test_a_finished_head_another_transaction_holds_is_held_right_after_it(ops: Ops, job: Follower) -> None:
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    finishes(ops, session)
    with row_held(ops):
        job()
        outside_merge.unchecked(context(ops, ON), ops.desk.rows("SELECT id FROM hub.pull_record_pull")[0][0])
        assert (shown(ops), job.retried) == (None, [outside_merge.RETRIES[0]])
    job()
    assert shown(ops) == ("no_checks", "hub")
    job()
    assert job.lost() == []


@pytest.mark.parametrize(
    ("change", "after"),
    [
        ({"checks": "pending"}, None),
        ({"checks": "none"}, ("no_checks", "hub")),
        ({"checks": "none", "base_ref": "main"}, ("no_checks", "person")),
    ],
    ids=["ended", "still true", "held anew at another base"],
)
def test_the_end_of_a_hold_reaches_a_row_another_transaction_held(
    ops: Ops, job: Follower, frames_sent: list[str], change: dict[str, str], after: tuple[str, str] | None
) -> None:
    """Review 1 of #5294 (KONZEPT E-105): the read passed over such a row and left the end to the job, which looked for
    a missing hold alone, so the page named `no_checks` until the next read. Now the job finds the end too, and judges
    the row as the other transaction left it; the reader waits for nobody (Review 2 of #5598)."""
    kept(ops)
    read(ops, UNCHECKED)
    job()
    assert shown(ops) == ("no_checks", "hub")
    read(ops, {**UNCHECKED, "checks": "pending"})
    frames_sent.clear()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("UPDATE hub.pull_record_pull SET facts = facts || %s", (Jsonb(change),))
        passes_over(ops, row)
        job()
        assert (shown(ops), job.retried) == (("no_checks", "hub"), [outside_merge.RETRIES[0]])
    job()
    assert shown(ops) == after
    assert frames_sent == ([] if after == ("no_checks", "hub") else [str(ops.desk.org)])
    job()
    assert (job.retried, job.lost()) == ([outside_merge.RETRIES[0]], [])


STARTS = {"light_workflows": [".github/workflows/light.yaml"]}
"""The read names a workflow the hub may start for the light checks."""


@pytest.mark.parametrize(
    ("outcome", "named", "ends"),
    [
        (None, STARTS, True),
        ("claimed", STARTS, True),
        ("done", STARTS, True),
        (None, {"light_workflows": []}, False),
        (None, {**STARTS, "head_ref": None}, False),
        ("no_light_workflows", STARTS, False),
        ("failed", STARTS, False),
    ],
    ids=["asked", "claimed", "sent", "no workflow", "fork", "came to nothing", "failed"],
)
def test_a_start_of_the_light_checks_after_the_read_ends_the_hold_until_the_next_one(
    ops: Ops, job: Follower, outcome: str | None, named: dict[str, Any], ends: bool
) -> None:
    """Review 1 of #5294: `none` of a read before the start named `no_checks` while the checks of the hub ran."""
    kept(ops)
    facts = {**UNCHECKED, **named}
    read(ops, facts)
    job()
    before = shown(ops)
    assert before is not None
    ops.hub.clock.advance(1)
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET light_head = head_sha, light_at = %s, light_outcome = %s, updated_at = %s",
        ops.hub.clock(),
        outcome,
        ops.hub.clock(),
    )
    outside_hold.wake()
    for _pass in range(2):
        job()
        assert shown(ops) == (None if ends else before)
    ops.hub.clock.advance(1)
    read(ops, facts)  # the next read still finds no check
    outside_merge.unchecked(context(ops, ON), ops.desk.rows("SELECT id FROM hub.pull_record_pull")[0][0])
    assert shown(ops) == (None if outcome == "claimed" else before)  # one that is being sent now still starts


def test_a_start_sent_before_the_read_holds_back_no_hold_after_another_change(
    ops: Ops, job: Follower, frames_sent: list[str]
) -> None:
    """Review 2 of #5393: any change of the row after the read made an old start one since that read. So the record that
    finished such a head held nothing, and a standing hold went until the next read."""
    _task, session = kept(ops, review2=False)
    sent = ops.hub.clock()
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET light_head = head_sha, light_at = %s, light_outcome = 'done', updated_at = %s",
        sent,
        sent,
    )
    ops.hub.clock.advance(1)
    read(ops, {**UNCHECKED, **STARTS})
    job()
    finishes(ops, session)
    job()
    assert shown(ops) == ("no_checks", "hub")
    frames_sent.clear()
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock())
    outside_hold.wake()
    job()
    assert (shown(ops), frames_sent) == (("no_checks", "hub"), [])


def test_a_hold_judged_as_a_forks_is_judged_again_once_the_read_tells_the_own_branch(
    ops: Ops, job: Follower, frames_sent: list[str]
) -> None:
    """Review 2 of #5393: a hold from before the hub told such a branch from a fork's stayed with a person for good."""
    kept(ops)
    read(ops, {**UNCHECKED, "head_ref": None})
    job()
    assert shown(ops) == ("no_checks", "person")
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    outside_merge.unchecked(context(ops, ON), row)
    assert shown(ops) == ("no_checks", "person")  # as a fork's
    read(ops, {**UNCHECKED, "head_ref": None, "own_branch": True})
    frames_sent.clear()
    outside_merge.unchecked(context(ops, ON), row)
    assert (shown(ops), frames_sent) == (("no_checks", "hub"), [str(ops.desk.org)])
    outside_merge.unchecked(context(ops, ON), row)
    assert frames_sent == [str(ops.desk.org)]
    assert holds_audited(ops) == [("no_checks", "person")]  # the reason is the same one


def test_the_own_branch_reaches_a_row_another_transaction_held(ops: Ops, job: Follower, frames_sent: list[str]) -> None:
    """Review 2 of #5513 (KONZEPT E-105): the read passed over such a row in silence, so the page named a person until
    another read. Review 2 of #5598: a wait for the row held up every later read. So the job gets its ID and looks again
    until the row is free."""
    kept(ops)
    read(ops, {**UNCHECKED, "head_ref": None})
    job()
    assert shown(ops) == ("no_checks", "person")
    read(ops, {**UNCHECKED, "head_ref": None, "own_branch": True})
    frames_sent.clear()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with row_held(ops):
        passes_over(ops, row)
        for _try in range(2):
            job()
        assert (shown(ops), frames_sent) == (("no_checks", "person"), [])
    assert job.retried == list(outside_merge.RETRIES[:2])
    job()
    assert (shown(ops), frames_sent) == (("no_checks", "hub"), [str(ops.desk.org)])
    for _pass in range(2):
        job()
    assert (len(job.retried), job.lost(), frames_sent) == (2, [], [str(ops.desk.org)])
    assert holds_audited(ops) == [("no_checks", "person")]  # the reason is the same one


def test_a_failed_judgement_of_the_own_branch_in_the_job_is_tried_again(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job keeps the ID of a row until its judgement is written."""
    kept(ops)
    read(ops, {**UNCHECKED, "head_ref": None})
    job()
    read(ops, {**UNCHECKED, "head_ref": None, "own_branch": True})
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with row_held(ops):
        passes_over(ops, row)

    def broken(*_named: Any) -> None:
        raise RuntimeError("the judgement of this row fails")

    with monkeypatch.context() as patch:
        patch.setattr(outside_merge, "merger_at", broken)
        job()
    assert (shown(ops), job.retried) == (("no_checks", "person"), [outside_merge.RETRIES[0]])
    job()
    assert shown(ops) == ("no_checks", "hub")
    job()
    assert job.lost() == []


def test_the_first_failure_after_a_long_lock_is_tried_again_at_once(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5598: the passes that found the row locked used up the tries of its write, so the first failure
    after them waited for the timer."""
    kept(ops)
    read(ops, {**UNCHECKED, "head_ref": None})
    job()
    read(ops, {**UNCHECKED, "head_ref": None, "own_branch": True})
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with row_held(ops):
        passes_over(ops, row)
        for _try in range(len(outside_merge.RETRIES) + 1):
            job()
    job.retried.clear()

    def broken(*_named: Any) -> None:
        raise RuntimeError("the judgement of this row fails")

    with monkeypatch.context() as patch:
        patch.setattr(outside_merge, "merger_at", broken)
        job()
        assert job.retried == [outside_merge.RETRIES[0]]
        with row_held(ops):  # a lock between two failures neither counts as one nor forgets the one before
            job()
        job()
    assert job.retried == [outside_merge.RETRIES[0], outside_merge.RETRIES[0], outside_merge.RETRIES[1]]
    job()
    assert shown(ops) == ("no_checks", "hub")
    job()
    assert (len(job.retried), job.lost()) == (3, [])


def test_the_next_read_judges_an_own_branch_a_stopped_process_left(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5598: the IDs of such rows are in the process alone, so they end with it."""
    kept(ops)
    read(ops, {**UNCHECKED, "head_ref": None})
    job()
    read(ops, {**UNCHECKED, "head_ref": None, "own_branch": True})
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with row_held(ops):
        passes_over(ops, row)
    monkeypatch.setattr(outside_merge, "OWN", outside_checks.Told())
    monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())
    job()
    assert shown(ops) == ("no_checks", "person")
    outside_merge.unchecked(context(ops, ON), row)  # after the next read
    assert shown(ops) == ("no_checks", "hub")


def test_a_row_that_stays_locked_hides_no_lost_event_of_another_row(ops: Ops, job: Follower) -> None:
    """Review 2 of #5598: while one row stayed locked no pass counted as timed, so what was corrected on any other row
    without a wake was never logged."""
    ready(ops, guardless(wording=False))
    merged(ops)
    copies(ops, 1)
    job()
    job()
    settled = "SELECT id, by_person FROM hub.pull_record_pull ORDER BY id"
    before = ops.desk.rows(settled)
    [(held, _), (lost, _)] = before
    ops.desk.execute(UNSETTLE, held)
    outside_hold.wake()
    with one_held(ops, held):
        job()
        ops.desk.execute(UNSETTLE, lost)  # nobody is woken
        for _pass in range(2):
            job()
        assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % lost]
    for _pass in range(2):
        job()
    assert ops.desk.rows(settled) == before
    assert len(job.lost()) == 1  # the wake of the locked row came


def test_the_rows_left_are_read_without_compiling_the_statement(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """#5711: compiling it took ten times as long as running it. No connection of the pool compiles one (#5733)."""
    compiled = "SELECT %(org)s::uuid WHERE pg_catalog.current_setting('jit') = 'on'"
    org = UUID(str(ops.desk.org))
    monkeypatch.setattr(outside_follow, "LEFT", compiled)
    assert outside_follow.still(ops.hub.pool, org) == frozenset()
    with ops.hub.pool.connection() as connection:
        assert connection.execute(compiled, {"org": org}).fetchall() == []


def test_a_merge_blocker_ends_the_hold_also_after_a_read_that_failed(
    ops: Ops, job: Follower, frames_sent: list[str]
) -> None:
    """Review 2 of #5294: such a read empties the facts and keeps the hold, and the job looked for holds by those facts
    alone."""
    kept(ops)
    read(ops, UNCHECKED)
    job()
    read(ops, None)
    assert shown(ops) == ("no_checks", "hub")
    frames_sent.clear()
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 1, updated_at = %s", ops.hub.clock())
    outside_hold.wake()
    job()
    assert (shown(ops), frames_sent) == (None, [str(ops.desk.org)])


def delivered(ops: Ops, event: str, item: dict[str, Any]) -> handoff.Reads:
    """A delivery of GitHub about `REPO` as the relay hands it on: in its transaction, then after the commit."""
    payload = {"repository": {"full_name": REPO, "id": 77}, **item}
    with transaction(ops.hub.pool) as connection:
        reads = handoff.hand_off_safely(connection, event, payload, 1, ops.hub.clock())
    assert isinstance(reads, handoff.Reads)
    handoff.enqueue(reads, DirtyQueue(clock=lambda: 0.0))
    return reads


def run_of(head: str) -> dict[str, Any]:
    at = "2027-01-01T10:00:00Z"
    return {"check_run": {"id": 5, "name": "build", "head_sha": head, "status": "queued", "started_at": at}}


def status_of(head: str) -> dict[str, Any]:
    at = "2027-01-01T10:00:00Z"
    return {"sha": head, "state": "success", "context": "build", "id": 6, "created_at": at, "updated_at": at}


@pytest.fixture
def reached(ops: Ops) -> None:
    """GitHub named `REPO` as reached by the installation of the organization."""
    ops.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos",
        ops.desk.org,
        [REPO.lower()],
        ops.hub.clock(),
    )


@pytest.mark.usefixtures("reached")
@pytest.mark.parametrize(("event", "item"), [("check_run", run_of(HEAD)), ("status", status_of(HEAD))])
def test_the_first_check_a_delivery_names_ends_the_hold_at_once(
    ops: Ops, job: Follower, frames_sent: list[str], event: str, item: dict[str, Any]
) -> None:
    """Review 1 of #5294 (KONZEPT E-105): only a read of GitHub ended it, up to half an hour later. The relay waits for
    no row, and the change makes the row due for the read that names how the checks end."""
    kept(ops)
    read(ops, UNCHECKED)
    job()
    assert shown(ops) == ("no_checks", "hub")
    frames_sent.clear()
    ops.hub.clock.advance(1)
    with row_held(ops):
        woken = wakes(outside_hold.FOLLOW_JOB)
        assert len(delivered(ops, event, item).checked) == 1
        assert wakes(outside_hold.FOLLOW_JOB) > woken
        job()
        assert (shown(ops), job.retried) == (("no_checks", "hub"), [outside_merge.RETRIES[0]])
    job()
    assert (shown(ops), frames_sent) == (None, [str(ops.desk.org)])
    assert ops.desk.rows("SELECT facts ->> 'checks', updated_at > read_at FROM hub.pull_record_pull") == [
        ("pending", True)
    ]
    assert delivered(ops, event, item).checked == ()  # the next check of the head changes nothing here
    for _pass in range(2):
        job()
    assert job.lost() == []


@pytest.mark.usefixtures("reached")
@pytest.mark.parametrize("facts", [None, {**UNCHECKED, "checks": "unknown"}], ids=["a failed read", "unknown checks"])
def test_a_check_a_delivery_names_ends_the_hold_also_after_a_read_that_cannot_tell(
    ops: Ops, job: Follower, frames_sent: list[str], facts: dict[str, Any] | None
) -> None:
    """Review 2 of #5393 (KONZEPT E-105): such a read keeps the hold, and the delivery found no row by its facts, so
    only the next read ended it."""
    kept(ops)
    read(ops, UNCHECKED)
    job()
    read(ops, facts)
    job()
    assert shown(ops) == ("no_checks", "hub")
    frames_sent.clear()
    ops.hub.clock.advance(1)
    assert len(delivered(ops, "check_run", run_of(HEAD)).checked) == 1
    job()
    assert (shown(ops), frames_sent) == (None, [str(ops.desk.org)])
    assert ops.desk.rows("SELECT updated_at > read_at FROM hub.pull_record_pull") == [(True,)]  # due for a read
    assert delivered(ops, "check_run", run_of(HEAD)).checked == ()
    job()
    assert job.lost() == []


@pytest.mark.usefixtures("reached")
def test_a_failed_write_of_a_check_is_tried_again_and_keeps_no_other_row_waiting(
    ops: Ops, job: Follower, frames_sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5393: the write of the first row fails after the change. It is rolled back and told again, the
    second row ends its hold at once."""
    kept(ops)
    read(ops, UNCHECKED)
    copies(ops, 1)
    job()
    assert ops.desk.rows(HOLDS) == [("held:no_checks", False)] * 2
    frames_sent.clear()
    [(first,), _second] = ops.desk.rows("SELECT id FROM hub.pull_record_pull ORDER BY id")
    moved = outside_hold.moved
    checks = "SELECT facts ->> 'checks' FROM hub.pull_record_pull ORDER BY id"

    def broken(connection: Any) -> list[UUID]:
        written = "SELECT facts ->> 'checks' FROM hub.pull_record_pull WHERE id = %s"
        if connection.execute(written, (first,)).fetchone() == ("pending",):
            raise RuntimeError("the write of this row fails")
        return moved(connection)

    assert len(delivered(ops, "check_run", run_of(HEAD)).checked) == 2
    with monkeypatch.context() as patch:
        patch.setattr(outside_hold, "moved", broken)
        for _pass in range(len(outside_merge.RETRIES) + 2):
            job()
            assert ops.desk.rows(HOLDS) == [("held:no_checks", False), (None, True)]
            assert ops.desk.rows(checks) == [("none",), ("pending",)]
    assert job.retried == list(outside_merge.RETRIES)
    assert frames_sent == [str(ops.desk.org)]
    job()
    assert ops.desk.rows(HOLDS) == [(None, True)] * 2
    assert ops.desk.rows(checks) == [("pending",)] * 2
    job()
    assert job.lost() == []


@pytest.mark.parametrize(
    "case", ["another head", "a suite", "a check the read named", "closed", "out of reach", "listed"]
)
def test_a_delivery_without_a_first_check_changes_nothing(ops: Ops, job: Follower, reached: None, case: str) -> None:
    kept(ops)
    read(
        ops,
        READ if case == "a check the read named" else UNCHECKED,
        state="closed" if case == "closed" else "open",
    )
    if case == "out of reach":
        ops.desk.execute("UPDATE hub.installation_reach SET repos = '{}'")
    if case == "listed":
        overview(ops)
        ops.desk.execute(  # a row listed for the overview counts while the setting names it
            "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
            ops.desk.org,
            [REPO],
            ops.desk.org,
            ops.hub.clock(),
        )
    event, item = "check_run", run_of(NEWER if case == "another head" else HEAD)
    if case == "a suite":
        suite = {"id": 7, "head_sha": HEAD, "status": "queued", "app": {"id": 1, "name": "other"}}
        event, item = "check_suite", {"action": "requested", "check_suite": suite}
    woken = wakes(outside_hold.FOLLOW_JOB)
    assert delivered(ops, event, item).checked == ()
    assert wakes(outside_hold.FOLLOW_JOB) == woken


def test_a_delivery_about_a_head_that_moved_meanwhile_changes_nothing(ops: Ops, job: Follower, reached: None) -> None:
    kept(ops)
    read(ops, UNCHECKED)
    assert len(delivered(ops, "check_run", run_of(HEAD)).checked) == 1
    ops.desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s", NEWER)
    job()
    assert ops.desk.rows("SELECT facts ->> 'checks' FROM hub.pull_record_pull") == [("none",)]


def copies(ops: Ops, more: int) -> None:
    """`more` further pull requests like the one of the test, each with its records."""
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull SELECT (jsonb_populate_record(p, jsonb_build_object("
        "'id', gen_random_uuid(), 'number', p.number + n))).* FROM hub.pull_record_pull p, generate_series(1, %s) n",
        more,
    )
    ops.desk.execute(
        "INSERT INTO hub.pull_record SELECT (jsonb_populate_record(r, jsonb_build_object('id', gen_random_uuid(),"
        " 'pull_id', p.id, 'number', p.number))).* FROM hub.pull_record r, hub.pull_record_pull p"
        " WHERE r.pull_id <> p.id"
    )


HOLDS = "SELECT hold, merge_head IS NULL FROM hub.pull_record_pull ORDER BY id"
"""The hold each page shows, and whether the row kept nothing of one."""


def test_a_page_of_locked_rows_keeps_no_free_row_behind_it_waiting(ops: Ops, job: Follower) -> None:
    """Review 2 of #5294: every retry read the same page again, so a free row behind it waited for the locked ones."""
    kept(ops)
    read(ops, UNCHECKED)
    copies(ops, outside_merge.LIMIT)
    first = "SELECT id FROM hub.pull_record_pull ORDER BY id LIMIT %s FOR NO KEY UPDATE"
    with ops.hub.pool.connection() as holder, holder.transaction():
        assert len(holder.execute(first, (outside_merge.LIMIT,)).fetchall()) == outside_merge.LIMIT
        job()
        assert ops.desk.rows(HOLDS) == [*[(None, True)] * outside_merge.LIMIT, ("held:no_checks", False)]
        assert job.retried == [outside_merge.RETRIES[0]]
    job()
    assert ops.desk.rows(HOLDS) == [("held:no_checks", False)] * (outside_merge.LIMIT + 1)


def test_a_head_that_changed_before_its_row_was_held_is_not_held(
    ops: Ops, job: Follower, frames_sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5207: the second look at the row decides. Nothing is announced or audited for it, and the next row
    is held all the same."""
    kept(ops)
    read(ops, UNCHECKED)
    copies(ops, 1)
    [(first,), _second] = ops.desk.rows("SELECT id FROM hub.pull_record_pull ORDER BY id")

    def meanwhile(connection: Any) -> None:
        ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 1 WHERE id = %s", first)
        wait_audit_lock(connection)

    monkeypatch.setattr(outside_merge, "wait_audit_lock", meanwhile)
    job()
    assert ops.desk.rows(HOLDS) == [(None, True), ("held:no_checks", False)]
    assert frames_sent == [str(ops.desk.org)]
    assert len(audit_rows(ops.desk, outside_merge.AUDIT)) == 1


def test_a_failed_hold_leaves_nothing_behind_and_is_no_lost_event(
    ops: Ops, job: Follower, frames_sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviews of #5207 and #5294: the write of the first row fails. It is rolled back, the next row is held, and the
    passes after it, a few at once and then the timed ones, know that the wake of this row came."""
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    finishes(ops, session)
    copies(ops, 1)
    [(first,), _second] = ops.desk.rows("SELECT id FROM hub.pull_record_pull ORDER BY id")
    holds = outside_merge._hold

    def broken(connection: Any, row: Any, *named: Any) -> None:
        holds(connection, row, *named)
        if row[0] == first:
            raise RuntimeError("the write of this row fails")

    with monkeypatch.context() as patch:
        patch.setattr(outside_merge, "_hold", broken)
        for _pass in range(len(outside_merge.RETRIES) + 2):
            job()
            assert ops.desk.rows(HOLDS) == [(None, True), ("held:no_checks", False)]
    assert job.retried == list(outside_merge.RETRIES)
    assert frames_sent == [str(ops.desk.org)]
    assert len(audit_rows(ops.desk, outside_merge.AUDIT)) == 1
    for _pass in range(3):
        job()
    assert ops.desk.rows(HOLDS) == [("held:no_checks", False)] * 2
    assert job.lost() == []


def test_a_failed_row_that_is_locked_in_the_retry_is_no_lost_event(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5513: the retry counts as timed, and a row it found locked was no longer excused, so the next pass
    logged it as lost although its wake had come."""
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    finishes(ops, session)

    def broken(*_named: Any) -> None:
        raise RuntimeError("the write of this row fails")

    with monkeypatch.context() as patch:
        patch.setattr(outside_merge, "_hold", broken)
        job()
    with row_held(ops):
        for _pass in range(2):
            job()
    assert shown(ops) is None
    for _pass in range(2):
        job()
    assert shown(ops) == ("no_checks", "hub")
    assert job.lost() == []


def test_a_row_whose_write_fails_for_good_hides_no_lost_event_of_another_row(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5393: while one write kept failing, no pass counted as timed, so what the timer alone corrected on
    any other row was never logged."""
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    finishes(ops, session)
    copies(ops, 1)
    [(first,), (second,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull ORDER BY id")
    holds = outside_merge._hold

    def broken(connection: Any, row: Any, *named: Any) -> None:
        if row[0] == first:
            raise RuntimeError("the write of this row fails")
        holds(connection, row, *named)

    with monkeypatch.context() as patch:
        patch.setattr(outside_merge, "_hold", broken)
        for _pass in range(len(outside_merge.RETRIES) + 2):
            job()
        ops.desk.execute("UPDATE hub.pull_record_pull SET by_person = NOT by_person WHERE id = %s", second)
        for _pass in range(2):  # nobody is woken
            job()
        assert [line.getMessage() for line in job.lost()] == [outside_merge.LOST % second]
    for _pass in range(2):
        job()
    assert ops.desk.rows(HOLDS) == [("held:no_checks", False)] * 2
    assert len(job.lost()) == 1  # the wake of the first row came


def test_a_locked_and_a_failed_row_share_a_pass_and_keep_their_own_waits(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5711: the next pass comes after the shorter wait of the two, the failed row asks for its own four
    tries, and the locked one is looked for after them as well. Every pass tries the failed row again (its Review 2)."""
    kept(ops)
    read(ops, UNCHECKED)
    copies(ops, 1)
    rows = ops.desk.rows("SELECT id, open_blockers FROM hub.pull_record_pull ORDER BY id")
    [(held, _), (second, blockers)] = rows
    blocked = "UPDATE hub.pull_record_pull SET open_blockers = %s WHERE id = %s"
    ops.desk.execute(blocked, 1, second)  # nothing is to be written there yet
    holds = outside_merge._hold
    tried: list[UUID] = []

    def broken(connection: Any, row: Any, *named: Any) -> None:
        if row[0] == second:
            tried.append(row[0])
            raise RuntimeError("the write of this row fails")
        holds(connection, row, *named)

    waits = list(outside_merge.RETRIES)
    with monkeypatch.context() as patch:
        patch.setattr(outside_merge, "_hold", broken)
        with one_held(ops, held):
            for _pass in waits:
                job()
            assert (job.retried, tried) == (waits, [])
            job.retried.clear()
            ops.desk.execute(blocked, blockers, second)
            for _pass in range(len(waits) + 2):
                job()
            assert job.retried == [*waits, waits[-1], waits[-1]]
            assert len(tried) == len(waits) + 2
    job()
    assert ops.desk.rows(HOLDS) == [("held:no_checks", False)] * 2
    assert job.lost() == []


def test_a_merge_blocker_recorded_after_the_hold_ends_it_with_the_job(
    ops: Ops, job: Follower, frames_sent: list[str]
) -> None:
    """Review 1 of #5294 at 726f6429: the record wakes the job, which looked for a missing hold alone, so the page
    named `no_checks` beside an open merge blocker until the next read."""
    kept(ops)
    read(ops, UNCHECKED)
    job()
    assert shown(ops) == ("no_checks", "hub")
    frames_sent.clear()
    ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 1")
    outside_hold.wake()
    with row_held(ops):
        job()
        assert (shown(ops), job.retried) == (("no_checks", "hub"), [outside_merge.RETRIES[0]])
    job()
    assert (shown(ops), frames_sent) == (None, [str(ops.desk.org)])
    job()
    assert job.lost() == []


@pytest.mark.parametrize("finished_by", ["record", "read"])
def test_a_head_without_checks_only_the_timed_pass_holds_is_a_lost_event(
    ops: Ops, job: Follower, finished_by: str
) -> None:
    """A record nobody announced is named; a row the reader has just written is its own work and no lost event."""
    _task, session = kept(ops, review2=False)
    read(ops, UNCHECKED)
    finishes(ops, session)
    if finished_by == "read":
        ops.hub.clock.advance(1)
        read(ops, UNCHECKED)
    outside_hold.WOKEN.clear()  # as if the record had woken nobody
    for _pass in range(2):
        job()
    assert shown(ops) == ("no_checks", "hub")
    assert len(job.lost()) == int(finished_by == "record")


def test_every_finished_head_without_checks_is_held_in_one_pass(ops: Ops, job: Follower) -> None:
    kept(ops)
    read(ops, UNCHECKED)
    more = outside_merge.LIMIT + 1
    copies(ops, more)
    job()
    counted = "SELECT hold, count(*) FROM hub.pull_record_pull GROUP BY 1"
    assert ops.desk.rows(counted) == [("held:no_checks", more + 1)]


@pytest.mark.parametrize("checks", ["success", "pending"])
def test_the_hold_for_the_role_ends_with_the_role(
    ops: Ops, job: Follower, frames_sent: list[str], builder_off: None, checks: str
) -> None:
    """Review 1 of #4788, opened again by Review 2 of #4956: the promotion of the creator left `held:not_admin` and its
    `person` until a build, which a pull request that is not ready never gets."""
    kept(ops, admin=False)
    read(ops, READ)
    built(ops)
    assert merged(ops) == {"not_admin": 1}
    read(ops, {**READ, "checks": checks})
    job()
    assert shown(ops) == ("not_admin", "person")
    frames_sent.clear()
    becomes(ops, "admin")
    assert job() == 1
    assert (shown(ops), marks(ops)) == (None, [(None, None)])
    assert frames_sent == [str(ops.desk.org)]
    assert holds_audited(ops) == [("not_admin", "person")]
    if checks == "success":  # the build is still fresh, so the hub asks on it at once
        assert merged(ops) == {"asked": 1}
        assert len(asked(ops)) == 1


@pytest.fixture
def builder_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is read of GitHub."""

    async def refused(*_args: Any, **_named: Any) -> Any:
        raise AssertionError("a build")

    monkeypatch.setattr(hubfacts, "build", refused)


def test_the_hold_for_the_role_stays_while_the_person_is_no_admin(ops: Ops, job: Follower) -> None:
    task, _session = kept(ops, admin=False)
    read(ops, READ)
    built(ops)
    assert merged(ops) == {"not_admin": 1}
    outside_hold.wake()
    assert job() == 0
    assert shown(ops) == ("not_admin", "person")
    by_admin(ops, task)
    outside_hold.wake()
    assert job() == 1


@pytest.mark.parametrize(
    "case",
    [
        (guardless(wording=False), False, ("pr_text", "hub")),
        (guardless(wording=False), True, ("pr_text", "person")),
        (guardless(wording=False, fork=True), False, ("pr_text", "person")),
    ],
    ids=["hub", "off", "fork"],
)
def test_a_hold_without_its_judgement_is_judged_again_without_a_build(
    ops: Ops, job: Follower, builder_off: None, case: tuple[Any, bool, tuple[str, str]]
) -> None:
    """Review 2 of #4956: the holds from before `by_person` kept the answer of their time (migration
    `20270101062000_pull_record_pull_judged_again` takes it back)."""
    facts, off, expected = case
    ready(ops, facts)
    merged(ops)
    set_to(ops, created_link(ops), "off" if off else "inherit")
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_by = NULL, by_person = false")
    assert shown(ops) == ("pr_text", "person")
    job()
    assert shown(ops) == expected
    with ops.hub.pool.connection() as connection:
        left = connection.execute(outside_follow.LEFT, {"org": UUID(str(ops.desk.org))}).fetchall()
    assert left == []
    if off:  # the two parts are apart again: the end of the `off` hands it to the hub
        sets(ops, "inherit")
        assert shown(ops) == ("pr_text", "hub")


def test_every_hold_without_its_judgement_is_judged_in_one_pass(ops: Ops, job: Follower) -> None:
    ready(ops, guardless(wording=False))
    merged(ops)
    more = 2 * outside_merge.AGAIN_ROWS + 1
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_by = NULL")
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull SELECT (jsonb_populate_record(p, jsonb_build_object("
        "'id', gen_random_uuid(), 'number', p.number + n))).* FROM hub.pull_record_pull p, generate_series(1, %s) n",
        more,
    )
    job()
    assert ops.desk.rows("SELECT merge_by IS NULL, count(*) FROM hub.pull_record_pull GROUP BY 1") == [
        (False, more + 1)
    ]


def test_a_build_is_still_asked_for_after_its_hold_for_the_role_ended_late(ops: Ops, job: Follower) -> None:
    """An ended hold whose build is too old is due for a build again, as before."""
    kept(ops, admin=False)
    read(ops, READ)
    built(ops)
    assert merged(ops) == {"not_admin": 1}
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    becomes(ops, "admin")
    job()
    assert merged(ops) == {}
    with pytest.MonkeyPatch.context() as patch:
        seen: list[int] = []

        async def one(_read: Any, _repo: str, number: int, **_named: Any) -> Any:
            seen.append(number)
            raise hubfacts.Moved

        patch.setattr(hubfacts, "build", one)
        assert build(ops) == 1
    assert len(seen) == 1
