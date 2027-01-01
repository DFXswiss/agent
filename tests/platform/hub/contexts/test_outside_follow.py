"""U-HUB-follow: the holds outside the core repositories follow their links and persons by events alone
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories"; `agent_hub.records.outside_follow`
and its job in `agent_hub.records.outside_merge`) on a real PostgreSQL, the findings of Review 2 of #4956:

- a row another transaction holds while a setting or a role changes is no lost event: the writer wakes the job, and the
  job looks again within a second until the row is free, never at its timer;
- what only the timed pass corrects is logged, and nothing else is;
- the hold of a pull request of no admin ends with the role of its person, without a build;
- a hold no judgement of who can merge it is kept of is judged again from the facts of its row;
- a head without any check is held right after the review record that finished it (Review 2 of #5207)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest

from agent_hub import github_access
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import hubfacts
from agent_hub.jobs import wakes
from agent_hub.operations import limits
from agent_hub.records import outside_follow, outside_hold, outside_merge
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
from tests.platform.hub.contexts.test_records_outside import REPO
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict

__all__ = ["core_org", "frames_sent"]  # the fixtures of the modules they come from

CORRECTED = "corrected by the timed pass"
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

    def __call__(self) -> int:
        return outside_merge.follow(context(self.ops, ON))

    def lost(self) -> list[logging.LogRecord]:
        """The lines that name a correction of the timed pass, of a lost event or in doubt."""
        return [record for record in self.caplog.records if CORRECTED in record.getMessage()]


@pytest.fixture
def new_process(
    ops: Ops, retried: list[float], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Follower:
    """The job of a process that ran no pass yet."""
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Installation(ops.desk.org))
    monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())
    return Follower(ops, retried, caplog)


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
    found. It is judged when the next pass begins, since a change may commit right before its wake."""
    ready(ops, guardless(wording=hold != "pr_text"))
    set_to(ops, created_link(ops), "inherit" if hold == "pr_text" else "off")
    merged(ops)
    job()
    job()
    set_to(ops, created_link(ops), "off" if hold == "pr_text" else "inherit")  # nobody is woken
    job()
    assert shown(ops) == (("pr_text", "person") if hold == "pr_text" else None)
    assert job.lost() == []
    job()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    [line] = job.lost()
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


def test_a_later_wake_of_another_change_hides_no_lost_event(
    ops: Ops, job: Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4999: any wake before the next pass dropped the corrected rows, so a hub with other changes never
    named a lost event."""
    ready(ops, guardless(wording=False))
    merged(ops)
    job()
    job()
    set_to(ops, created_link(ops), "off")  # nobody is woken
    job()
    assert shown(ops) == ("pr_text", "person")
    later = outside_merge.WATCH.ended + outside_merge.WAKE_SECONDS + 0.1
    monkeypatch.setattr(outside_merge, "monotonic", lambda: later)
    outside_hold.wake()
    job()
    [line] = job.lost()
    assert IN_DOUBT not in line.getMessage()


def test_the_first_pass_of_a_process_logs_nothing(ops: Ops, new_process: Follower) -> None:
    """What changed while no process listened is no defect of the event path."""
    ready(ops, guardless(wording=False))
    merged(ops)
    set_to(ops, created_link(ops), "off")
    outside_merge.WATCH.seen = wakes(outside_hold.FOLLOW_JOB)  # as no wake came since the process began
    for _pass in range(2):
        new_process()
    assert shown(ops) == ("pr_text", "person")
    assert (new_process.lost(), new_process.retried) == ([], [])


UNCHECKED = {**READ, "checks": "none"}
"""The hub's read of a pull request ready for its merge for whose head GitHub names no check."""


ROW_WAIT = (
    "SELECT 1 FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid AND a.datname = current_database()"
    " WHERE l.locktype = 'transactionid' AND NOT l.granted"
)
"""A statement of this test's database waits for a row; the other workers of the server have databases of their own."""
AUDIT_HELD = (
    "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND objid = %s"
    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)
"""A transaction of this test's database holds the audit lock or waits for it."""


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


@pytest.mark.parametrize("checks", ["pending", "none"], ids=["ended", "still true"])
def test_the_end_of_a_hold_waits_for_a_row_another_transaction_holds(
    ops: Ops, job: Follower, frames_sent: list[str], checks: str
) -> None:
    """Review 1 of #5294 (KONZEPT E-105): the read passed over such a row and left the end to the job, which looks for
    a missing hold alone, so the page named `no_checks` until the next read. It waits for the row without the audit
    lock, and judges the row as the other transaction left it."""
    kept(ops)
    read(ops, UNCHECKED)
    job()
    assert shown(ops) == ("no_checks", "hub")
    read(ops, {**UNCHECKED, "checks": "pending"})
    frames_sent.clear()
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    end = threading.Thread(target=outside_merge.unchecked, args=(context(ops, ON), row), daemon=True)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute(
            "UPDATE hub.pull_record_pull SET facts = jsonb_set(facts, '{checks}', to_jsonb(%s::text))", (checks,)
        )
        end.start()
        until = time.monotonic() + 10
        while not ops.desk.rows(ROW_WAIT):
            assert end.is_alive(), "the end did not wait for the row"
            assert time.monotonic() < until
            time.sleep(0.01)
        assert ops.desk.rows(AUDIT_HELD, AUDIT_LOCK) == []
        assert shown(ops) == ("no_checks", "hub")
    end.join(10)
    assert not end.is_alive()
    ended = checks == "pending"
    assert shown(ops) == (None if ended else ("no_checks", "hub"))
    assert frames_sent == ([str(ops.desk.org)] if ended else [])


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
    outside_merge.WATCH.seen = wakes(outside_hold.FOLLOW_JOB)  # as if the record had woken nobody
    for _pass in range(2):
        job()
    assert shown(ops) == ("no_checks", "hub")
    assert len(job.lost()) == int(finished_by == "record")


def test_every_finished_head_without_checks_is_held_in_one_pass(ops: Ops, job: Follower) -> None:
    kept(ops)
    read(ops, UNCHECKED)
    more = outside_merge.LIMIT + 1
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
    assert left == [(False,)]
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
