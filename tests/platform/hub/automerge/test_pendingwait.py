"""A pull request whose checks still run is not built for every step of a check
(`agent_hub.automerge.pendingwait`, `hubfacts._waits`, ADR-2939, amendment of 2027-01-02), and everything else that
changes it is built at once.

Red on the old state: every step of a check moved `changed_at`, and each one was a build that asked GitHub.

The scene is the one of `test_hubfacts_unchanged`: the real passes of builds against one state of GitHub, its
deliveries in the mirror and the reader's rows."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from agent_hub.automerge import buildhours, hubfacts, mirrored, pendingwait
from agent_hub.db import migrate
from agent_hub.deliveryledger import ledger
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge.test_hubfacts_requests import BASE, HEAD, NUMBER, Desk, stored
from tests.platform.hub.automerge.test_hubfacts_unchanged import NEXT, Lane, label
from tests.platform.hub.automerge.test_mirrored import HUMAN, STATES, Scene, at
from tests.platform.hub.ghmirror import test_checks as checks

__all__ = ["stored"]
AT = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
KEY = (uuid4(), 7)
ROW = pendingwait.Scene(pendingwait.PENDING, HEAD, "row", BASE, False)
HELD = mirrored.Mirrored(None, KEY[0], 1, "owner/name", KEY[1], 1, HEAD, False, 0, "digest", AT, apart="apart")
CONTEXT = SimpleNamespace(config=SimpleNamespace(features=None))
REQUESTED = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    " idempotency_key, state, created_at, updated_at) SELECT gen_random_uuid(), r.org_id, gen_random_uuid(),"
    " r.full_name, p.number, 'develop', p.head_sha, 'hub', 'auto_merge', 'key-00001', 'queued', now(), now()"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id WHERE r.id = %s"
)
"""A live merge request of the scene's pull request, as `test_hubfacts_requests` writes it."""
TRIGGER = re.compile(r"CREATE (?:OR REPLACE )?FUNCTION hub\.core_pull_changed\(\).*?\$\$(.*?)\$\$", re.DOTALL)
"""The body of the trigger's function in a migration that defines it."""


@pytest.fixture(autouse=True)
def fresh_memory() -> None:
    TOLD.clear()
    hubfacts.reset()


# ------------------------------------------------------------------------------------------------ the rule alone


def test_the_wait_is_what_makes_a_later_build_provable() -> None:
    assert pendingwait.WAIT_S == mirrored.PROVEN_S + ledger.PASS_SECONDS
    assert min(hubfacts.LATE_S, hubfacts.REBUILD_S, hubfacts.MAX_AGE_S) > pendingwait.WAIT_S


def test_the_row_leaves_out_exactly_the_columns_the_trigger_does() -> None:
    """`pendingwait.ROW_APART` against the newest migration that defines `hub.core_pull_changed()`, which names the
    columns once for the new row and once for the old one."""
    migrations = sorted(Path(migrate.__file__).with_name("migrations").glob("*.sql"))
    bodies = [found[1] for path in migrations if (found := TRIGGER.search(path.read_text(encoding="utf-8")))]
    lists = [re.findall(r"'(\w+)'", names) for names in re.findall(r"- ARRAY\[(.*?)\]", bodies[-1], re.DOTALL)]
    assert [sorted(names) for names in lists] == [sorted(pendingwait.ROW_APART)] * 2


def test_a_ground_needs_every_witness() -> None:
    found = pendingwait.ground("inputs", ROW, HELD, AT)
    assert found is not None
    assert found == pendingwait.Ground("inputs", pendingwait.PENDING, HEAD, "row", BASE, "apart", AT)
    assert found.until() == AT + timedelta(seconds=pendingwait.WAIT_S)
    assert pendingwait.ground("inputs", None, HELD, AT) is None
    assert pendingwait.ground("inputs", replace(ROW, tip=None), HELD, AT) is None
    assert pendingwait.ground("inputs", ROW, None, AT) is None
    assert pendingwait.ground("inputs", ROW, replace(HELD, apart=""), AT) is None


def later(seconds: float = 30, **changes: Any) -> pendingwait.Ground | None:
    found = pendingwait.ground("inputs", ROW, HELD, AT + timedelta(seconds=seconds))
    return None if found is None else replace(found, **changes)


