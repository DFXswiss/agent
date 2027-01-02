"""The two notices of a red phase on a real PostgreSQL (ADR-4979, `agent_hub.pulls.redbranch.notices`): who is told,
that each is told once whatever follows, and that sending one ends after a bounded number of tries."""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from itertools import count
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub import redrepair
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.db.pool import open_pool, transaction
from agent_hub.notifications import rules
from agent_hub.pulls import sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.notification_kinds import BRANCH_GREEN, BRANCH_RED, KINDS
from agent_hub.pulls.redbranch import jobs as red_jobs
from agent_hub.pulls.redbranch import notices, store, told
from agent_hub.push import store as push_store
from agent_hub.stream.bus import tell_all
from agent_hub.stream.publish import Published
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, contracts_registry, uuid7
from tests.platform.hub.measuring.support import Heard
from tests.platform.hub.measuring.support import heard as listening
from tests.platform.hub.pulls.redbranch.support import MAX_AGE, START, Stopped, World
from tests.platform.hub.pulls.test_core_handoff import ORG

OTHER_ORG = UUID("01a274bd-0000-7000-8000-0000000000bb")
MINUTE = timedelta(minutes=1)
RUN = "repository/contracts"


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """No job is woken, and no repository is announced."""
    monkeypatch.setattr(told, "wake", lambda _name, after=0.0: True)
    monkeypatch.setattr(told, "TOLD", told.Told())


@pytest.fixture
def context(world: World, pool: Any) -> Any:
    return SimpleNamespace(pool=pool, clock=world.clock)


@pytest.fixture
def frames(migrated_db: HubDatabase) -> Iterator[Heard]:
    """What another hub process receives, and with it the browsers there."""
    with listening(migrated_db.writer_url) as listener:
        yield listener


def unsent(_connection: Any, _rows: Sequence[Any]) -> None:
    """`rules.tell_rows` that fails."""
    raise RuntimeError("invented")


def until_waiting(connection: psycopg.Connection[Any], work: Future[Any]) -> None:
    """Until `work` is done or waits for an advisory lock another transaction holds."""
    asked = (
        "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    )
    give_up = time.monotonic() + 20
    while not work.done() and connection.execute(asked).fetchone() is None:
        assert time.monotonic() < give_up
        time.sleep(0.005)


def principal(world: World, kind: str = "user") -> UUID:
    found = uuid4()
    world.writer.execute(
        "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, %s, %s)", (found, kind, world.clock())
    )
    return found


def member(world: World, role: str = "member", *, org: UUID | None = None, removed: int | None = None) -> UUID:
    """A member of the organization with this role; a device has the role `device`."""
    kind = "device" if role == "device" else "user"
    found = principal(world, kind)
    world.writer.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, removed_seq)"
        " VALUES (%s, %s, %s, %s, 0, %s)",
        (org or world.org, found, kind, role, removed),
    )
    return found


def agent_of(world: World, user: UUID) -> UUID:
    found, now = uuid4(), world.clock()
    world.writer.execute(
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, label_ct, claim_hash, created_at, expires_at,"
        " confirmed_at, revoked_at) VALUES (%s, %s, %s, %s, 'revoked', %s, %s, %s, %s, %s, %s)",
        (found, user, b"k" * 32, b"s" * 32, b"l" * 48, b"h" * 32, now, now + timedelta(days=1), now, now),
    )
    return found


def responsible(world: World, number: int, owner: UUID, assignee: UUID | None = None) -> None:
    """A task of `owner`, given to `assignee`, is responsible for the pull request `number`, which the hub knows
    already."""
    task, now = uuid4(), world.clock()
    world.writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, assignee_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, %s, 'idle', %s, %s, %s)",
        (task, ORG, uuid4(), owner, assignee, now, now, now),
    )
    world.writer.execute("UPDATE hub.core_pull SET responsible_task = %s WHERE number = %s", (task, number))


def switch(world: World, user: UUID, on: bool) -> None:
    """The person's preference `branches`."""
    world.writer.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at, work_notifications)"
        " VALUES (%s, 'auto', 'en', %s, jsonb_build_object('branches', %s::boolean))"
        " ON CONFLICT (user_id) DO UPDATE SET work_notifications = EXCLUDED.work_notifications",
        (user, world.clock(), on),
    )


def heard(world: World, person: UUID) -> list[tuple[str, str, str]]:
    """What the person was told: kind, causes and branch, the oldest first."""
    found = world.rows(
        "SELECT kind, ref FROM hub.notification WHERE recipient_id = %s ORDER BY created_at, kind DESC", person
    )
    said = []
    for kind, ref in found:
        detail = KINDS[kind].detail(ref)
        assert detail is not None
        assert detail["repo"] == "invented-org/core"
        said.append((kind, ",".join(detail["causes"]), detail["branch"]))
    return said


def told_to(world: World, side: str = "red") -> set[UUID]:
    """The people the newest phase's notice of this side was written for."""
    (row,) = world.rows("SELECT told FROM hub.core_branch_notice WHERE side = %s ORDER BY red_id DESC LIMIT 1", side)
    return set(row[0])


def states(world: World) -> list[tuple[Any, ...]]:
    return world.rows("SELECT side, state, attempts FROM hub.core_branch_notice ORDER BY at, side DESC")


def audited(world: World) -> list[tuple[Any, ...]]:
    return world.rows(
        "SELECT detail->>'side', detail->>'reason', detail->>'causes', (detail->>'recipients')::int, result"
        " FROM hub.audit WHERE action = 'branch.notice' ORDER BY seq"
    )


def sent(frames: Heard) -> list[tuple[str, UUID]]:
    """The notices whose frames are committed, with the person of each."""
    return [(item.data["kind"], item.audience.id) for item in frames.items() if item.frame == "notification"]


def broken(world: World, head: str, before: str, pull: int | None = None) -> None:
    """A push whose type check fails, judged."""
    world.push(head, before, pull=pull)
    world.check(head, types="failure")
    world.step(60)


def repaired(world: World, head: str, before: str) -> None:
    world.push(head, before)
    world.check(head, types="success")
    assert world.step(60)


# --- once ---


def test_one_red_over_several_commits_and_causes_and_one_green(world: World) -> None:
    admin = member(world, "admin")
    world.rule()
    world.push("a")
    world.light_checks("a")
    assert world.step(60)
    assert heard(world, admin) == []
    world.push("b", "a", pull=12)
    world.light_checks("b", types="failure")
    assert world.step(60)
    red = (BRANCH_RED, "code", "develop")
    assert heard(world, admin) == [red]
    # another commit, and then another cause beside the first
    world.push("c", "b", pull=13)
    world.light_checks("c", types="failure")
    world.step(60)
    world.push("d", "c", pull=14)
    world.runs(one=None)
    world.light_checks("d", types="failure", runs="failure")
    assert world.step(60)
    assert set(world.causes()) == {"code", "rows"}
    assert heard(world, admin) == [red]
    world.push("e", "d", pull=15)
    world.runs(one=MINUTE)
    world.light_checks("e")
    assert world.step(60)
    assert heard(world, admin) == [red, (BRANCH_GREEN, "code,rows", "develop")]
    assert not world.step(60)
    assert len(heard(world, admin)) == 2
    assert audited(world) == [
        ("red", "turned_red", "code", 1, "ok"),
        ("green", "checks_green", "code,rows", 1, "ok"),
    ]


