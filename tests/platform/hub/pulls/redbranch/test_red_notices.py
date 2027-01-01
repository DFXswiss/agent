"""The two notices of a red phase on a real PostgreSQL (ADR-4979, `agent_hub.pulls.redbranch.notices`): who is told,
that each is told once whatever follows, and that sending one ends after a bounded number of tries."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.notifications import rules
from agent_hub.pulls import sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.notification_kinds import BRANCH_GREEN, BRANCH_RED, KINDS
from agent_hub.pulls.redbranch import jobs as red_jobs
from agent_hub.pulls.redbranch import notices, store, told
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub.pulls.redbranch.support import MAX_AGE, World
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
def frames() -> Iterator[MemoryPublisher]:
    found = MemoryPublisher()
    previous = set_publisher(found)
    try:
        yield found
    finally:
        set_publisher(previous)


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


def responsible(world: World, number: int, owner: UUID) -> None:
    """A task of `owner` is responsible for the pull request `number`, which the hub knows already."""
    task, now = uuid4(), world.clock()
    world.writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
        (task, ORG, uuid4(), owner, now, now, now),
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


def sent(frames: MemoryPublisher) -> list[tuple[str, UUID]]:
    """The notices the browsers got, with the person of each."""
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


def test_a_branch_the_hub_no_longer_follows_is_not_told_as_green(
    world: World, context: Any, frames: MemoryPublisher
) -> None:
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


def test_nobody_to_tell_is_audited_and_ends_there(world: World, context: Any, frames: MemoryPublisher) -> None:
    world.green("a")
    broken(world, "b", "a")
    red_jobs.Passes().run(context)
    repaired(world, "c", "b")
    assert states(world) == [("red", "none", 0)]
    assert audited(world) == [("red", "turned_red", "code", 0, "ok")]
    assert sent(frames) == []


# --- sending ---


def test_an_announced_repository_is_told_at_once_between_two_sweeps(
    world: World, context: Any, frames: MemoryPublisher
) -> None:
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
    world: World, context: Any, frames: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The figure `blocked` is stored behind the verdicts; its failing holds back no notice of a committed phase."""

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
    with pytest.raises(RuntimeError, match="invented"):
        passes.run(context)
    assert sent(frames) == [(BRANCH_RED, admin)]
    assert states(world) == [("red", "sent", 1)]


def test_a_notice_whose_sending_raises_is_tried_again(
    world: World,
    context: Any,
    frames: MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def raising(_rows: Sequence[Any], _pool: Any) -> bool:
        raise RuntimeError("invented")

    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    with monkeypatch.context() as failing:
        failing.setattr(rules, "publish_rows", raising)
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
    frames: MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    *,
    failures: int,
    state: str,
    attempts: int,
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    publish, asked = rules.publish_rows, list[str]()

    def first_failing(rows: Sequence[Any], pool: Any) -> bool:
        asked.append(rows[0].kind)
        return len(asked) > failures and publish(rows, pool)

    monkeypatch.setattr(rules, "publish_rows", first_failing)
    for attempt in range(1, attempts):
        red_jobs.Passes().run(context)
        assert states(world) == [("red", "open", attempt), ("green", "open", 0)]
        world.clock.advance(60)
    red_jobs.Passes().run(context)
    assert asked == [BRANCH_RED] * attempts + [BRANCH_GREEN]
    assert states(world) == [("red", state, attempts), ("green", "sent", 1)]
    assert sent(frames)[-1] == (BRANCH_GREEN, admin)


def test_the_notices_of_a_branch_that_flapped_unsent_go_out_in_their_order(
    world: World, context: Any, frames: MemoryPublisher
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    repaired(world, "c", "b")
    broken(world, "d", "c")
    red_jobs.Passes().run(context)
    assert sent(frames) == [(BRANCH_RED, admin), (BRANCH_GREEN, admin), (BRANCH_RED, admin)]


def test_a_restart_and_a_second_job_send_nothing_again(world: World, context: Any, frames: MemoryPublisher) -> None:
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


def test_a_notice_another_job_holds_is_left_to_it(world: World, context: Any, frames: MemoryPublisher) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    with world.writer.transaction():
        world.writer.execute("SELECT 1 FROM hub.core_branch_notice FOR UPDATE")
        notices.deliver(context.pool, world.clock())
        assert sent(frames) == []
    notices.deliver(context.pool, world.clock())
    assert sent(frames) == [(BRANCH_RED, admin)]


def test_a_phase_over_before_its_notice_was_sent_sends_both_in_order(
    world: World, context: Any, frames: MemoryPublisher, caplog: pytest.LogCaptureFixture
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
    frames: MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    tries: list[int] = []

    def failing(rows: Sequence[Any], _pool: Any) -> bool:
        tries.append(len(rows))
        return False

    monkeypatch.setattr(rules, "publish_rows", failing)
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
    world: World, context: Any, frames: MemoryPublisher, attempts: int
) -> None:
    member(world, "admin")
    world.green("a")
    broken(world, "b", "a")
    world.writer.execute("UPDATE hub.core_branch_notice SET attempts = %s, tried_at = %s", (attempts, world.clock()))
    world.clock.advance(60)
    red_jobs.Passes().run(context)
    assert (states(world), sent(frames)) == ([("red", "failed", 6)], [])


# --- the reference ---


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
def test_a_reference_of_another_form_has_no_detail_and_opens_the_organization(changed: dict[str, str]) -> None:
    parts = {"red": ORG, "causes": "code,rows", "repo": "invented-org/core", "branch": "release/1.2"}
    kind = KINDS[BRANCH_RED]
    assert kind.target is not None
    good = ":".join(parts.values())
    assert kind.detail(good) == {**parts, "causes": ["code", "rows"]}
    assert kind.target(ORG, good) == {"kind": "repo_branches", "org": ORG, "owner": "invented-org", "name": "core"}
    other = ":".join((parts | changed).values())
    assert kind.detail(other) is None
    assert kind.target(ORG, other) == {"kind": "org", "org": ORG}