def test_only_checks_changed_while_every_witness_is_the_same_and_the_checks_run() -> None:
    last = pendingwait.ground("inputs", ROW, HELD, AT)
    assert last is not None
    assert pendingwait.only_checks(last, later())
    assert pendingwait.only_checks(last, later(pendingwait.WAIT_S - 1))
    assert not pendingwait.only_checks(last, later(pendingwait.WAIT_S))
    assert not pendingwait.only_checks(None, later())
    assert not pendingwait.only_checks(last, None)
    others = {"inputs": "other", "sha": NEXT, "row": "other", "tip": NEXT, "apart": "other"}
    for name, value in others.items():
        change: dict[str, Any] = {name: value}
        assert not pendingwait.only_checks(last, later(**change)), change
    for state in ("success", "failure", "none"):
        assert not pendingwait.only_checks(last, later(ci=state)), state
        # a head whose checks had ended and run again is built as well
        assert not pendingwait.only_checks(replace(last, ci=state), later()), state


def test_a_wait_holds_until_its_time_and_ends_with_the_next_build() -> None:
    waits = pendingwait.Waits()
    last = pendingwait.ground("inputs", ROW, HELD, AT)
    assert last is not None
    waits.wait(KEY, AT, last.until())  # nothing is known of its last build: no wait
    assert (waits.waiting(AT), waits.count) == ({}, 0)
    waits.built(KEY, last)
    assert waits.of(KEY) == last
    waits.wait(KEY, AT, last.until())
    assert (waits.waiting(AT), waits.count) == ({KEY: AT}, 1)
    assert waits.waiting(last.until() - timedelta(seconds=1)) == {KEY: AT}
    assert waits.waiting(last.until()) == {}
    assert waits.waiting(AT) == {}  # a wait that ended is forgotten
    waits.wait(KEY, AT, last.until())
    waits.built(KEY, None)
    assert (waits.of(KEY), waits.waiting(AT), waits.count) == (None, {}, 2)
    waits.built(KEY, last)
    waits.wait(KEY, AT, last.until())
    waits.clear()
    assert (waits.of(KEY), waits.waiting(AT), waits.count) == (None, {}, 0)


def test_the_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pendingwait, "KEPT_MAX", 2)
    waits = pendingwait.Waits()
    last = pendingwait.ground("inputs", ROW, HELD, AT)
    assert last is not None
    keys = [(uuid4(), number) for number in range(3)]
    for key in keys:
        waits.built(key, last)
        waits.wait(key, AT, last.until())
    assert [waits.of(key) is None for key in keys] == [True, False, False]
    assert waits.waiting(AT) == dict.fromkeys(keys[1:], AT)


# ------------------------------------------------------------------------------------------------ a taken pull request


def taken(seconds: float = 30, trigger: str = buildhours.CHANGED, **more: Any) -> Any:
    when = AT + timedelta(seconds=seconds)
    pull = hubfacts.Due(KEY[0], KEY[1], "owner/name", when, trigger=trigger)
    return hubfacts._Job(pull, uuid4(), False, (), when, **{"held": HELD, "scene": ROW, **more})


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> None:
    """The last build of the pull request, taken at `AT`."""
    monkeypatch.setattr(hubfacts, "_inputs", lambda _context, _job: "inputs")
    pendingwait.WAITS.built(KEY, pendingwait.ground("inputs", ROW, HELD, AT))


@pytest.mark.usefixtures("built")
def test_a_step_of_a_check_is_no_build_and_counts_as_none() -> None:
    state, job = hubfacts._Pass(), taken()
    with buildhours.measured(buildhours.READY, job.pull.trigger):
        assert hubfacts._waits(CONTEXT, state, job)
    assert state.waited == 1
    assert buildhours.BUILDS.drain() == {}
    assert pendingwait.WAITS.waiting(job.at) == {KEY: job.pull.source_read_at}
    assert pendingwait.WAITS.waiting(AT + timedelta(seconds=pendingwait.WAIT_S)) == {}


NEVER: dict[str, Callable[[], tuple[Any, bool]]] = {
    "asked for once more": lambda: (taken(), True),
    "a new head": lambda: (taken(trigger=buildhours.MOVED), False),
    "a retry": lambda: (taken(trigger=buildhours.RETRY), False),
    "aged facts": lambda: (taken(trigger=buildhours.AGED), False),
    "a renewal": lambda: (taken(trigger=buildhours.RENEWAL), False),
    "the mirror's switches are off": lambda: (taken(scene=None), False),
    "a merge or a release waits": lambda: (taken(scene=replace(ROW, awaited=True)), False),
    "the mirror does not hold it": lambda: (taken(held=None), False),
    "the mirror holds another head": lambda: (taken(held=replace(HELD, sha=NEXT)), False),
    "the row changed": lambda: (taken(scene=replace(ROW, row="other")), False),
    "the base moved": lambda: (taken(scene=replace(ROW, tip=NEXT)), False),
    "a comment, a review or a draft event": lambda: (taken(held=replace(HELD, apart="other")), False),
    "the checks ended": lambda: (taken(scene=replace(ROW, ci="success")), False),
    "a check failed": lambda: (taken(scene=replace(ROW, ci="failure")), False),
    "the time passed": lambda: (taken(pendingwait.WAIT_S), False),
}