@pytest.mark.parametrize("branch", ["develop", "staging", "main"])
def test_a_branch_that_turns_red_again_is_told_again(world: World, branch: str) -> None:
    admin = member(world, "admin")
    world.branch = branch
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    broken(world, "d", "c")
    repaired(world, "e", "d")
    phase = [(BRANCH_RED, "code", branch), (BRANCH_GREEN, "code", branch)]
    assert heard(world, admin) == phase * 2


def test_a_cancelled_run_is_told_to_nobody_until_another_cause_joins(world: World) -> None:
    admin = member(world, "admin")
    world.green("a")
    world.push("b", "a")
    world.check("b", types="cancelled")
    assert world.step(600)
    assert world.causes()["unclear"].reason == "cancelled"
    assert states(world) == [("red", "held", 0)]
    repaired(world, "c", "b")
    assert (heard(world, admin), audited(world)) == ([], [])
    world.push("d", "c")
    world.check("d", types="cancelled")
    assert world.step(600)
    broken(world, "e", "d")
    assert heard(world, admin) == [(BRANCH_RED, "code", "develop")]
    broken(world, "f", "e")
    repaired(world, "1", "f")
    assert [kind for kind, _, _ in heard(world, admin)] == [BRANCH_RED, BRANCH_GREEN]
    assert [(side, reason) for side, reason, *_ in audited(world)] == [
        ("red", "cause_joined"),
        ("green", "checks_green"),
    ]


def test_a_held_phase_stays_held_while_only_another_run_is_cancelled(world: World) -> None:
    admin = member(world, "admin")
    world.green("a")
    world.push("b", "a")
    world.check("b", types="cancelled")
    assert world.step(600)
    world.push("c", "b")
    world.check("c", types="success", tests="cancelled")
    assert world.step(600)
    assert world.rows("SELECT checks, ended_at IS NULL FROM hub.core_branch_red_cause ORDER BY since") == [
        (["types"], False),
        (["tests"], True),
    ]
    assert states(world) == [("red", "held", 0)]
    assert (heard(world, admin), audited(world)) == ([], [])


def test_the_same_side_of_a_phase_is_written_once(world: World) -> None:
    """The key decides, not a look before the writing."""
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    ((red,),) = world.rows("SELECT id FROM hub.core_branch_red")
    before = world.written()
    with world.writer.transaction():
        notices.opened(world.writer, red, world.clock.advance(60))
        notices.changed(world.writer, red, world.clock())
    assert world.written() == before
    assert len(heard(world, admin)) == 1


def test_a_phase_from_before_the_notices_has_neither(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    admin = member(world, "admin")
    world.green("a")
    with monkeypatch.context() as before:
        before.setattr(notices, "opened", lambda *_: None)
        broken(world, "b", "a")
    world.push("c", "b")
    world.check("c", types="failure", tests="timed_out")
    assert world.step(60)
    repaired(world, "d", "c")
    assert (heard(world, admin), states(world)) == ([], [])


def test_a_branch_the_hub_no_longer_follows_is_not_told_as_green(world: World, context: Any, frames: Heard) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    with world.writer.transaction():
        sync.write_list(world.writer, ORG, (CoreRepo("Invented-Org/Core", None, ("staging",)),), {}, world.clock())
    red_jobs.Passes().run(context)
    assert world.rows("SELECT green_sha FROM hub.core_branch_red WHERE ended_at IS NOT NULL") == [(None,)]
    assert heard(world, admin) == [(BRANCH_RED, "code", "develop")]


# --- the two cases of 2026-12-31 ---


def test_an_expired_row_is_told_and_the_broken_type_check_beside_it_is_not(world: World) -> None:
    admin, author = member(world, "admin"), member(world)
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    world.runs(**{RUN: MAX_AGE - 10 * MINUTE})
    assert world.step(60)
    assert world.step(10 * 60)
    world.push("b", "a", pull=4600)
    responsible(world, 4600, author)
    world.runs()
    world.platform_run("b", static="failure")
    assert world.step(60)
    assert set(world.causes()) == {"code", "rows"}
    world.push("c", "b", pull=4623)
    world.runs(**{RUN: MINUTE})
    world.platform_run("c")
    assert world.step(60)
    assert heard(world, admin) == [(BRANCH_RED, "rows", "develop"), (BRANCH_GREEN, "code,rows", "develop")]
    assert heard(world, author) == []  # the page shows a cause that joined, no notice does


def test_two_pull_requests_that_broke_the_branch_together_reach_both_people(world: World) -> None:
    admin, first, second = member(world, "admin"), member(world), member(world)
    world.platform_rule()
    world.push("a")
    world.platform_run("a")
    assert world.step(60)
    world.push("b", "a", pull=4600)
    responsible(world, 4600, first)
    world.check("b", platform_tests=None)
    assert not world.step(60)
    world.push("c", "b", pull=4601)
    responsible(world, 4601, agent_of(world, second))  # an agent stands for its person
    world.check("b", platform_tests="cancelled")
    world.platform_run("c", static="failure")
    assert world.step(60)
    assert told_to(world) == {admin, first, second}
    for person in (admin, first, second):
        assert heard(world, person) == [(BRANCH_RED, "code", "develop")]


# --- who ---


def test_only_active_people_of_the_organization_are_told(world: World) -> None:
    admin, author = member(world, "admin"), member(world)
    others = [
        member(world),  # neither an admin nor responsible
        member(world, "admin", removed=1),
        member(world, "admin", org=OTHER_ORG),
        member(world, "device"),
    ]
    gone, stranger = member(world, removed=1), member(world, org=OTHER_ORG)
    world.green("a")
    for number, head, before, person in ((11, "b", "a", author), (12, "c", "b", gone), (13, "d", "c", stranger)):
        world.push(head, before, pull=number)
        responsible(world, number, person)
    world.check("d", types="failure")
    assert world.step(60)
    assert world.causes()["code"].came.pulls == (11, 12, 13)
    assert told_to(world) == {admin, author}
    assert [heard(world, person) for person in (*others, gone, stranger)] == [[]] * 6


@pytest.mark.parametrize("agent", [False, True])
def test_the_assignee_of_the_task_is_told_instead_of_its_owner(world: World, *, agent: bool) -> None:
    admin, owner, assignee = member(world, "admin"), member(world), member(world)
    world.green("a")
    world.push("b", "a", pull=11)
    responsible(world, 11, owner, agent_of(world, assignee) if agent else assignee)
    world.check("b", types="failure")
    assert world.step(60)
    repaired(world, "c", "b")
    assert told_to(world) == told_to(world, "green") == {admin, assignee}
    phase = [(BRANCH_RED, "code", "develop"), (BRANCH_GREEN, "code", "develop")]
    assert [heard(world, person) for person in (admin, assignee, owner)] == [phase, phase, []]


def test_a_person_who_switched_the_preference_off_is_not_told(world: World) -> None:
    admin, quiet, leaving, later = (member(world, "admin") for _ in range(4))
    switch(world, quiet, False)
    switch(world, later, True)
    world.green("a")
    broken(world, "b", "a")
    assert told_to(world) == {admin, leaving, later}
    # the green goes to those who heard of the red, by the same rules at that moment
    switch(world, quiet, True)
    switch(world, later, False)
    world.writer.execute("UPDATE hub.org_member SET removed_seq = 5 WHERE principal_id = %s", (leaving,))
    repaired(world, "c", "b")
    assert told_to(world, "green") == {admin}
    assert heard(world, quiet) == []


def test_nobody_to_tell_is_audited_and_ends_there(world: World, context: Any, frames: Heard) -> None:
    world.green("a")
    broken(world, "b", "a")
    red_jobs.Passes().run(context)
    repaired(world, "c", "b")
    assert states(world) == [("red", "none", 0)]
    assert audited(world) == [("red", "turned_red", "code", 0, "ok")]
    assert sent(frames) == []


# --- sending ---


def test_an_announced_repository_is_told_at_once_between_two_sweeps(world: World, context: Any, frames: Heard) -> None:
    admin = member(world, "admin")
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)  # the sweep; the next one is a minute away
    world.push("b", "a")
    world.check("b", types="failure")
    world.clock.advance(1)
    told.announce([world.repo])
    passes.run(context)
    assert sent(frames) == [(BRANCH_RED, admin)]
    assert states(world) == [("red", "sent", 1)]