@pytest.mark.usefixtures("built")
@pytest.mark.parametrize("name", NEVER)
def test_everything_else_is_built_at_once(name: str) -> None:
    state = hubfacts._Pass()
    job, asked = NEVER[name]()
    with buildhours.measured(buildhours.READ, job.pull.trigger) as build:
        assert not hubfacts._waits(CONTEXT, state, job, asked=asked)
    assert (state.waited, build.counted, pendingwait.WAITS.waiting(job.at)) == (0, True, {})


def test_a_pull_request_without_a_known_build_is_built(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hubfacts, "_inputs", lambda _context, _job: "inputs")
    assert not hubfacts._waits(CONTEXT, hubfacts._Pass(), taken())


@pytest.mark.usefixtures("built")
def test_a_second_process_without_the_last_build_builds_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The memory is the process's: one that does not know the last build takes the same step for a build."""
    assert hubfacts._waits(CONTEXT, hubfacts._Pass(), taken())
    state, job, other = hubfacts._Pass(), taken(), pendingwait.Waits()
    monkeypatch.setattr(pendingwait, "WAITS", other)
    with buildhours.measured(buildhours.READ, job.pull.trigger) as build:
        assert not hubfacts._waits(CONTEXT, state, job)
    assert (state.waited, build.counted, other.count, other.waiting(job.at)) == (0, True, 0, {})


def test_the_calls_log_what_they_left_to_wait(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="agent_hub.automerge")
    hubfacts._waited(buildhours.READY, hubfacts._Pass())
    assert caplog.messages == []
    hubfacts._waited(buildhours.READY, hubfacts._Pass(waited=2))
    assert caplog.messages == ["pulls.ready waited=2: only checks changed while they run"]


def test_outside_a_build_nothing_is_left_uncounted() -> None:
    buildhours.uncounted()  # no build runs in this context
    with buildhours.measured(buildhours.READ, buildhours.CHANGED):
        pass
    assert len(buildhours.BUILDS.drain()) == 1


# ------------------------------------------------------------------------------------------------ the real passes


def running(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Lane:
    """A pull request whose check runs, with facts that stand: the first build asks before the base's tip settled."""
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    twice(lane)
    return lane


def twice(lane: Lane, *, told: bool = False) -> None:
    lane.due()
    lane.build(told=told)
    lane.due(pendingwait.WAIT_S)  # sooner, the second one would wait
    lane.build(told=told)


def passed(lane: Lane, *, told: bool = False) -> tuple[int, int]:
    """One pass of a job: the builds it kept and every request it sent."""
    before, org = lane.github.asked, {lane.stored.repo: lane.stored.desk.org}
    run: Any = hubfacts.build_told if told else hubfacts.build_due
    kept = asyncio.run(run(lane.stored.context, lane.github, org))
    return kept, lane.github.asked - before


def step(lane: Lane, status: str = "queued", seconds: float = 30) -> None:
    """A second check of the head takes a step, and the reader's row follows it."""
    minute = 3 if status == "queued" else 4
    lane.stored.deliver(("check_run", checks.run(2, status, minute, name="test")))
    lane.scene.reader(ci="pending", ci_counts='{"pending": 2}')
    lane.due(seconds)


def comment(lane: Lane) -> None:
    """One comment more, delivered and counted by the reader."""
    more = {**HUMAN, "id": 90, "created_at": at(5), "updated_at": at(5)}
    issue = {"number": NUMBER, "state": "open", "pull_request": {"url": "https://example.invalid"}}
    lane.stored.deliver(("issue_comment", {"action": "created", "issue": issue, "comment": more}))
    lane.scene.reader(comments=len(lane.scene.state.comments) + 1)


def read(lane: Lane, number: int = NUMBER) -> pendingwait.Scene | None:
    with lane.stored.desk.hub.pool.connection() as connection:
        return pendingwait.scene(connection, hubfacts._SCENE, lane.stored.repo, number)


def test_the_scene_is_the_reader_s_row_without_its_checks(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    first = read(lane)
    assert first is not None
    assert (first.ci, first.sha, first.tip, first.awaited) == (pendingwait.PENDING, HEAD, BASE, False)
    lane.scene.reader(ci="failure", ci_counts='{"failure": 1}')
    lane.changed()
    assert read(lane) == replace(first, ci="failure")
    lane.scene.reader(title="Another title")
    other = read(lane)
    assert other is not None
    assert other.row != first.row
    lane.branch("develop", NEXT)
    assert read(lane) == replace(other, tip=NEXT)
    lane.scene.execute(REQUESTED, str(lane.stored.repo))
    assert read(lane) == replace(other, tip=NEXT, awaited=True)
    assert read(lane, NUMBER + 1) is None


def test_the_mirror_s_rows_apart_from_the_checks_follow_no_check(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    before = lane.scene.held()
    assert before.apart
    stored.deliver(("check_run", checks.run(2, "queued", 3, name="test")))
    lane.scene.reader(ci="pending", ci_counts='{"pending": 2}')
    after = lane.scene.held()
    assert (after.apart, after.digest == before.digest) == (before.apart, False)
    comment(lane)
    assert lane.scene.held().apart not in ("", before.apart)
    lane.scene.reader(comments=99)  # more than the mirror holds: its list is not sure
    assert lane.scene.held().apart == ""


@pytest.mark.parametrize("told", [False, True])
def test_the_steps_of_a_running_check_cost_one_build_per_wait(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    lane.scene.reader(review1_on_head=True, review1_result="no_defect")  # what the job of the events builds
    twice(lane, told=told)
    buildhours.BUILDS.drain()
    key = (lane.stored.repo, NUMBER)
    step(lane)
    TOLD.tell([key])
    assert passed(lane, told=told) == (0, 0)
    assert (pendingwait.WAITS.count, TOLD.known() if told else {}) == (1, {})
    assert passed(lane, told=told) == (0, 0)  # left out of the due ones, not judged again
    assert pendingwait.WAITS.count == 1
    step(lane, "in_progress", seconds=1)  # the next step: judged again, on the hub's own rows alone
    assert passed(lane, told=told) == (0, 0)
    assert pendingwait.WAITS.count == 2
    assert buildhours.BUILDS.drain() == {}  # none of them is a build
    lane.scene.clock.advance(pendingwait.WAIT_S)
    lane.scene.healthy(ahead=0)
    lane.stored.reconciled(lane.scene.clock())
    assert passed(lane, told=told)[0] == 1
    assert len(buildhours.BUILDS.drain()) == 1
    assert pendingwait.WAITS.waiting(lane.scene.clock()) == {}


CHANGES: dict[str, Callable[[Lane], object]] = {
    "a comment": comment,
    "a label": label,
    "a review": lambda lane: lane.scene.reader(review1_on_head=True, review1_result="no_defect"),
    "a push to the base": lambda lane: lane.branch("develop", NEXT),
    "the checks ended": lambda lane: lane.scene.reader(ci="success", ci_counts='{"success": 2}'),
    "a check failed": lambda lane: lane.scene.reader(ci="failure", ci_counts='{"pending": 1, "failure": 1}'),
}


@pytest.mark.parametrize("name", CHANGES)
def test_every_other_change_is_built_at_once(stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    CHANGES[name](lane)
    lane.due(1)
    assert passed(lane)[0] == 1


def due_now(lane: Lane) -> list[int]:
    now = lane.scene.clock()
    with lane.stored.desk.hub.pool.connection() as connection:
        found = hubfacts.due(connection, now, repos=[lane.stored.repo], waits=pendingwait.WAITS.waiting(now))
    return [pull.number for pull in found]


def test_a_merge_request_ends_the_wait_without_a_change(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    assert due_now(lane) == []
    lane.scene.execute(REQUESTED, str(lane.stored.repo))
    assert due_now(lane) == [NUMBER]


def test_a_build_asked_for_once_more_does_not_wait(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["running"]), monkeypatch)
    lane.scene.reader(review1_on_head=True, review1_result="no_defect")
    twice(lane, told=True)
    step(lane)
    assert passed(lane, told=True) == (0, 0)
    assert TOLD.again((lane.stored.repo, NUMBER))  # the first one is due at once
    assert passed(lane, told=True)[0] == 1


def test_a_process_that_starts_builds_what_the_one_before_left_to_wait(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane = running(stored, monkeypatch)
    step(lane)
    assert passed(lane) == (0, 0)
    hubfacts.reset()  # the memories of a process that starts
    assert passed(lane)[0] == 1


def test_a_failed_build_leaves_nothing_to_wait_on(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = running(stored, monkeypatch)
    key = (lane.stored.repo, NUMBER)
    assert pendingwait.WAITS.of(key) is not None
    pendingwait.WAITS.built(key, None)  # as `_build_one` does after a build that failed or is not sure
    step(lane)
    assert passed(lane)[0] == 1
    assert pendingwait.WAITS.count == 0