def test_a_notice_goes_out_although_the_pass_fails_behind_its_phase(
    world: World, context: Any, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The figure `blocked` is stored behind the verdicts; its failing holds back no notice of a committed phase, nor
    the wake of the job that orders the repairs (ADR-4983)."""

    def fails(_connection: Any, _repos: Any) -> Any:
        raise RuntimeError("invented")

    admin = member(world, "admin")
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("b", "a")
    world.check("b", types="failure")
    world.clock.advance(1)
    told.announce([world.repo])
    monkeypatch.setattr(store, "unsettled", fails)
    redrepair.taken()  # what was announced before
    with pytest.raises(RuntimeError, match="invented"):
        passes.run(context)
    assert sent(frames) == [(BRANCH_RED, admin)]
    assert states(world) == [("red", "sent", 1)]
    assert redrepair.taken() == {cause.id for cause in world.causes().values()}


def test_a_pass_announces_each_cause_it_began_changed_or_ended(world: World, context: Any) -> None:
    """By its ID, so the job of the repairs knows which one an event brought (ADR-4983)."""

    def judged() -> set[Any]:
        world.clock.advance(60)  # a head is green only once its checks have settled
        told.announce([world.repo])
        passes.run(context)
        return redrepair.taken()

    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    redrepair.taken()
    world.push("b", "a")
    world.check("b", types="failure", web="failure")
    begun = judged()
    first = world.causes()["code"].id
    assert (begun, judged()) == ({first}, set())
    world.push("c", "b")
    world.check("c", types="success", web="failure")  # one of its two checks passes: the cause goes on with the other
    assert judged() == {first}
    world.push("d", "c")
    world.check("d", types="success", web="success")
    assert judged() == {first}
    world.push("e", "d")
    world.check("e", types="failure")
    begun = judged()
    second = world.causes()["code"].id
    world.writer.execute("UPDATE hub.core_branch SET unlisted_at = %s", (world.clock(),))
    assert (begun, judged(), first != second) == ({second}, {second}, True)


def test_a_notice_goes_out_while_another_transaction_holds_the_repository(
    world: World, context: Any, frames: Heard, owner: psycopg.Connection[Any]
) -> None:
    """Red on the old state: the pass waited for the lock before it sent the notice of a committed phase."""
    admin = member(world, "admin")
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("b", "a")
    world.check("b", types="failure")
    world.clock.advance(1)
    told.announce([world.repo])
    with ThreadPoolExecutor(max_workers=1) as threads, owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE", (world.repo,))
        threads.submit(passes.run, context).result(20)
        assert (states(world), sent(frames)) == ([("red", "sent", 1)], [(BRANCH_RED, admin)])


@pytest.mark.parametrize("fails", [False, True])
def test_a_slow_pass_sends_the_notice_it_wrote(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    fails: bool,
) -> None:
    """Five seconds after it wrote the notice, also where its last phase fails: it is the writer, so it neither leaves
    the notice to another pass nor names it as left behind."""
    unsettled = store.unsettled

    def slow(connection: Any, repos: Any) -> Any:
        world.clock.advance(5)
        if fails:
            raise RuntimeError("invented")
        return unsettled(connection, repos)

    admin = member(world, "admin")
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("b", "a")
    world.check("b", types="failure")
    world.clock.advance(1)
    told.announce([world.repo])
    monkeypatch.setattr(store, "unsettled", slow)
    with pytest.raises(RuntimeError, match="invented") if fails else nullcontext():
        passes.run(context)
    assert (states(world), sent(frames)) == ([("red", "sent", 1)], [(BRANCH_RED, admin)])
    assert "notice found by the sweep" not in caplog.text


def test_a_notice_whose_sending_raises_is_tried_again(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.clock.advance(10)
    with monkeypatch.context() as failing:
        failing.setattr(rules, "tell_rows", unsent)
        red_jobs.Passes().run(context)
    assert (states(world), sent(frames)) == ([("red", "open", 1)], [])
    assert "notice not sent" in caplog.text
    world.clock.advance(60)
    red_jobs.Passes().run(context)
    assert (states(world), sent(frames)) == ([("red", "sent", 2)], [(BRANCH_RED, admin)])


@pytest.mark.parametrize(("failures", "state", "attempts"), [(1, "sent", 2), (5, "failed", 5)])
def test_a_green_notice_waits_until_the_red_one_is_sent_or_given_up(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    failures: int,
    state: str,
    attempts: int,
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    tell, asked = rules.tell_rows, list[str]()

    def first_failing(connection: Any, rows: Sequence[Any]) -> None:
        asked.append(rows[0].kind)
        if len(asked) <= failures:
            unsent(connection, rows)
        tell(connection, rows)

    monkeypatch.setattr(rules, "tell_rows", first_failing)
    for attempt in range(1, attempts):
        red_jobs.Passes().run(context)
        assert states(world) == [("red", "open", attempt), ("green", "open", 0)]
        world.clock.advance(60)
    red_jobs.Passes().run(context)
    assert asked == [BRANCH_RED] * attempts + [BRANCH_GREEN]
    assert states(world) == [("red", state, attempts), ("green", "sent", 1)]
    assert sent(frames)[-1] == (BRANCH_GREEN, admin)
    assert caplog.text.count("notice found by the sweep") == 1  # the red one; the green one only waited for it


def test_a_young_green_notice_goes_out_right_behind_the_red_one_it_waited_for(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Its writer could not send it, because the red one was still open: the pass that ends that one sends both."""
    admin = member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    with monkeypatch.context() as failing:
        failing.setattr(rules, "tell_rows", unsent)
        notices.deliver(context.pool, world.clock, own)
    repaired(world, "c", "b")
    notices.deliver(context.pool, lambda: world.clock() + timedelta(seconds=5))
    assert states(world) == [("red", "sent", 2), ("green", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert "notice found by the sweep" not in caplog.text


@pytest.mark.parametrize("backwards", [False, True])
def test_the_notices_of_a_branch_that_flapped_unsent_go_out_in_their_order(
    world: World, context: Any, frames: Heard, monkeypatch: pytest.MonkeyPatch, *, backwards: bool
) -> None:
    """Also where the ID of the later phase is the smaller one, as within one millisecond or with a clock set back."""
    admin = member(world, "admin")
    if backwards:
        made = count(1)
        monkeypatch.setattr(store, "new_id", lambda _now: str(uuid7(START - next(made) * MINUTE)))
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    broken(world, "d", "c")
    red_jobs.Passes().run(context)
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin), (BRANCH_RED, admin)]


def test_a_restart_and_a_second_job_send_nothing_again(world: World, context: Any, frames: Heard) -> None:
    admin = member(world, "admin")
    world.green("a")
    world.push("b", "a")
    world.check("b", types="failure")
    world.clock.advance(60)
    with ThreadPoolExecutor(2) as both:
        list(both.map(lambda passes: passes.run(context), (red_jobs.Passes(), red_jobs.Passes())))
    assert sent(frames) == [(BRANCH_RED, admin)]
    world.clock.advance(60)
    red_jobs.Passes().run(context)
    assert sent(frames) == [(BRANCH_RED, admin)]
    assert states(world) == [("red", "sent", 1)]
    assert len(heard(world, admin)) == 1


def test_a_notice_another_job_holds_is_left_to_it(world: World, context: Any, frames: Heard) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.clock.advance(10)
    with world.writer.transaction():
        world.writer.execute("SELECT 1 FROM hub.core_branch_notice FOR UPDATE")
        notices.deliver(context.pool, world.clock)
        assert sent(frames) == []
    notices.deliver(context.pool, world.clock)
    assert sent(frames) == [(BRANCH_RED, admin)]


def test_a_hub_held_up_while_it_sends_keeps_the_notice(
    world: World, context: Any, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A minute after the try began another hub sweeps: the notice is still locked, so it goes out once."""
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.clock.advance(10)
    tell, seen = rules.tell_rows, list[list[tuple[str, UUID]]]()

    def held_up(connection: Any, rows: Sequence[Any]) -> None:
        if not seen:
            seen.append([])
            world.clock.advance(60)
            notices.deliver(context.pool, world.clock)
            seen.append(sent(frames))
        tell(connection, rows)

    monkeypatch.setattr(rules, "tell_rows", held_up)
    notices.deliver(context.pool, world.clock)
    assert seen == [[], []]
    assert (states(world), sent(frames)) == ([("red", "sent", 1)], [(BRANCH_RED, admin)])


@pytest.mark.parametrize(("others", "state"), [(1, "open"), (4, "failed")])
def test_a_try_taken_over_neither_sends_nor_overwrites_the_end(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    others: int,
    state: str,
) -> None:
    """A hub stops between counting its try and sending, and another one tries or gives the notice up meanwhile."""
    member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.clock.advance(10)
    mine = notices._taken(context.pool, world.clock, (), ())
    assert mine is not None
    with monkeypatch.context() as failing:
        failing.setattr(rules, "tell_rows", unsent)
        for _ in range(others):
            world.clock.advance(60)
            notices.deliver(context.pool, world.clock)
    assert states(world) == [("red", state, 1 + others)]
    assert not notices._try(context.pool, mine, world.clock)
    assert (states(world), sent(frames)) == ([("red", state, 1 + others)], [])
    assert caplog.text.count("try taken over") == 1


def test_a_notice_nobody_tried_is_left_to_its_writer_first(
    world: World, context: Any, frames: Heard, caplog: pytest.LogCaptureFixture
) -> None:
    """The pass of another hub leaves it for ten seconds; a later one sends it and names the missed notice."""
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    for seconds in (0, 9):  # also one written while this pass ran
        world.clock.advance(seconds)
        notices.deliver(context.pool, world.clock)
        assert (states(world), sent(frames)) == ([("red", "open", 0)], [])
    world.clock.advance(1)
    notices.deliver(context.pool, world.clock)
    assert (states(world), sent(frames)) == ([("red", "sent", 1)], [(BRANCH_RED, admin)])
    assert caplog.text.count("notice found by the sweep") == 1


@pytest.mark.parametrize("took", [1, 45])
def test_the_pass_that_wrote_a_notice_sends_it_without_a_warning(
    world: World, context: Any, frames: Heard, caplog: pytest.LogCaptureFixture, took: int
) -> None:
    admin = member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    world.clock.advance(took)
    notices.deliver(context.pool, world.clock, own)
    assert sent(frames) == [(BRANCH_RED, admin)]
    assert "notice found by the sweep" not in caplog.text


@pytest.mark.parametrize("counted", [False, True])
def test_one_notice_is_taken_at_a_time_whatever_the_plan(
    world: World, context: Any, owner: psycopg.Connection[Any], *, counted: bool
) -> None:
    """Also with statistics of one row, for which the planner joins by running the choice anew for each row."""
    member(world, "admin")
    for number, (branch, good, bad) in enumerate((("develop", "a", "b"), ("staging", "c", "d"), ("main", "e", "f"))):
        world.branch = branch
        world.green(good)
        broken(world, bad, good)
        if counted and number == 0:
            owner.execute("ANALYZE hub.core_branch_notice, hub.core_branch_red")
    world.clock.advance(10)
    for taken in range(1, 4):
        assert notices._taken(context.pool, world.clock, (), ()) is not None
        assert sorted(attempts for _, _, attempts in states(world)) == [0] * (3 - taken) + [1] * taken
    assert notices._taken(context.pool, world.clock, (), ()) is None


def test_an_end_that_cannot_be_written_holds_up_its_own_branch_alone(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.writer.execute("UPDATE hub.core_branch_notice SET attempts = 4, tried_at = %s", (world.clock(),))
    world.branch = "main"
    world.green("1")
    broken(world, "2", "1")
    world.clock.advance(10)
    tell, waiting = rules.tell_rows, list[Any]()

    def first_failing(connection: Any, rows: Sequence[Any]) -> None:
        if rows[0].ref.endswith(":develop"):
            waiting.append(states(world)[1])
            unsent(connection, rows)
        tell(connection, rows)

    def unwritten(*_: Any, **__: Any) -> None:
        raise RuntimeError("invented")

    monkeypatch.setattr(rules, "tell_rows", first_failing)
    monkeypatch.setattr(notices, "_audit", unwritten)
    notices.deliver(context.pool, world.clock)
    assert waiting == [("red", "open", 0)]  # no try of the other branch is counted before its turn
    assert states(world) == [("red", "open", 5), ("red", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin)]
    assert caplog.text.count("end of a try not written") == 1


def test_a_phase_over_before_its_notice_was_sent_sends_both_in_order(
    world: World, context: Any, frames: Heard, caplog: pytest.LogCaptureFixture
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    assert sent(frames) == []
    red_jobs.Passes().run(context)
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert caplog.text.count("notice found by the sweep") == 1  # the red one waited longer than a pass takes


def test_a_notice_that_cannot_be_sent_ends_after_five_tries(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.clock.advance(10)
    tries: list[int] = []

    def failing(connection: Any, rows: Sequence[Any]) -> None:
        tries.append(len(rows))
        unsent(connection, rows)

    monkeypatch.setattr(rules, "tell_rows", failing)
    passes = red_jobs.Passes()
    for attempt in range(1, 8):
        passes.run(context)
        passes.run(context)  # a second pass right behind it tries nothing
        assert states(world) == [("red", "open" if attempt < 5 else "failed", min(attempt, 5))]
        world.clock.advance(60)
    assert tries == [1] * 5
    assert audited(world) == [("red", "turned_red", "code", 1, "ok"), ("red", "undelivered", "code", 1, "failed")]
    assert caplog.text.count("notice given up") == 1
    assert heard(world, admin) == [(BRANCH_RED, "code", "develop")]  # still in the person's list


@pytest.mark.parametrize("attempts", [5, 6])
def test_a_process_that_ended_in_the_last_try_leaves_no_open_notice(
    world: World, context: Any, frames: Heard, attempts: int
) -> None:
    member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.writer.execute("UPDATE hub.core_branch_notice SET attempts = %s, tried_at = %s", (attempts, world.clock()))
    world.clock.advance(60)
    red_jobs.Passes().run(context)
    assert (states(world), sent(frames)) == ([("red", "failed", 6)], [])


@pytest.mark.parametrize("theirs_first", [False, True])
def test_a_pass_sends_its_own_notice_and_leaves_the_one_another_hub_wrote_meanwhile(
    world: World, context: Any, frames: Heard, caplog: pytest.LogCaptureFixture, *, theirs_first: bool
) -> None:
    """Both are written at the same moment, so their times do not say whose they are."""
    member(world, "admin")
    pushes = {"develop": ("a", "b"), "main": ("1", "2")}
    for branch, (good, bad) in pushes.items():
        world.branch = branch
        world.green(good)
        world.push(bad, good)
        world.check(bad, types="failure")
    world.clock.advance(60)
    written: dict[str, set[notices.Key]] = {}
    for branch in ("main", "develop") if theirs_first else ("develop", "main"):
        world.branch = branch
        with notices.collecting() as written[branch]:
            assert world.step()
    assert [len(own) for own in written.values()] == [1, 1]
    for branch, done in (("develop", 1), ("main", 2)):
        notices.deliver(context.pool, world.clock, written[branch])
        assert len(sent(frames)) == done
    assert "notice found by the sweep" not in caplog.text


def test_a_notice_another_hub_has_just_set_free_is_left_to_that_hub(
    world: World, context: Any, frames: Heard, caplog: pytest.LogCaptureFixture
) -> None:
    """The green one was written a minute ago and only waited: the hub that ended the red one sends it next. Only when
    that hub stopped in between another one does, ten seconds after the red one ended."""
    admin = member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    red = notices._taken(context.pool, world.clock, own, ())
    assert red is not None
    repaired(world, "c", "b")
    world.clock.advance(60)
    assert notices._try(context.pool, red, world.clock) == (red.red, notices.GREEN)
    for seconds in (0, 9):
        world.clock.advance(seconds)
        notices.deliver(context.pool, world.clock)
        assert states(world) == [("red", "sent", 1), ("green", "open", 0)]
    assert "notice found by the sweep" not in caplog.text
    world.clock.advance(1)
    notices.deliver(context.pool, world.clock)
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert caplog.text.count("notice found by the sweep") == 1


def test_a_try_has_its_own_time_however_long_the_one_before_it_took(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The first notice takes 31 s, and another hub looks between the second one's claim and its lock."""
    admin = member(world, "admin")
    with notices.collecting() as own:
        for branch, good, bad in (("develop", "a", "b"), ("main", "1", "2")):
            world.branch = branch
            world.green(good)
            broken(world, bad, good)
    trying, tries = notices._try, list[str]()

    def slow(pool: Any, notice: notices.Open, clock: Any) -> notices.Key | None:
        tries.append(notice.ref.rsplit(":", 1)[1])
        if tries == ["develop"]:
            world.clock.advance(31)
        else:
            notices.deliver(pool, clock)
        return trying(pool, notice, clock)

    monkeypatch.setattr(notices, "_try", slow)
    notices.deliver(context.pool, world.clock, own)
    assert tries == ["develop", "main"]
    assert (states(world), sent(frames)) == ([("red", "sent", 1)] * 2, [(BRANCH_RED, admin)] * 2)
    assert "try taken over" not in caplog.text


def test_a_pool_of_one_connection_is_enough_to_send(world: World, migrated_db: HubDatabase, frames: Heard) -> None:
    """The unread count is read on the connection that holds the notice."""
    admin = member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    with open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=1) as single:
        single.timeout = 1.0
        notices.deliver(single, world.clock, own)
    assert (states(world), sent(frames)) == ([("red", "sent", 1)], [(BRANCH_RED, admin)])


def test_a_count_the_database_refuses_leaves_the_end_of_the_last_try_to_be_written(
    world: World, context: Any, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(connection: Any, _people: Any) -> Any:
        return connection.execute("SELECT 1 / 0")

    member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.writer.execute("UPDATE hub.core_branch_notice SET attempts = 4, tried_at = %s", (world.clock(),))
    world.clock.advance(60)
    monkeypatch.setattr(push_store, "counted_of", refused)
    notices.deliver(context.pool, world.clock)
    assert (states(world), sent(frames)) == ([("red", "failed", 5)], [])


def test_the_frame_of_a_notice_says_when_its_sender_counted(world: World, context: Any, frames: Heard) -> None:
    """Its rows were committed before, so no hub that delivers it counts again. Red on the old state: no time."""
    people = {member(world, "admin"), member(world, "admin")}
    clock = "SELECT (extract(epoch FROM clock_timestamp()) * 1000000)::bigint"
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    ((before,),) = world.rows(clock)
    notices.deliver(context.pool, world.clock, own)
    ((after,),) = world.rows(clock)
    told_now = [item for item in frames.items() if item.frame == "notification"]
    assert {item.audience.id for item in told_now} == people
    assert [item.data["unread"] for item in told_now] == [1, 1]
    assert all(before <= item.data["counted_at"] <= after for item in told_now)


def test_a_try_begins_once_the_pool_gave_a_connection(
    world: World, context: Any, frames: Heard, caplog: pytest.LogCaptureFixture
) -> None:
    """The pool gives one after 29 s, and another hub looks 2 s later. Red on the old state: the try counted from before
    the wait, so the other hub took it over."""

    @contextmanager
    def late() -> Iterator[Any]:
        with context.pool.connection() as connection:
            world.clock.advance(29)
            yield connection

    admin = member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    mine = notices._taken(SimpleNamespace(connection=late), world.clock, own, ())
    assert mine is not None
    assert mine.tried_at == world.clock()
    world.clock.advance(2)
    notices.deliver(context.pool, world.clock)  # the other hub
    assert (states(world), sent(frames)) == ([("red", "open", 1)], [])
    assert notices._try(context.pool, mine, world.clock) is None  # nothing waited for it
    assert (states(world), sent(frames)) == ([("red", "sent", 1)], [(BRANCH_RED, admin)])
    assert "try taken over" not in caplog.text


def test_a_try_that_fails_slowly_is_not_repeated_in_its_round(
    world: World, context: Any, frames: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each try takes 31 s, longer than a failed one is left alone. Red on the old state: the round tried the first
    notice five times and gave it up, and the other branch waited for that."""
    admin, tell, asked = member(world, "admin"), rules.tell_rows, list[str]()
    with notices.collecting() as own:
        for branch, good, bad in (("develop", "a", "b"), ("main", "1", "2")):
            world.branch = branch
            world.green(good)
            broken(world, bad, good)

    def slow(connection: Any, rows: Sequence[Any]) -> None:
        asked.append(rows[0].ref.rsplit(":", 1)[1])
        if asked[-1] == "develop":
            world.clock.advance(31)
            unsent(connection, rows)
        tell(connection, rows)

    with monkeypatch.context() as failing:
        failing.setattr(rules, "tell_rows", slow)
        notices.deliver(context.pool, world.clock, own)
    assert asked == ["develop", "main"]
    assert (states(world), sent(frames)) == ([("red", "open", 1), ("red", "sent", 1)], [(BRANCH_RED, admin)])
    world.clock.advance(31)
    notices.deliver(context.pool, world.clock)  # a later round
    assert states(world) == [("red", "sent", 2), ("red", "sent", 1)]


def test_a_notice_another_hub_writes_behind_an_ended_one_is_left_to_it(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing waited when this round ended the red one; the green one comes a moment later. Red on the old state: the
    round took every later notice of the branch as its own, so one its writer had left behind was never logged."""
    admin, trying = member(world, "admin"), notices._try
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")

    def then_green(pool: Any, notice: notices.Open, clock: Any) -> notices.Key | None:
        freed = trying(pool, notice, clock)
        repaired(world, "c", "b")
        return freed

    with monkeypatch.context() as beside:
        beside.setattr(notices, "_try", then_green)
        notices.deliver(context.pool, world.clock, own)
    assert (states(world), sent(frames)) == ([("red", "sent", 1), ("green", "open", 0)], [(BRANCH_RED, admin)])
    world.clock.advance(10)
    notices.deliver(context.pool, world.clock)
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert caplog.text.count("notice found by the sweep") == 1


def test_an_end_waits_for_no_hub_that_writes_a_notice_and_waits_for_the_audit_chain(
    world: World, context: Any, frames: Heard, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Another hub writes its green notice and waits for the audit lock. Red on the old state: it had the turn of the
    branch meanwhile, so the red one could not go out. The end of the red one cannot see the green one, which its
    writer then finds free to go."""
    admin = member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    red = notices._taken(context.pool, world.clock, own, ())
    assert red is not None
    world.push("c", "b")
    world.check("c", types="success")
    now, branch = world.clock.advance(60), world.id()

    def other_hub() -> set[notices.Key]:
        with notices.collecting() as written, world.writer.transaction():
            assert store.step(world.writer, branch, now) is not None
        return written

    with ThreadPoolExecutor(max_workers=2) as threads:
        with owner.transaction():
            owner.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            writing = threads.submit(other_hub)
            until_waiting(owner, writing)
            assert not writing.done()
            assert threads.submit(notices._try, context.pool, red, world.clock).result(20) is None
            assert not writing.done()
            assert sent(frames) == [(BRANCH_RED, admin)]
        green = writing.result(20)
    assert states(world) == [("red", "sent", 1), ("green", "open", 0)]
    assert notices.deliver(context.pool, world.clock, green) == set()
    assert states(world) == [("red", "sent", 1), ("green", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert "notice found by the sweep" not in caplog.text


def test_the_writer_of_a_notice_waits_for_no_hub_that_ends_the_one_before_it(
    world: World, context: Any, frames: Heard, caplog: pytest.LogCaptureFixture
) -> None:
    """The other order: the hub that sends the red one has the turn and has not ended it yet. Red on the old state: the
    writer of the green one wrote neither the end of the phase nor its notice. The end then finds the green one."""
    admin = member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    red = notices._taken(context.pool, world.clock, own, ())
    assert red is not None
    world.push("c", "b")
    world.check("c", types="success")
    now, branch, green = world.clock.advance(60), world.id(), (red.red, notices.GREEN)

    def other_hub() -> set[notices.Key]:
        with notices.collecting() as written, world.writer.transaction():
            store.step(world.writer, branch, now)
        return written

    with ThreadPoolExecutor(max_workers=1) as threads:

        def clock() -> datetime:
            """The end asks for its time once it has the turn."""
            assert threads.submit(other_hub).result(20) == {green}
            return now

        assert notices._try(context.pool, red, clock) == green
    assert states(world) == [("red", "sent", 1), ("green", "open", 0)]
    assert notices.deliver(context.pool, world.clock, {green}) == set()
    assert states(world) == [("red", "sent", 1), ("green", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert "notice found by the sweep" not in caplog.text


def test_a_round_asks_for_the_turns_only_when_it_has_notices_of_its_own(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    member(world, "admin")
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    asked: list[str] = []

    @contextmanager
    def recorded(pool: Any) -> Iterator[Any]:
        with transaction(pool) as connection:

            def execute(query: str, params: Any) -> Any:
                asked.append(query)
                return connection.execute(query, params)

            yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(notices, "transaction", recorded)
    assert notices.deliver(context.pool, world.clock) == set()
    assert asked == [notices._CLAIM]
    asked.clear()
    monkeypatch.setattr(notices, "_try", lambda *_: None)
    assert notices.deliver(context.pool, world.clock, own) == set()
    assert asked == [notices._TURNS, notices._CLAIM, notices._CLAIM]


@pytest.fixture
def timed(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The delays of the wakes of the job for a later time, and those after which a pass asked for the next one."""
    found: list[float] = []

    def wake(_name: str, after: float = 0.0) -> bool:
        if after:
            found.append(after)
        return True

    def next_pass(name: str, seconds: float) -> None:
        assert name == red_jobs.JOB.name
        found.append(seconds)

    monkeypatch.setattr(told, "wake", wake)
    monkeypatch.setattr(red_jobs, "next_pass", next_pass)
    return found


def test_a_held_turn_uses_up_no_try_and_keeps_red_before_green(
    world: World,
    context: Any,
    frames: Heard,
    owner: psycopg.Connection[Any],
    *,
    timed: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One hub holds the turn for longer than there are tries. Each pass of another one comes back at once, asks for the
    next one soon and leaves the order as it is; a third hub leaves the notices to it."""
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    passes, branch = red_jobs.Passes(), world.id()
    waiting = [("red", "open", 0), ("green", "open", 0)]
    with ThreadPoolExecutor(max_workers=1) as threads, owner.transaction():
        assert owner.execute(notices._ORDER, (branch,)).fetchone() == (True,)
        for _ in range(7):
            threads.submit(passes.run, context).result(20)
            assert states(world) == waiting
            world.clock.advance(4)
            assert notices.deliver(context.pool, world.clock) == set()
    assert (timed, sent(frames)) == ([0.25, 0.5, 1.0, 2.0, 4.0, 4.0, 4.0], [])
    passes.run(context)  # woken without an announcement, and no sweep is due
    assert states(world) == [("red", "sent", 1), ("green", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert (len(timed), passes.back, passes.backs) == (7, set(), 0)
    assert caplog.text.count("notice found by the sweep") == 1  # the red one waited longer than a pass takes


def test_a_round_that_fails_forgets_no_notice_it_stepped_back_from(
    world: World,
    context: Any,
    frames: Heard,
    owner: psycopg.Connection[Any],
    *,
    timed: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pool gives no connection for the round after the one that stepped back. Red on the old state: the notice was
    forgotten, no next pass was asked for, and only the sweep sent it."""
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    passes, branch = red_jobs.Passes(), world.id()
    with ThreadPoolExecutor(max_workers=1) as threads, owner.transaction():
        assert owner.execute(notices._ORDER, (branch,)).fetchone() == (True,)
        threads.submit(passes.run, context).result(20)
    back = set(passes.back)
    assert (len(back), timed) == (1, [0.25])

    def fails(*_asked: Any) -> Any:
        raise RuntimeError("invented")

    with monkeypatch.context() as failing:
        failing.setattr(notices, "_taken", fails)
        for _ in range(2):
            with pytest.raises(RuntimeError, match="invented"):
                passes.run(context)
    assert (passes.back, timed, sent(frames)) == (back, [0.25, 0.5, 1.0], [])
    passes.run(context)  # no sweep is due
    assert states(world) == [("red", "sent", 1), ("green", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert (len(timed), passes.back, passes.backs) == (3, set(), 0)


def woken(world: World, context: Any, passes: red_jobs.Passes, seconds: float = 60) -> None:
    """A pass an event of the repository woke, in a thread, so one that waits fails the test; no sweep is due."""
    world.clock.advance(seconds)
    passes.swept_at = world.clock()
    told.announce([world.repo])
    with ThreadPoolExecutor(max_workers=1) as threads:
        threads.submit(passes.run, context).result(20)


def test_a_branch_that_flaps_while_its_turn_is_held_loses_no_phase_and_no_notice(
    world: World,
    context: Any,
    frames: Heard,
    owner: psycopg.Connection[Any],
    *,
    timed: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The branch turns green and then red again while another hub holds its turn. Red on the old state: the green
    verdict was rolled back, so the second red went on with the first phase, and two notices were never written."""
    admin = member(world, "admin")
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("b", "a")
    world.check("b", types="failure")
    woken(world, context, passes)
    assert sent(frames) == [(BRANCH_RED, admin)]
    with owner.transaction():
        assert owner.execute(notices._ORDER, (world.id(),)).fetchone() == (True,)
        world.push("c", "b")
        world.check("c", types="success")
        woken(world, context, passes)
        assert states(world) == [("red", "sent", 1), ("green", "open", 0)]
        world.push("d", "c")
        world.check("d", types="failure")
        woken(world, context, passes)
        assert states(world) == [("red", "sent", 1), ("green", "open", 0), ("red", "open", 0)]
        assert (len(passes.back), sent(frames)) == (2, [(BRANCH_RED, admin)])
    passes.run(context)  # the next pass asked for; no sweep is due
    assert states(world) == [("red", "sent", 1), ("green", "sent", 1), ("red", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin), (BRANCH_RED, admin)]
    assert world.rows("SELECT ended_at IS NULL FROM hub.core_branch_red ORDER BY since") == [(False,), (True,)]
    assert (timed, passes.back) == ([0.25, 0.5], set())
    assert "notice found by the sweep" not in caplog.text


def test_a_notice_written_behind_the_look_of_an_end_goes_out_with_the_next_short_pass(
    world: World,
    context: Any,
    frames: Heard,
    monkeypatch: pytest.MonkeyPatch,
    *,
    timed: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Another hub ends the red notice and has looked for one that waited (`_FREE`), but has not committed. The pass
    that writes the green one now still finds the red one open. Without the question for the turn nobody would send
    the green one before a sweep."""
    admin = member(world, "admin")
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    with notices.collecting() as own:
        broken(world, "b", "a")
    red = notices._taken(context.pool, world.clock, own, ())
    assert red is not None
    world.push("c", "b")
    world.check("c", types="success")
    ending, green = notices._end, (red.red, notices.GREEN)

    def then_written(connection: Any, notice: notices.Open, *, sent: bool, now: datetime) -> notices.Key | None:
        freed = ending(connection, notice, sent=sent, now=now)
        woken(world, context, passes)
        assert states(world) == [("red", "open", 1), ("green", "open", 0)]
        return freed

    with monkeypatch.context() as beside:
        beside.setattr(notices, "_end", then_written)
        assert notices._try(context.pool, red, world.clock) is None  # it missed the green one
    assert (states(world), sent(frames)) == ([("red", "sent", 1), ("green", "open", 0)], [(BRANCH_RED, admin)])
    assert (passes.back, timed) == ({green}, [0.25])
    world.clock.advance(0.25)
    passes.run(context)  # no sweep is due
    assert states(world) == [("red", "sent", 1), ("green", "sent", 1)]
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin)]
    assert (passes.back, timed) == (set(), [0.25])
    assert "notice found by the sweep" not in caplog.text


def test_a_notice_comes_soon_although_another_branch_used_up_the_retries(
    world: World, context: Any, frames: Heard, owner: psycopg.Connection[Any], *, timed: list[float]
) -> None:
    """`develop` is held for longer than its repository is taken again, and then `staging` turns red while another hub
    holds its turn. Red on the old state: the verdict on `staging` had no retry left and waited for the sweep."""
    admin = member(world, "admin")
    world.branch = "staging"
    world.green("1")
    world.branch = "develop"
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("b", "a")
    world.check("b", types="failure")
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        for _ in red_jobs.RETRIES:
            woken(world, context, passes)
        assert passes.busy[world.repo][0] == len(red_jobs.RETRIES)
        assert states(world) == []
        timed.clear()
        world.branch = "staging"
        world.push("2", "1")
        world.check("2", types="failure")
        with owner.transaction(force_rollback=True):  # its end lets go of the turn alone
            assert owner.execute(notices._ORDER, (world.id(),)).fetchone() == (True,)
            woken(world, context, passes)
        assert (states(world), sent(frames), timed) == ([("red", "open", 0)], [], [0.25])
        world.clock.advance(0.25)
        passes.run(context)  # no sweep is due
        assert (states(world), sent(frames), timed) == ([("red", "sent", 1)], [(BRANCH_RED, admin)], [0.25])


def test_a_verdict_is_written_without_the_turn_and_its_notice_goes_out_soon(
    world: World,
    context: Any,
    frames: Heard,
    owner: psycopg.Connection[Any],
    *,
    timed: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Another hub holds the turn of the branch that turns red. Red on the old state: the verdict waited as well."""
    admin = member(world, "admin")
    world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("b", "a")
    world.check("b", types="failure")
    with owner.transaction():
        assert owner.execute(notices._ORDER, (world.id(),)).fetchone() == (True,)
        woken(world, context, passes, 1)
    light = world.light()
    assert light is not None
    assert (light.state, states(world), passes.held) == ("red", [("red", "open", 0)], set())
    assert (timed, sent(frames)) == ([0.25], [])
    world.clock.advance(1)
    passes.run(context)  # the next pass asked for; no sweep is due
    assert (states(world), sent(frames), timed) == ([("red", "sent", 1)], [(BRANCH_RED, admin)], [0.25])
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert len(sent(frames)) == 1
    for line in ("no event announced it", "not judged", "notice found by the sweep"):
        assert line not in caplog.text


@pytest.mark.parametrize("how", ["raises", "refused", "stops"])
def test_a_failure_at_the_second_person_sends_nobody_anything_and_the_next_try_each_person_once(
    world: World, context: Any, frames: Heard, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """All frames go in one call. The first person's is handed to the transaction already when the second one's fails,
    is refused by the database, or the process stops there: it goes back with it."""
    people = sorted(member(world, "admin") for _ in range(2))
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")
    asked: list[list[UUID | None]] = []

    def second_failing(connection: Any, items: Sequence[Published]) -> None:
        asked.append([item.audience.id for item in items])
        tell_all(connection, items[:1])
        if how == "refused":
            connection.execute("SELECT 1 / 0")
        raise Stopped if how == "stops" else RuntimeError("invented")

    with monkeypatch.context() as failing:
        failing.setattr(rules, "tell_all", second_failing)
        with pytest.raises(Stopped) if how == "stops" else nullcontext():
            notices.deliver(context.pool, world.clock, own)
    assert asked == [people]
    assert (states(world), sent(frames)) == ([("red", "open", 1)], [])
    world.clock.advance(60)
    for _ in range(2):  # another hub, and one more round
        notices.deliver(context.pool, world.clock)
    assert (states(world), sent(frames)) == ([("red", "sent", 2)], [(BRANCH_RED, person) for person in people])
    assert [heard(world, person) for person in people] == [[(BRANCH_RED, "code", "develop")]] * 2


@pytest.mark.parametrize("committed", [True, False])
def test_a_process_that_stops_around_the_commit_sends_the_notice_once(
    world: World, context: Any, frames: Heard, monkeypatch: pytest.MonkeyPatch, *, committed: bool
) -> None:
    """Right after the commit that writes `sent` the browsers of both people have the frame at every hub; right before
    it nobody has, and another hub sends it. Red on the old state: the frames went out beside that commit."""
    people = sorted(member(world, "admin") for _ in range(2))
    tell, told_now = rules.tell_rows, list[bool]()
    world.green("a")
    with notices.collecting() as own:
        broken(world, "b", "a")

    def telling(connection: Any, rows: Sequence[Any]) -> None:
        tell(connection, rows)
        told_now.append(True)

    @contextmanager
    def stops(pool: Any) -> Iterator[Any]:
        with transaction(pool) as connection:
            yield connection
            if told_now and not committed:
                raise Stopped
        if told_now:
            raise Stopped

    with monkeypatch.context() as ending:
        ending.setattr(rules, "tell_rows", telling)
        ending.setattr(notices, "transaction", stops)
        with pytest.raises(Stopped):
            notices.deliver(context.pool, world.clock, own)
    once = [(BRANCH_RED, person) for person in people]
    assert states(world) == [("red", "sent" if committed else "open", 1)]
    assert sent(frames) == (once if committed else [])
    world.clock.advance(60)
    notices.deliver(context.pool, world.clock)  # another hub
    assert (states(world), sent(frames)) == ([("red", "sent", 1 if committed else 2)], once)


# --- the reference ---


@pytest.mark.parametrize("named", [BRANCH_RED, BRANCH_GREEN])
@pytest.mark.parametrize(
    "changed",
    [
        {"red": "1"},
        {"causes": "code,code"},
        {"causes": "future"},
        {"repo": "core"},
        {"repo": "invented-org/co re"},
        {"branch": ""},
        {"branch": "a b"},
        {"branch": "a\u202eb"},
        {"branch": "x" * 256},
        {"branch": "a:b"},
    ],
)
def test_a_reference_of_another_form_has_no_detail_and_opens_the_organization(
    changed: dict[str, str], named: str
) -> None:
    parts = {"red": ORG, "causes": "code,rows", "repo": "invented-org/core", "branch": "release/1.2"}
    kind = KINDS[named]
    assert kind.target is not None
    good = ":".join(parts.values())
    assert kind.detail(good) == {**parts, "causes": ["code", "rows"]}
    assert kind.target(ORG, good) == {"kind": "repo_branches", "org": ORG, "owner": "invented-org", "name": "core"}
    other = ":".join((parts | changed).values())
    assert kind.detail(other) is None
    assert kind.target(ORG, other) == {"kind": "org", "org": ORG}
    for ref, answered in ((good, good), (other, None)):
        row = rules.Notification(uuid7(), uuid7(), named, UUID(ORG), None, None, ref, FIXED_NOW, None)
        assert row.to_json()["ref"] == answered
        contracts = contracts_registry()
        contracts.validate(
            "api/notifications-list.response.json", {"notifications": [row.to_json()], "next_before": None}
        )
        contracts.validate("ws/sse/frame.json", {"event": "notification", "data": row.frame()})
