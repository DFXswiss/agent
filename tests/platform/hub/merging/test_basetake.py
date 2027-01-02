"""U-HUB-merging (ADR-1660 section 4, "The base is taken in"): the hub takes the base into a finished pull request whose
light checks did not see the newest commit of the base, once per head and base tip, and merges the new head.

`World` plays GitHub and the hub's pull reader: a base branch with the files each of its commits changed, pull requests
with their files, heads and parents, a build of the facts of every open one, and the base merge itself. Whenever the
executor merges, it checks what the rule promises: the merged head contains the base as it is."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import basestate, store
from agent_hub.automerge.rules import checks as check_rules
from agent_hub.coordinator import noted
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import basetake, basewait, executor, policy, requests, signals
from agent_hub.merging.github_writer import SCOPE_UNKNOWN, WriterError
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import (
    Engine,
    Writer,
    ask,
    grant,
    involve,
    merged_in_facts,
    pull,
    repo_id,
    set_pull,
)
from tests.platform.hub.merging.test_executor import row_of, running, state
from tests.platform.hub.tasks.support import audit_rows

STEP = 11
"""Seconds between two passes here: more than `executor.FACTS_RECHECK_SECONDS`."""
AUTHOR = "dfx-agent[bot]"


def sha(*parts: object) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:40]


@dataclass
class Pull:
    """A pull request at GitHub: `seen` is the base commit its head contains (an index of `World.log`)."""

    number: int
    files: frozenset[str]
    head: str
    seen: int
    author: str
    parents: list[str] = field(default_factory=lambda: [sha("somebody's commit")])
    verified: bool = True
    fork: bool = False
    many: bool = False
    readable: bool = True
    open: bool = True
    rules: str = "none"
    red: bool = False


class World:
    """GitHub, the reader and the engine around the executor (module docstring)."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.checkpoints = checkpoints
        self.hub, self.desk = checkpoints.outbox.hub, checkpoints.outbox.desk
        self.log: list[tuple[str, frozenset[str]]] = [(sha("base", 0), frozenset())]
        self.pulls: dict[int, Pull] = {}
        self.calls: list[tuple[int, str, str, int]] = []
        self.answer: Callable[[], str | None] = lambda: None
        self.minting: Callable[[], object] = lambda: None
        """What happens while the provider mints the token of a base merge."""
        self.reader_sees = True
        self.engine, self.writer = Engine(), Writer(during=self._merged)
        policy.configure(assessor=self.engine)
        basetake.SENDER[0] = self.send
        self.desk.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, read_at)"
            " VALUES (%s, %s, %s, 'develop', %s, %s, %s)",
            uuid7(),
            self.desk.org,
            repo_id(checkpoints),
            self.hub.clock(),
            self.tip,
            self.hub.clock(),
        )

    @property
    def tip(self) -> str:
        return self.log[-1][0]

    def open(self, number: int, *files: str, author: str = AUTHOR, **values: Any) -> Pull:
        """A pull request whose head contains the base as it is now."""
        made = Pull(number, frozenset(files), sha("head", number), len(self.log) - 1, author, **values)
        self.pulls[number] = made
        pull(self.checkpoints, number, head=made.head, read=self.hub.clock())
        set_pull(self.checkpoints, number, author=author, ci="success")
        return made

    def push(self, *files: str, seen: bool = True) -> None:
        """A commit on the base that changes `files`; the reader learns it unless `seen` is false (a lost event)."""
        self.move(sha("base", len(self.log)), *files, seen=seen)

    def move(self, tip: str, *files: str, seen: bool = True) -> None:
        """The base is at `tip` now, a commit it was at before or a new one (`push`)."""
        self.log.append((tip, frozenset(files)))
        if seen:
            self.desk.execute(
                "UPDATE hub.core_branch SET head_sha = %s, read_at = %s WHERE repo_id = %s AND name = 'develop'",
                self.tip,
                self.hub.clock(),
                repo_id(self.checkpoints),
            )

    def contains(self, found: Pull) -> bool:
        """Whether the head contains the base as it is."""
        return self.log[found.seen][0] == self.tip

    def common(self, found: Pull) -> list[str]:
        """The files of the pull request the base changed after the state its head contains."""
        if self.contains(found):
            return []
        changed: set[str] = set()
        for _tip, files in self.log[found.seen + 1 :]:
            changed |= files
        return sorted(found.files & changed)

    def _merged(self) -> None:
        """GitHub merges the head the writer sent: the pull request is closed and the base moves by its files."""
        head = self.writer.calls[-1][1]
        [found] = [each for each in self.pulls.values() if each.head == head]
        if not found.many:
            assert self.contains(found), f"#{found.number} merged on checks that never saw the newest base"
        found.open = False
        self.hub.clock.advance(1)
        self.push(*found.files, seen=self.reader_sees)
        set_pull(self.checkpoints, found.number, state="merged")

    def send(self, call: basetake.Call, check: Callable[[], None]) -> str | None:
        """The sender: the token (`minting`) and the check right before the send, then `answer` (a refusal, or an
        exception for a lost call), then GitHub's base merge."""
        self.minting()
        check()
        self.calls.append((call.number, call.head_sha, call.base_tip, call.round))
        refused = self.answer()
        if refused is None:
            self.take_in(call.number)
        return refused

    def take_in(self, number: int) -> None:
        found = self.pulls[number]
        self.new_head(number, sha("merge", found.head, self.tip), [found.head, self.tip], seen=len(self.log) - 1)

    def new_head(self, number: int, head: str, parents: list[str], *, seen: int | None = None) -> None:
        found = self.pulls[number]
        found.head, found.parents = head, parents
        found.seen = found.seen if seen is None else seen
        set_pull(self.checkpoints, number, head_sha=head, ci="pending")

    def build(self, number: int, *, with_state: bool = True) -> None:
        """The reader keeps the facts of the head, read now."""
        found, common = self.pulls[number], self.common(self.pulls[number])
        facts: dict[str, Any] = {"heavy_rows_v2": "success", "fork": found.fork, "rules_files": found.rules}
        if found.red:
            facts["checks"] = "failure"
        known = {
            "tip": self.tip,
            "merge_base": self.log[found.seen][0],
            "common": common[: basestate.KEPT],
            "total": len(common),
            "paths": None if found.many else sorted(found.files),
            "parents": found.parents,
            "verified": found.verified,
        }
        if with_state:
            facts[basestate.KEY] = known if found.readable else {"unread": True}
        now = self.hub.clock()
        self.desk.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s::jsonb, true, %s, %s)"
            " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts,"
            " built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at",
            repo_id(self.checkpoints),
            number,
            self.desk.org,
            found.head,
            json.dumps(facts),
            now,
            now,
        )

    def request(self, number: int, again: str = "", **extra: Any) -> str:
        """Auto-merge asks for the present head."""
        head = self.pulls[number].head
        with self.hub.pool.connection() as connection, connection.transaction():
            made = requests.enqueue_automatic(
                connection,
                UUID(str(self.desk.wg)),
                repo="DFXswiss/agent",
                number=number,
                base="develop",
                head_sha=head,
                key=f"auto-key-{number}-{head[:12]}{again}",
                now=self.hub.clock(),
                **{"origin": "auto_merge", **extra},
            )
        self.hub.clock.advance(0.001)  # the queue goes by creation
        return str(made["id"])

    def step(self, seconds: float = STEP, *, build: bool = True, **built: bool) -> None:
        """`seconds` later the reader builds every open pull request and the executor runs one pass."""
        self.hub.clock.advance(seconds)
        for number, found in self.pulls.items():
            if found.open and build:
                self.build(number, **built)
        executor.run_pass(self.hub.pool, self.hub.clock, assessor=self.engine, writer=self.writer)

    def finish(self, passes: int = 60) -> None:
        """Passes until every pull request is merged; auto-merge asks for each new head once nothing asks for it."""
        for _ in range(passes):
            self.step()
            for number, found in self.pulls.items():
                live = "SELECT 1 FROM hub.merge_request WHERE number = %s AND state IN ('queued', 'running')"
                asked = "SELECT 1 FROM hub.merge_request WHERE number = %s AND head_sha = %s"
                if found.open and not self.desk.rows(live, number) and not self.desk.rows(asked, number, found.head):
                    set_pull(self.checkpoints, number, ci="success")
                    self.request(number)
            if not any(found.open for found in self.pulls.values()):
                return
        raise AssertionError(f"still open: {[found.number for found in self.pulls.values() if found.open]}")

    def takes(self) -> list[tuple[Any, ...]]:
        return self.desk.rows("SELECT number, round, state, reason FROM hub.base_take ORDER BY taken_at, id")

    def leads(self, number: int) -> bool:
        [(ident,)] = self.desk.rows("SELECT id FROM hub.core_pull WHERE number = %s", number)
        with self.hub.pool.connection() as connection:
            return basetake.leads(
                connection,
                org=UUID(str(self.desk.org)),
                repo="DFXswiss/agent",
                number=number,
                pull=ident,
                now=self.hub.clock(),
            )


@pytest.fixture
def world_(checkpoints: Checkpoints) -> World:
    return World(checkpoints)


def _behind(world: World, *files: str, number: int = 1, **values: Any) -> str:
    """A pull request that changes `a.py` and waits to be merged, behind a base that changed `files`; its request."""
    world.open(number, "a.py", "own.py", **values)
    world.push(*files)
    return world.request(number)


def _ended(world: World, ident: str) -> tuple[Any, ...]:
    return state(world.checkpoints, ident)[:2]


def _audits(world: World) -> list[dict[str, Any]]:
    return [row[3] for row in audit_rows(world.desk, requests.AUDIT)]


def test_the_base_is_taken_in_once_and_the_new_head_merges(world_: World) -> None:
    old = _behind(world_, "a.py", "other.py")
    head = world_.pulls[1].head
    world_.step()
    assert world_.calls == [(1, head, world_.tip, 1)]
    assert state(world_.checkpoints, old)[:3] == ("queued", basetake.TAKING, 0)
    assert world_.writer.calls == []  # nothing merged on the old checks
    assert world_.leads(1)
    [taken] = [row for row in _audits(world_) if "base_tip" in row]
    assert (taken["event"], taken["reason"]) == ("requeued", basetake.TAKING)
    assert (taken["head_sha"], taken["base_tip"], taken["base_round"]) == (head, world_.tip, 1)
    kept = world_.desk.rows("SELECT common, own, merge_base, held_until - taken_at FROM hub.base_take")
    assert kept == [(["a.py"], ["a.py", "own.py"], world_.log[0][0], timedelta(seconds=basetake.HELD_SECONDS))]
    world_.step()
    assert _ended(world_, old) == ("refused", "stale_head")
    new = world_.request(1)
    assert world_.leads(1)  # its checks run, its place holds
    world_.step()
    assert _ended(world_, new) == ("merged", None)
    assert not world_.leads(1)
    assert len(world_.calls) == 1


@pytest.mark.parametrize("rows", ["failure", check_rules.OPEN, "pending"])
def test_the_base_is_not_taken_in_while_the_heavy_rows_are_not_green(world_: World, rows: str) -> None:
    """The check `heavy test rows` is a check of the head like every other (ADR-3478): red, open or not judged it keeps
    the kept fact `checks` from `success`, so the assessment refuses the merge before the base is looked at."""
    assert check_rules.checks_with_rows("success", rows) != "success"
    world_.engine.refuse = ("checks",)
    held = _behind(world_, "a.py")
    for _ in range(3):
        world_.step()
    assert _ended(world_, held) == ("refused", "assessment_failed")
    assert (world_.calls, world_.takes(), world_.writer.calls) == ([], [], [])
    assert check_rules.checks_with_rows("success", "success") == "success"
    world_.engine.refuse = ()
    world_.request(1, "-green")
    world_.finish()
    assert len(world_.calls) == 1


def test_a_green_head_behind_its_base_is_never_merged_on_its_old_checks(world_: World) -> None:
    """DFXswiss/backend#7613: a repository without the setting `merge_result`, a head whose light checks were green and
    that was 19 commits behind, none of which changed a file of it. The hub merged it, and the light checks of develop
    were red. Now the base is taken in first, and only the light checks of the new head decide."""
    world_.open(1, "scripts/own.py")
    for count in range(19):
        world_.push(f"src/other{count}.py")
    old, head = world_.request(1), world_.pulls[1].head
    world_.step()
    assert world_.common(world_.pulls[1]) == []
    assert _ended(world_, old) == ("queued", basetake.TAKING)
    assert world_.calls == [(1, head, world_.tip, 1)]
    world_.step()
    assert _ended(world_, old) == ("refused", "stale_head")
    set_pull(world_.checkpoints, 1, ci="failure")
    world_.engine.refuse = ("checks",)
    red = world_.request(1)
    world_.step()
    assert _ended(world_, red) == ("refused", "assessment_failed")
    assert world_.writer.calls == []  # neither on the old result nor on the red one
    set_pull(world_.checkpoints, 1, ci="success")
    world_.engine.refuse = ()
    green = world_.request(1, "-green")
    world_.step()
    assert _ended(world_, green) == ("merged", None)
    assert [call[1] for call in world_.writer.calls] == [world_.pulls[1].head]
    assert world_.pulls[1].head != head
    assert len(world_.calls) == 1


def test_a_head_that_contains_the_base_merges_at_once(world_: World) -> None:
    world_.push("a.py")
    world_.open(1, "a.py")
    ident = world_.request(1)
    world_.step()
    assert _ended(world_, ident) == ("merged", None)
    assert (world_.calls, world_.takes()) == ([], [])


def test_every_one_of_several_reaches_its_merge_after_one_base_merge(world_: World) -> None:
    """N finished pull requests of one base, of the same file or not: one after the other takes the base in once."""
    for number in (1, 2, 3):
        world_.open(number, "same.py", f"own{number}.py")
        world_.request(number)
    world_.open(9, "elsewhere.py")
    other = world_.request(9)
    for _ in range(6):  # 1 merges, 2 takes the base in, its old request ends, 3 and 9 are put behind it
        world_.step()
    assert _ended(world_, other) == ("queued", basetake.PLACE)
    assert [call[0] for call in world_.calls] == [2]
    world_.finish()
    assert [(call[0], call[3]) for call in world_.calls] == [(2, 1), (3, 1), (9, 1)]
    assert len(world_.writer.calls) == 4


def test_the_waiting_ones_cost_no_claim_while_the_place_holds(world_: World) -> None:
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    world_.push("a.py")
    first, second = world_.request(1), world_.request(2)
    world_.step()
    assert _ended(world_, first) == ("queued", basetake.TAKING)
    world_.step()
    world_.step()
    assert _ended(world_, first) == ("refused", "stale_head")
    assert _ended(world_, second) == ("queued", basetake.PLACE)
    assert world_.leads(2)
    before, assessed = row_of(world_.checkpoints, second), len(world_.engine.assessed)
    for _ in range(5):
        world_.step()
    assert row_of(world_.checkpoints, second) == before  # neither claimed nor looked at
    assert len(world_.engine.assessed) == assessed


@pytest.mark.parametrize("why", ["red", "too long", "closed", "draft"])
def test_the_place_is_given_free(world_: World, why: str) -> None:
    """Checks red on the new head, a place held for longer than its time, and an end of the pull request."""
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    world_.push("a.py")
    world_.request(1)
    second = world_.request(2)
    for _ in range(3):
        world_.step()
    assert _ended(world_, second) == ("queued", basetake.PLACE)
    if why == "too long":
        world_.step(basetake.HELD_SECONDS)
    else:
        changes: dict[str, dict[str, Any]] = {
            "red": {"ci": "failure"},
            "closed": {"state": "closed"},
            "draft": {"draft": True},
        }
        world_.pulls[1].open = why != "closed"
        set_pull(world_.checkpoints, 1, **changes[why])
        world_.step()
    assert _ended(world_, second) == ("queued", basetake.TAKING)
    assert [call[0] for call in world_.calls] == [1, 2]


@pytest.mark.parametrize("behind", [True, False], ids=["behind too", "contains the base"])
def test_the_second_of_one_base_waits_until_the_first_is_merged(world_: World, *, behind: bool) -> None:
    """Whatever it changes: a merge of it meanwhile, also of one that contains the base, would put the first one behind
    again. So neither needs more than one base merge."""
    world_.open(1, "a.py")
    if behind:
        world_.open(2, "b.py")
    world_.push("other.py")
    if not behind:
        world_.open(2, "b.py")
    world_.request(1)
    second = world_.request(2)
    for _ in range(3):
        world_.step()
    assert _ended(world_, second) == ("queued", basetake.PLACE)
    assert world_.writer.calls == []
    world_.finish()
    assert [(call[0], call[3]) for call in world_.calls] == [(1, 1), (2, 1)]
    assert len(world_.writer.calls) == 2


def _first_merges(world: World, *others: int) -> list[str]:
    """Pull request 1 takes the base in and merges while `others` wait for the place; the requests of these."""
    for number in (1, *others):
        world.open(number, "a.py", f"own{number}.py")
    world.push("a.py")
    world.request(1)
    waiting = [world.request(number) for number in others]
    world.step()
    assert [_ended(world, each) for each in waiting] == [("queued", basetake.PLACE)] * len(others)
    world.step()
    world.request(1)
    world.step()
    assert len(world.writer.calls) == 1
    return waiting


def _older_waits(world: World) -> str:
    """Pull request 2 waited for the place of 1, which merged, and waits for the facts after that merge now."""
    [older] = _first_merges(world, 2)
    world.step(build=False)
    assert _ended(world, older) == ("queued", policy.FACTS_PENDING)
    return older


def _younger(world: World) -> str:
    """Pull request 3, opened now with fresh facts on the newest base: nothing of its own holds it back."""
    world.open(3, "elsewhere.py")
    ident = world.request(3)
    world.build(3)
    return ident


def test_the_older_of_two_that_wait_is_next_although_the_younger_is_looked_at_first(world_: World) -> None:
    older, younger = _first_merges(world_, 2, 3)
    world_.desk.execute("UPDATE hub.merge_request SET looked_at = %s WHERE id = %s", world_.hub.clock(), older)
    world_.step()  # only the younger one is due
    assert [_ended(world_, each) for each in (older, younger)] == [("queued", basetake.PLACE)] * 2
    assert [call[0] for call in world_.calls] == [1]
    world_.step(executor.RECHECK_SECONDS)
    assert _ended(world_, older) == ("queued", basetake.TAKING)
    world_.finish()
    assert [call[0] for call in world_.calls] == [1, 2, 3]


def test_a_younger_request_does_not_overtake_the_older_one_that_waits(world_: World) -> None:
    older = _older_waits(world_)
    younger = _younger(world_)
    world_.step(build=False)
    assert _ended(world_, older) == ("queued", policy.FACTS_PENDING)
    assert _ended(world_, younger) == ("queued", basetake.PLACE)
    assert len(world_.writer.calls) == 1
    world_.step()
    assert _ended(world_, older) == ("queued", basetake.TAKING)
    assert _ended(world_, younger) == ("queued", basetake.PLACE)
    world_.finish()
    assert [call[0] for call in world_.calls] == [1, 2, 3]


def _closed(world: World) -> None:
    world.pulls[2].open = False
    set_pull(world.checkpoints, 2, state="closed")


def _session_on_the_older(world: World) -> None:
    [(task,)] = world.desk.rows("SELECT task_id::text FROM hub.core_pull_task WHERE number = 2")
    _working(world, str(task))


CANNOT_GO_ON: dict[str, Callable[[World], object]] = {
    "draft": lambda world: set_pull(world.checkpoints, 2, draft=True),
    "red": lambda world: set_pull(world.checkpoints, 2, ci="failure"),
    "conflict": lambda world: set_pull(world.checkpoints, 2, mergeable="conflict", mergeable_current=True),
    "moved head": lambda world: world.new_head(2, sha("somebody pushed"), [sha("somebody's commit")]),
    "moved base": lambda world: set_pull(world.checkpoints, 2, base="staging"),
    "closed": _closed,
    "a session": _session_on_the_older,
    "no facts": lambda world: world.hub.clock.advance(basetake.CONFIRM_SECONDS),
}


@pytest.mark.parametrize("why", CANNOT_GO_ON)
def test_an_older_request_that_cannot_go_on_lets_the_younger_pass(world_: World, why: str) -> None:
    _older_waits(world_)
    CANNOT_GO_ON[why](world_)
    younger = _younger(world_)
    for _ in range(2):  # a pass that ends the older one takes no other request of the base
        world_.step(build=False)
    assert _ended(world_, younger) == ("merged", None)


def test_a_persons_merge_waits_for_no_older_request(world_: World) -> None:
    older = _older_waits(world_)
    world_.open(3, "elsewhere.py")
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 3, head_sha=world_.pulls[3].head)
    assert status == 200, body
    world_.step(build=False)
    assert _ended(world_, str(body["id"])) == ("merged", None)
    assert _ended(world_, older) == ("queued", policy.FACTS_PENDING)


def test_a_long_wait_for_the_place_is_logged_once_per_place(world_: World, caplog: pytest.LogCaptureFixture) -> None:
    for number in (1, 2, 3):
        world_.open(number, "a.py")
    world_.push("a.py")
    last = [world_.request(number) for number in (1, 2, 3)][-1]
    world_.step()
    assert "waits for its place" not in caplog.text
    world_.step(basetake.HELD_SECONDS)  # the place of 1 ran out, 2 takes it
    for _ in range(3):
        world_.step()
    assert _ended(world_, last) == ("queued", basetake.PLACE)
    [line] = [each.getMessage() for each in caplog.records if "waits for its place" in each.getMessage()]
    assert "pull=3 " in line


def _lost() -> None:
    raise RuntimeError("no answer")


def _stopped() -> None:
    raise KeyboardInterrupt


def test_a_lost_answer_is_never_followed_by_a_second_call(world_: World) -> None:
    ident = _behind(world_, "a.py")
    world_.answer = _lost
    world_.step()
    for _ in range(3):
        world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)
    world_.step(basetake.CONFIRM_SECONDS)
    assert _ended(world_, ident) == ("queued", basetake.UNCONFIRMED)
    assert not world_.leads(1)  # the hub does nothing more by itself: a session may be told
    world_.step(basetake.CONFIRM_SECONDS)
    assert _ended(world_, ident) == ("queued", basetake.UNCONFIRMED)
    assert len(world_.calls) == 1
    # the base moves: another pair of head and tip, the next of the bounded rounds
    world_.answer = lambda: None
    world_.push("other.py")
    world_.step()
    assert [call[3] for call in world_.calls] == [1, 2]
    world_.finish()
    assert len(world_.calls) == 2


@pytest.mark.parametrize("listed", [True, False], ids=["the branch is listed", "no listed branch"])
def test_a_lost_answer_ends_with_its_reason_and_holds_nobody(world_: World, *, listed: bool) -> None:
    """The wait is bounded from the order, whether the hub keeps a row of the base or only the facts of the head say
    where it is, and an unrelated request merges meanwhile. The pair is never asked for a second time."""
    ident = _behind(world_, "a.py")
    if not listed:
        world_.desk.execute("UPDATE hub.core_branch SET unlisted_at = %s", world_.hub.clock())
    world_.answer = _lost
    world_.step()
    world_.step(basetake.CONFIRM_SECONDS)
    assert _ended(world_, ident) == ("queued", basetake.UNCONFIRMED)
    world_.open(2, "elsewhere.py")
    other = world_.request(2)
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, other) == ("merged", None)
    assert _ended(world_, ident) == ("queued", basetake.UNCONFIRMED)
    world_.step(executor.RECHECK_SECONDS + 1)  # that merge moved the base: another pair, the second round
    assert [call[3] for call in world_.calls] == [1, 2]
    world_.step(basetake.CONFIRM_SECONDS)
    assert _ended(world_, ident) == ("queued", basetake.UNCONFIRMED)
    world_.step(basetake.HELD_SECONDS - basetake.CONFIRM_SECONDS)
    assert _ended(world_, ident) == ("refused", basetake.LOST)
    assert not world_.leads(1)
    again = world_.request(1, "-again")
    world_.step()
    assert _ended(world_, again) == ("refused", basetake.LOST)
    assert len(world_.calls) == 2
    assert [call[1] for call in world_.writer.calls] == [world_.pulls[2].head]  # never merged on the old result


def test_a_request_that_waits_takes_no_pass_from_the_others(world_: World) -> None:
    """The oldest one waits for a session, and the unrelated one of the same base merges in the same pass."""
    held = _behind(world_, "a.py")
    _working(world_, _task(world_))
    world_.open(2, "elsewhere.py")
    other = world_.request(2)
    world_.step()
    assert _ended(world_, held) == ("queued", basetake.BUSY)
    assert _ended(world_, other) == ("merged", None)


def _retargeted(world: World) -> None:
    set_pull(world.checkpoints, 1, base="staging")


def _drafted(world: World) -> None:
    set_pull(world.checkpoints, 1, draft=True)


def _held(world: World) -> None:
    world.engine.refuse = ("waits_for",)


def _pushed(world: World) -> None:
    world.new_head(1, sha("somebody pushed"), [sha("somebody's commit")])


def _works(world: World) -> None:
    _working(world, _task(world))


@pytest.mark.parametrize(
    ("change", "reason", "end"),
    [
        (_retargeted, "base_mismatch", ("refused", "base_mismatch")),
        (_drafted, policy.FACTS_PENDING, ("queued", policy.FACTS_PENDING)),
        (_held, "assessment_failed", ("refused", "assessment_failed")),
        (_pushed, "stale_head", ("refused", "stale_head")),
        (_works, basetake.BUSY, ("queued", basetake.BUSY)),
    ],
    ids=["retargeted to staging", "a draft", "a hold", "a push", "a session"],
)
def test_what_changes_while_the_token_is_minted_is_never_sent(
    world_: World, change: Callable[[World], None], reason: str, end: tuple[str, str]
) -> None:
    """The window between the order and the send: the row is committed, the token is on its way."""
    ident = _behind(world_, "a.py")
    world_.minting = lambda: change(world_)
    world_.step()
    assert world_.calls == []
    assert world_.takes() == [(1, 1, "unsent", reason)]
    assert world_.desk.rows("SELECT sent_at FROM hub.base_take") == [(None,)]
    assert _ended(world_, ident) == ("queued", reason)
    world_.minting = lambda: None
    world_.step(build=False)
    assert _ended(world_, ident) == end
    assert (world_.calls, world_.writer.calls) == ([], [])


@pytest.mark.parametrize(
    ("change", "answer", "own"),
    [(None, None, True), (_pushed, None, False), (None, basetake.MOVED, False)],
    ids=["the hub's base merge", "a push before the send", "a push GitHub saw first"],
)
def test_auto_merge_tells_the_hubs_base_merge_from_every_other_moved_head(
    world_: World, change: Callable[[World], None] | None, answer: str | None, *, own: bool
) -> None:
    """ADR-1660 section 4, "No model turn": each request ends `stale_head`, and the rows the executor leaves say whether
    the hub itself moved the head (`automerge.store._BASE_TAKEN`)."""
    ident = _behind(world_, "a.py")
    world_.answer = lambda: answer
    if change is not None:
        world_.minting = lambda: change(world_)
    world_.step()
    world_.minting = lambda: None
    world_.step(build=False)
    assert _ended(world_, ident) == ("refused", "stale_head")
    taken = world_.desk.rows(f"SELECT {store._BASE_TAKEN} FROM hub.merge_request m WHERE m.id = %s", ident)
    assert taken == [(own,)]


def test_a_request_cancelled_while_the_token_is_minted_is_never_sent(world_: World) -> None:
    ident = _behind(world_, "a.py")
    world_.minting = lambda: world_.desk.execute(
        "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', waits_for = NULL, ended_at = %s"
        " WHERE id = %s",
        world_.hub.clock(),
        ident,
    )
    world_.step()
    assert world_.calls == []
    assert world_.takes() == [(1, 1, "unsent", basetake.SUPERSEDED)]
    assert _ended(world_, ident) == ("cancelled", "cancelled")


@pytest.mark.parametrize("tried", [False, True], ids=["first write", "after an attempt"])
def test_a_cancel_after_the_second_check_is_settled_by_the_check_of_the_base(
    world_: World, monkeypatch: pytest.MonkeyPatch, *, tried: bool
) -> None:
    """Review of #4997, point 2: the base would hold the request back (a session writes its branch, `basetake.BUSY`),
    and the cancel comes after the second check passed, before `executor._based` takes the row lock. Without an attempt
    nothing was sent, so it ends `cancelled` in that pass; after one it waits for the hub's facts and ends `cancelled`
    after the wait, also without a writer. Nothing is judged or ordered for the base. Red without the repair: it went
    back to `queued` as `base_session` with its mark, and without a writer no pass ended it."""
    ident = _behind(world_, "a.py")
    _working(world_, _task(world_))
    if tried:
        running(world_.checkpoints, ident, timedelta(seconds=-1))  # its worker stopped: one attempt
    applies = basetake.applies

    def cancelled(row: tuple[Any, ...]) -> bool:
        """The person cancels right before the check of the base (`_based` asks this first)."""
        world_.desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
        return applies(row)

    monkeypatch.setattr(basetake, "applies", cancelled)
    world_.step()
    first = ("queued", executor.MERGE_UNCONFIRMED, 1) if tried else ("cancelled", "cancelled", 0)
    assert state(world_.checkpoints, ident)[:3] == first
    monkeypatch.setattr(basetake, "applies", applies)
    world_.writer.on = False
    world_.step(executor.CONFIRM_SECONDS)
    assert state(world_.checkpoints, ident)[:3] == ("cancelled", "cancelled", int(tried))
    assert (world_.calls, world_.takes(), world_.writer.calls) == ([], [], [])


def test_a_cancel_and_the_proof_after_the_second_check_end_merged_in_that_pass(
    world_: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4997: after an attempt, the cancel and the hub's facts of the merge both come after the second check
    passed, before `executor._based` takes the row lock. The same pass ends the request `merged` with the commit of the
    facts, without a write at GitHub after that. Red where `_based` gives its settlement back without
    `executor._proven`: the request stays `running` with the reason of its wait."""
    ident = _behind(world_, "a.py")
    running(world_.checkpoints, ident, timedelta(seconds=-1))  # its worker stopped: one attempt
    applies, head = basetake.applies, world_.pulls[1].head

    def cancelled(row: tuple[Any, ...]) -> bool:
        world_.desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
        merged_in_facts(world_.checkpoints, 1, commit="e" * 40, head=head)
        return applies(row)

    monkeypatch.setattr(basetake, "applies", cancelled)
    world_.step()
    assert state(world_.checkpoints, ident)[:3] == ("merged", None, 1)
    assert world_.desk.rows("SELECT merge_sha FROM hub.merge_request WHERE id = %s", ident) == [("e" * 40,)]
    assert (world_.calls, world_.takes(), world_.writer.calls) == ([], [], [])


def test_a_request_a_person_replaced_while_the_token_is_minted_is_never_sent(world_: World) -> None:
    ident = _behind(world_, "a.py", many=True)
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    asked: list[tuple[int, Any]] = []
    head = world_.pulls[1].head
    world_.minting = lambda: asked.append(ask(world_.checkpoints, writer, 1, head_sha=head))
    world_.step()
    [(status, body)] = asked
    assert status == 200, body
    assert world_.calls == []
    assert world_.takes() == [(1, 1, "unsent", basetake.SUPERSEDED)]
    assert _ended(world_, ident) == ("cancelled", "superseded")
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)


def test_a_committed_order_allows_one_send(world_: World) -> None:
    ident = _behind(world_, "a.py")
    seen: list[Any] = []

    def twice(_call: basetake.Call, check: Callable[[], None]) -> str | None:
        check()
        seen.append(world_.desk.rows("SELECT sent_at FROM hub.base_take")[0][0])
        check()
        raise AssertionError("sent twice")

    basetake.SENDER[0] = twice
    world_.step()
    assert seen == [world_.hub.clock()]
    assert world_.takes() == [(1, 1, "unsent", basetake.SUPERSEDED)]
    assert _ended(world_, ident) == ("queued", basetake.SUPERSEDED)
    basetake.SENDER[0] = world_.send  # judged from the start, the row ordered anew
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)
    assert len(world_.calls) == 1


def test_an_order_whose_check_fails_is_not_sent(world_: World) -> None:
    ident = _behind(world_, "a.py")

    def broken() -> None:
        raise RuntimeError("the assessment failed")

    world_.minting = lambda: setattr(world_.engine, "during", broken)
    world_.step()
    assert world_.calls == []
    assert world_.takes() == [(1, 1, "unsent", basetake.UNSENT)]
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)


def test_a_push_onto_the_ordered_head_frees_the_place(world_: World) -> None:
    """The call was lost and somebody pushed one commit onto the head it named: that is no merge of the base."""
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    world_.push("a.py")
    world_.request(1)
    second = world_.request(2)
    world_.answer = _lost
    world_.step()
    assert _ended(world_, second) == ("queued", basetake.PLACE)
    world_.answer = lambda: None
    world_.new_head(1, sha("a session pushed"), [world_.pulls[1].head])
    world_.step(build=False)
    assert _ended(world_, second) == ("queued", basetake.PLACE)  # until the facts of the new head are there
    world_.step()
    assert _ended(world_, second) == ("queued", basetake.TAKING)
    assert [call[0] for call in world_.calls] == [1, 2]


def test_facts_that_move_after_the_wait_for_the_base_are_waited_for(world_: World) -> None:
    """`_facts_gone` counts from the end of that wait too, not from the creation of the request."""
    ident = _behind(world_, "a.py")
    world_.hub.clock.advance(2 * executor.FACTS_WAIT_SECONDS)
    for since, end in ((world_.hub.clock(), ("queued", policy.FACTS_PENDING)), (None, ("refused", executor.FAILED))):
        running(world_.checkpoints, ident, timedelta(minutes=2))
        world_.desk.execute("UPDATE hub.merge_request SET facts_since = %s WHERE id = %s", since, ident)
        with world_.hub.pool.connection() as connection, connection.transaction():
            executor._facts_gone(connection, row_of(world_.checkpoints, ident), world_.hub.clock())
        assert _ended(world_, ident) == end


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The passes begun for a request that waits (`basewait.moved`)."""
    begun: list[str] = []

    def wake(job: str) -> bool:
        begun.append(job)
        return True

    monkeypatch.setattr(basewait, "wake", wake)
    return begun


@pytest.mark.parametrize("name", sorted(signals.SUBSCRIBERS))
def test_the_end_of_the_work_on_a_branch_begins_a_pass_at_once(world_: World, woken: list[str], name: str) -> None:
    [ended] = signals.SUBSCRIBERS[name]
    ident = _behind(world_, "a.py")
    ended(name, {})
    assert woken == []  # nothing waits: no pass
    operation = _working(world_, _task(world_))
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.BUSY)
    world_.step(2)
    assert row_of(world_.checkpoints, ident)[15] == basetake.BUSY  # the work goes on: not even claimed
    world_.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", operation)
    ended(name, {})
    assert woken == [basewait.EXECUTE_JOB]
    world_.step(2)
    assert _ended(world_, ident) == ("queued", basetake.TAKING)  # that pass finds it, not one after a minute


def test_a_place_that_becomes_free_begins_a_pass_at_once(world_: World, woken: list[str]) -> None:
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    world_.push("a.py")
    world_.request(1)
    second = world_.request(2)
    world_.step()
    assert _ended(world_, second) == ("queued", basetake.PLACE)
    world_.pulls[1].verified = False
    world_.step()
    ended = world_.request(1)
    woken.clear()
    world_.step()
    assert _ended(world_, ended) == ("refused", basetake.UNVERIFIED)
    assert basewait.EXECUTE_JOB in woken


def test_a_wait_is_remembered_for_as_long_as_it_lasts(monkeypatch: pytest.MonkeyPatch, woken: list[str]) -> None:
    now = [1000.0]
    monkeypatch.setattr(basewait, "_monotonic", lambda: now[0])
    assert not basewait.moved()
    basewait.waits()
    now[0] += basewait.KEPT_SECONDS - 1
    assert basewait.moved()
    now[0] += 1
    assert not basewait.moved()
    assert len(woken) == 1
    assert basewait.KEPT_SECONDS == basetake.HELD_SECONDS


def test_a_base_merge_whose_answer_was_lost_is_seen_by_its_new_head(world_: World) -> None:
    """GitHub made the merge, its answer was lost and the event came late: the head is read, never written again."""
    ident = _behind(world_, "a.py")
    world_.answer = _lost
    world_.step()
    world_.step()
    world_.take_in(1)
    world_.step()
    assert _ended(world_, ident) == ("refused", "stale_head")
    world_.finish()
    assert len(world_.calls) == 1


def test_a_stop_between_the_order_and_its_answer_sends_nothing_twice(world_: World) -> None:
    ident = _behind(world_, "a.py")
    world_.answer = _stopped
    with pytest.raises(KeyboardInterrupt):
        world_.step()
    world_.answer = lambda: None
    assert _ended(world_, ident) == ("queued", basetake.TAKING)  # committed before the call
    for _ in range(3):
        world_.step()
    world_.step(basetake.CONFIRM_SECONDS)
    assert _ended(world_, ident) == ("queued", basetake.UNCONFIRMED)
    assert len(world_.calls) == 1


def test_a_stop_between_the_claim_and_the_order_takes_the_base_in_afterwards(world_: World) -> None:
    ident = _behind(world_, "a.py")
    running(world_.checkpoints, ident, timedelta(seconds=-1))
    world_.step()
    assert state(world_.checkpoints, ident)[:3] == ("queued", basetake.TAKING, 1)
    world_.finish(90)
    assert len(world_.calls) == 1


def test_a_call_that_never_left_the_hub_is_sent_again_on_the_same_row(world_: World) -> None:
    ident = _behind(world_, "a.py")
    world_.answer = lambda: basetake.UNSENT
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)
    assert world_.takes() == [(1, 1, "unsent", basetake.UNSENT)]
    world_.step()
    assert len(world_.calls) == 1  # not before `RECHECK_SECONDS`
    world_.answer = lambda: None
    world_.step(executor.RECHECK_SECONDS)
    assert world_.takes() == [(1, 1, "sent", None)]
    assert [call[3] for call in world_.calls] == [1, 1]
    world_.finish()
    assert len(world_.calls) == 2


def test_three_rounds_then_the_reason_and_a_push_begins_anew(world_: World) -> None:
    """Merges by hand overtake it each time: it is never merged on a result of before, its reason shows, and the next
    one of the base goes on."""
    _behind(world_, "other.py")
    for count in range(1, basetake.ROUNDS + 1):
        world_.step()
        assert world_.calls[-1][3] == count
        world_.push("other.py")
        world_.step()
        last = world_.request(1)
    world_.step()
    assert _ended(world_, last) == ("refused", basetake.ROUNDS_DONE)
    assert len(world_.calls) == basetake.ROUNDS
    assert world_.writer.calls == []  # not merged on the old result
    assert not world_.leads(1)
    world_.open(2, "b.py")
    following = world_.request(2)
    world_.step()
    assert _ended(world_, following) == ("merged", None)
    world_.new_head(1, sha("somebody pushed"), [world_.pulls[1].head])
    world_.request(1)
    world_.step()
    assert world_.calls[-1][3] == 1


def test_a_base_merge_github_did_not_verify_is_never_merged(world_: World) -> None:
    _behind(world_, "a.py")
    world_.step()
    world_.pulls[1].verified = False
    world_.step()
    new = world_.request(1)
    world_.step()
    assert _ended(world_, new) == ("refused", basetake.UNVERIFIED)
    assert world_.writer.calls == []


def test_an_unverified_commit_somebody_pushed_keeps_the_rules_of_before(world_: World) -> None:
    """Only the hub's own base merge is held to the signature here; every other head is judged by the policy."""
    world_.open(1, "a.py", verified=False)
    ident = world_.request(1)
    world_.step()
    assert _ended(world_, ident) == ("merged", None)


@pytest.mark.parametrize("refused", [basetake.REFUSED, basetake.UNWRITABLE, basetake.MOVED])
def test_a_refusal_of_github_ends_the_request_and_is_not_asked_again(world_: World, refused: str) -> None:
    ident = _behind(world_, "a.py")
    world_.answer = lambda: refused
    world_.step()
    assert _ended(world_, ident) == ("refused", refused)
    assert world_.takes() == [(1, 1, "refused", refused)]
    [(blockers,)] = world_.desk.rows("SELECT blockers FROM hub.merge_request WHERE id = %s", ident)
    assert blockers == [refused]
    # the facts are read again, so a conflict GitHub found reaches the order that fixes it
    assert world_.desk.rows(
        "SELECT p.changed_at > f.source_read_at OR p.changed_at = %s FROM hub.core_pull p"
        " JOIN hub.core_pull_facts f USING (repo_id, number)",
        world_.hub.clock(),
    ) == [(True,)]
    assert [row["base_round"] for row in _audits(world_) if row["event"] == "refused"] == [1]
    again = world_.request(1, "-again")
    world_.step()
    assert _ended(world_, again) == ("refused", refused)
    assert len(world_.calls) == 1


def test_a_refusal_after_an_attempt_waits_for_the_facts(world_: World) -> None:
    """A request whose worker stopped may hide a merge: it is never recorded refused at once."""
    ident = _behind(world_, "a.py")
    running(world_.checkpoints, ident, timedelta(seconds=-1))
    world_.answer = lambda: basetake.REFUSED
    world_.step()
    assert _ended(world_, ident) == ("queued", executor.MERGE_UNCONFIRMED)
    world_.step(executor.CONFIRM_SECONDS)
    assert _ended(world_, ident) == ("failed", executor.MERGE_UNCONFIRMED)


@pytest.mark.parametrize("answer", [basetake.UNSENT, basetake.REFUSED])
def test_an_answer_for_a_request_cancelled_meanwhile_changes_nothing_of_it(world_: World, answer: str) -> None:
    ident = _behind(world_, "a.py")

    def cancelled() -> str:
        world_.desk.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', waits_for = NULL, ended_at = %s"
            " WHERE id = %s",
            world_.hub.clock(),
            ident,
        )
        return answer

    world_.answer = cancelled
    world_.step()
    assert _ended(world_, ident) == ("cancelled", "cancelled")
    assert [row[2:] for row in world_.takes()] == [("unsent" if answer == basetake.UNSENT else "refused", answer)]


def test_a_merge_proven_while_the_base_is_judged_ends_merged(world_: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request with an attempt whose merge the hub's facts show just now ends `merged`, not refused for its base."""
    ident = _behind(world_, "a.py")
    running(world_.checkpoints, ident, timedelta(seconds=-1))
    head = world_.pulls[1].head

    def judged(*_args: Any) -> basetake.Found:
        merged_in_facts(world_.checkpoints, 1, head=head)
        return basetake.Found(basetake.UNWRITABLE)

    monkeypatch.setattr(basetake, "judge", judged)
    world_.step()
    assert _ended(world_, ident) == ("merged", None)


def test_a_claim_taken_over_judges_nothing(world_: World) -> None:
    ident = _behind(world_, "a.py")
    row = row_of(world_.checkpoints, ident)  # not running under a claim of this worker
    assert executor._based(world_.hub.pool, world_.hub.clock, row, world_.engine) == "lost"
    assert world_.calls == []


def test_a_lost_event_of_the_base_never_merges_on_the_older_state(world_: World) -> None:
    """The hub merged one of two with the same file, and neither GitHub's event nor a build came yet: the other one
    waits for the next build, then the base is taken in."""
    world_.reader_sees = False
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    world_.request(1)
    second = world_.request(2)
    world_.step()
    world_.step(build=False)
    assert _ended(world_, second) == ("queued", policy.FACTS_PENDING)
    assert len(world_.writer.calls) == 1
    world_.step(build=False)
    assert _ended(world_, second) == ("queued", policy.FACTS_PENDING)
    assert world_.calls == []
    world_.step()
    assert [call[0] for call in world_.calls] == [2]


def test_a_base_the_reader_saw_move_after_the_build_is_read_again(world_: World) -> None:
    world_.open(1, "a.py")
    ident = world_.request(1)
    world_.build(1)
    world_.push("a.py")
    world_.step(build=False)
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    assert world_.writer.calls == []
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


def _moving(world: World, *files: str) -> None:
    """The base moves between the judgement and the call: GitHub merges the tip of that moment."""

    def moved() -> None:
        world.push(*files)

    world.answer = moved


def test_a_base_that_moves_before_the_call_keeps_the_count(world_: World) -> None:
    _behind(world_, "a.py")
    _moving(world_, "a.py")
    for count in range(1, basetake.ROUNDS + 1):
        judged = world_.tip
        world_.step()
        assert world_.calls[-1][2:] == (judged, count)
        assert world_.pulls[1].parents[1] == world_.tip != judged
        world_.push("a.py")
        world_.step()
        last = world_.request(1)
    world_.step()
    assert _ended(world_, last) == ("refused", basetake.ROUNDS_DONE)
    assert len(world_.calls) == basetake.ROUNDS


def test_a_base_merge_of_a_newer_tip_is_known_as_the_hub_s_own(world_: World) -> None:
    """So its signature is looked at."""
    _behind(world_, "a.py")
    _moving(world_, "other.py")
    world_.step()
    world_.pulls[1].verified = False
    world_.step()
    new = world_.request(1)
    world_.step()
    assert _ended(world_, new) == ("refused", basetake.UNVERIFIED)
    assert world_.writer.calls == []


def test_a_push_during_the_hold_frees_the_place_at_once(world_: World) -> None:
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    world_.push("a.py")
    world_.request(1)
    second = world_.request(2)
    for _ in range(3):
        world_.step()
    assert _ended(world_, second) == ("queued", basetake.PLACE)
    world_.new_head(1, sha("a session pushed"), [world_.pulls[1].head])
    world_.step()
    assert _ended(world_, second) == ("queued", basetake.TAKING)
    assert [call[0] for call in world_.calls] == [1, 2]


def _until_the_end(world: World, ident: str, wait: str, end: str) -> None:
    """The request waits with `wait` for `HELD_SECONDS`, then it ends with `end` and the guard may tell a session."""
    for _ in range(3):
        world.step(basetake.HELD_SECONDS / 4)
        assert _ended(world, ident) == ("queued", wait)
        assert world.leads(1)
    world.step(basetake.HELD_SECONDS / 4)
    world.step()
    assert _ended(world, ident) == ("refused", end)
    assert not world.leads(1)
    assert world.writer.calls == []


def test_a_state_that_never_reads_ends_with_its_reason(world_: World) -> None:
    ident = _behind(world_, "a.py")
    world_.pulls[1].readable = False
    world_.step()
    _until_the_end(world_, ident, basetake.UNREAD, basetake.UNKNOWN)
    assert world_.calls == []


def test_a_call_github_never_takes_ends_with_its_reason(world_: World) -> None:
    ident = _behind(world_, "a.py")
    world_.answer = lambda: basetake.UNSENT
    world_.step()
    for _ in range(3):
        world_.step(basetake.HELD_SECONDS / 4)
        assert _ended(world_, ident) == ("queued", basetake.UNSENT)
    world_.push("other.py")  # another tip is another row, and the wait goes on from its begin
    world_.step(basetake.HELD_SECONDS / 4)
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("refused", basetake.NOT_SENT)
    assert {row[2] for row in world_.takes()} == {"unsent"}
    assert not world_.leads(1)
    assert world_.writer.calls == []


def test_a_state_that_does_not_read_is_never_assumed(world_: World) -> None:
    ident = _behind(world_, "a.py")
    world_.pulls[1].readable = False
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.UNREAD)
    assert world_.writer.calls == []
    assert world_.calls == []
    assert world_.leads(1)
    world_.pulls[1].readable = True
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


def test_facts_of_a_build_before_the_rule_are_built_once_more(world_: World) -> None:
    ident = _behind(world_, "other.py")
    world_.step(with_state=False)
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


def test_the_wait_for_the_facts_counts_from_the_end_of_the_wait_for_the_base(world_: World) -> None:
    """A request that waited for its place longer than the facts may take still waits for the next build of them."""
    world_.reader_sees = False
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    world_.push("a.py")
    world_.request(1)
    second = world_.request(2)
    for _ in range(3):
        world_.step()
    assert _ended(world_, second) == ("queued", basetake.PLACE)
    for _ in range(3):  # the place holds for nearly its whole time, then the first one merges
        world_.step(basetake.HELD_SECONDS / 3 - 30)
    world_.request(1)
    world_.step()
    assert len(world_.writer.calls) == 1
    world_.step(build=False)
    world_.step(200, build=False)
    assert _ended(world_, second) == ("queued", policy.FACTS_PENDING)
    world_.step()
    assert _ended(world_, second) == ("queued", basetake.TAKING)


def _working(world: World, task: str, kind: str = "github.push") -> str:
    """A session of `task` executes an operation of the type `kind`."""
    operation = str(uuid7())
    world.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) SELECT %s, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, t.owner_id, %s,"
        " 'executing', %s FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE t.id = %s",
        operation,
        kind,
        world.hub.clock(),
        task,
    )
    return operation


def _task(world: World) -> str:
    [(task,)] = world.desk.rows("SELECT task_id::text FROM hub.core_pull_task WHERE number = 1")
    return str(task)


@pytest.mark.parametrize("kind", ["github.commit", "github.merge_base", "github.create_pull_request"])
def test_an_operation_that_writes_no_head_holds_nothing(world_: World, kind: str) -> None:
    ident = _behind(world_, "a.py")
    _working(world_, _task(world_), kind)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


@pytest.mark.parametrize(("role", "held"), [("read", False), ("commented", False), ("pushed", True)])
def test_a_task_that_only_read_the_pull_request_holds_nothing(world_: World, role: str, *, held: bool) -> None:
    ident = _behind(world_, "a.py")
    task, _session = world_.checkpoints.outbox.session()
    involve(world_.checkpoints, 1, task, "A" * 43, role)
    _working(world_, task)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.BUSY if held else basetake.TAKING)


def test_a_session_that_never_ends_its_push_does_not_hold_for_ever(world_: World) -> None:
    ident = _behind(world_, "a.py")
    _working(world_, _task(world_))
    world_.step()
    _until_the_end(world_, ident, basetake.BUSY, basetake.OCCUPIED)
    assert world_.calls == []


def test_never_beside_a_session_that_writes_the_branch(world_: World) -> None:
    ident = _behind(world_, "a.py")
    operation = _working(world_, _task(world_))
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.BUSY)
    assert world_.calls == []
    world_.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", operation)
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


def test_a_real_conflict_stays_with_its_order(world_: World) -> None:
    ident = _behind(world_, "a.py")
    [(found, org, task)] = world_.desk.rows(
        "SELECT p.id, p.org_id, t.task_id FROM hub.core_pull p JOIN hub.core_pull_task t USING (repo_id, number)"
    )
    order = uuid7()
    world_.desk.execute(
        "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'develop', 'ordered', %s)",
        order,
        found,
        org,
        task,
        world_.pulls[1].head,
        world_.tip,
        world_.hub.clock(),
    )
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.BUSY)
    assert world_.calls == []
    world_.desk.execute("UPDATE hub.pr_fix SET state = 'outdated', ended_at = %s", world_.hub.clock())
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


@pytest.mark.parametrize("fork", [True, False], ids=["a fork", "no writer of heads"])
def test_a_head_the_hub_cannot_write_shows_the_reason(world_: World, *, fork: bool) -> None:
    ident = _behind(world_, "a.py", fork=fork)
    if not fork:
        basetake.SENDER[0] = None
    world_.step()
    assert _ended(world_, ident) == ("refused", basetake.UNWRITABLE)
    assert world_.takes() == []
    assert world_.writer.calls == []


RELEASES = "UPDATE hub.org_release_branches SET branches = %s"
FOREIGN: dict[str, Callable[[World], object]] = {
    "another author": lambda world: set_pull(world.checkpoints, 1, author="dev-one"),
    "a release branch by the setting": lambda world: world.desk.execute(RELEASES, ["develop"]),
}
"""Why the hub writes nothing into pull request 1 (`basestate.COVERED`)."""


@pytest.mark.parametrize("why", FOREIGN)
def test_a_pull_request_the_hub_may_not_write_into_is_never_merged_behind_its_base(world_: World, why: str) -> None:
    """Red before: it merged on its old checks. Somebody else takes the base in, and then it merges."""
    ident = _behind(world_, "other.py")
    FOREIGN[why](world_)
    world_.step()
    assert _ended(world_, ident) == ("refused", basetake.UNWRITABLE)
    assert not world_.leads(1)
    assert (world_.calls, world_.takes(), world_.writer.calls) == ([], [], [])
    world_.take_in(1)
    again = world_.request(1)
    world_.step()
    assert _ended(world_, again) == ("merged", None)


def test_an_organization_without_release_branches_merges_nothing_behind_its_base(
    world_: World, owner: psycopg.Connection[Any]
) -> None:
    """The hub before the setting may have created it during a deploy: every branch counts as a release branch then."""
    ident = _behind(world_, "other.py")
    owner.execute("DELETE FROM hub.org_release_branches")
    world_.step()
    assert _ended(world_, ident) == ("refused", basetake.UNWRITABLE)
    assert (world_.calls, world_.writer.calls) == ([], [])


def test_a_persons_merge_of_another_author_is_never_held(world_: World) -> None:
    writer = world_.checkpoints.scene.writer
    world_.open(1, "a.py", author="dev-one", many=True)
    world_.push("a.py")
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)


def test_one_the_hub_may_not_write_into_waits_for_its_state_and_holds_nobody(world_: World) -> None:
    """Red before: it merged without a state; its wait for one would keep the place from the younger one."""
    world_.open(1, "a.py", author="dev-one")
    world_.open(2, "b.py")
    foreign, younger = world_.request(1), world_.request(2)
    world_.build(1, with_state=False)
    world_.build(2)
    world_.step(build=False)
    assert _ended(world_, foreign) == ("queued", policy.FACTS_PENDING)
    world_.step(build=False)
    assert _ended(world_, younger) == ("merged", None)
    assert len(world_.writer.calls) == 1


def test_one_the_hub_may_not_write_into_waits_for_no_place(world_: World) -> None:
    """Nobody takes the base in again for it, so a wait for the place would only put it behind."""
    _behind(world_, "a.py")
    world_.step()
    assert world_.leads(1)
    world_.open(2, "b.py", author="dev-one")
    foreign = world_.request(2)
    for _ in range(2):  # a pass that ends the older one takes no other request of the base
        world_.step()
    assert _ended(world_, foreign) == ("merged", None)


GITHUB = 4242
CHECKED: dict[str, str] = {
    "workflow": "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
    " status, conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source, owner, event)"
    " VALUES (%(id)s, %(github)s, %(head)s, 1, '.github/workflows/' || %(name)s, 1, 'completed', %(word)s, '{}',"
    " now(), sha256('x'), 1, now(), now(), 'delivery', 'dfxswiss', %(by)s)",
    "check run": "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
    " conclusion, fact_digest, seq, as_of, written_at, source, owner) VALUES (%(id)s, %(github)s, %(head)s, %(name)s,"
    " 1, 777, %(by)s, 'completed', %(word)s, sha256('x'), 1, now(), now(), 'delivery', 'dfxswiss')",
    "status": "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of,"
    " written_at, source, owner) VALUES (%(id)s, %(github)s, %(head)s, %(name)s, %(word)s, %(by)s, 1, now(), now(),"
    " 'delivery', 'dfxswiss')",
}
"""A check of a head as the mirror of GitHub's deliveries keeps it, `by` its event, App or account."""
COMPARED = [
    ("workflow", "pull_request"),
    ("workflow", "push"),
    ("check run", "invented-ci"),
    ("status", "invented-ci[bot]"),
]


def _checked(world: World, kind: str, by: str, *, name: str = "test.yaml", word: str = "success") -> None:
    """A check of the present head of pull request 1 ended with `word`; each call is the newer one."""
    world.desk.execute("UPDATE hub.core_repo SET github_id = %s", GITHUB)
    [(before,)] = world.desk.rows(
        "SELECT (SELECT count(*) FROM hub.gh_workflow_run) + (SELECT count(*) FROM hub.gh_check_run)"
        " + (SELECT count(*) FROM hub.gh_status)"
    )
    values = {"id": before + 1, "github": GITHUB, "head": world.pulls[1].head, "name": name, "word": word, "by": by}
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(CHECKED[kind].encode(), values)


def _base_taken(world: World, kind: str, by: str) -> str:
    """The head before was green with the check, the base is taken in, and the new head has one other green check."""
    _behind(world, "other.py")
    _checked(world, kind, by)
    world.step()
    _checked(world, "workflow", "push", name="first.yaml")
    world.step()
    return world.request(1)


@pytest.mark.parametrize(("kind", "by"), COMPARED)
def test_the_hubs_base_merge_waits_for_every_check_of_the_head_before(world_: World, kind: str, by: str) -> None:
    """Red before: GitHub had listed one green check of the new head, and the hub merged it."""
    ident = _base_taken(world_, kind, by)
    world_.step()
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    assert world_.leads(1)
    _checked(world_, kind, by, word="failure")
    _news(world_)
    world_.step()
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    _checked(world_, kind, by)
    _news(world_)
    world_.step()
    assert _ended(world_, ident) == ("merged", None)


def _news(world: World) -> None:
    """The reader keeps new facts of pull request 1, as at the end of every check: its waiting request is due."""
    world.build(1)
    with world.hub.pool.connection() as connection, connection.transaction():
        assert requests.facts_kept(connection, UUID(str(world.desk.org)), "dfxswiss/agent", 1)


def test_a_wait_for_a_check_is_one_claim_and_one_way_back(world_: World) -> None:
    """Red before: every look claimed the request and wrote a `claimed` row, about every 10 seconds for 30 minutes."""
    ident = _base_taken(world_, "workflow", "pull_request")
    world_.step()
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    told, assessed = _audits(world_), len(world_.engine.assessed)
    assert (told[-1]["event"], told[-1]["missing_check"]) == ("requeued", ".github/workflows/test.yaml")
    for _ in range(8):  # past the net of `RECHECK_SECONDS`
        world_.step()
    for _ in range(3):
        _news(world_)
        world_.step()
    assert _audits(world_) == told
    assert len(world_.engine.assessed) == assessed
    _checked(world_, "workflow", "pull_request")
    _news(world_)
    world_.step(1)  # the event, not the net
    assert _ended(world_, ident) == ("merged", None)


def test_a_wait_for_facts_before_hides_no_missing_check(world_: World) -> None:
    """Red before: the request waited with the same reason already, so no row named the check until the end."""
    ident = _base_taken(world_, "workflow", "pull_request")
    world_.step(with_state=False)
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    assert not [row for row in _audits(world_) if "missing_check" in row]
    world_.step()
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    for _ in range(3):
        world_.step()
    [told] = [row for row in _audits(world_) if "missing_check" in row]
    assert (told["event"], told["missing_check"]) == ("requeued", ".github/workflows/test.yaml")


@pytest.mark.parametrize("later", [1, 0], ids=["built after it went back", "the build began before"])
def test_a_red_check_ends_the_wait_for_a_missing_one(world_: World, later: int) -> None:
    """Red before for a build that began before the request went back and was kept after it."""
    ident = _base_taken(world_, "workflow", "pull_request")
    world_.step()
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.pulls[1].red = True
    world_.engine.refuse = ("checks",)
    world_.hub.clock.advance(later)
    _news(world_)
    world_.step(1, build=False)
    assert _ended(world_, ident) == ("refused", "assessment_failed")


def test_a_place_another_one_took_does_not_begin_the_wait_for_a_check_anew(world_: World) -> None:
    """Red before: the request waited for the place of the other one and its 30 minutes began again after it."""
    world_.open(1, "a.py")
    world_.open(2, "b.py")
    world_.push("other.py")
    _checked(world_, "workflow", "pull_request")
    world_.request(1)
    world_.request(2)
    world_.step()
    _checked(world_, "workflow", "push", name="first.yaml")
    world_.step()
    world_.step(basetake.HELD_SECONDS / 2)
    ident = world_.request(1)
    world_.step()
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    assert [call[0] for call in world_.calls] == [1]
    world_.step(basetake.HELD_SECONDS / 2)  # the place of 1 ran out, 2 takes it
    assert [call[0] for call in world_.calls] == [1, 2]
    for _ in range(3):
        _news(world_)
        world_.step()
        assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.step(basetake.HELD_SECONDS / 2)
    assert _ended(world_, ident) == ("refused", basetake.NOT_GREEN)
    assert world_.writer.calls == []


def test_a_check_that_never_comes_back_ends_with_its_reason(world_: World) -> None:
    """The base may have renamed or removed it: never a merge, the audit names it, and the next one of the base goes
    on."""
    ident = _base_taken(world_, "workflow", "pull_request")
    _checked(world_, "workflow", "pull_request", word="skipped")
    world_.step()
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.step(basetake.HELD_SECONDS)
    assert _ended(world_, ident) == ("refused", basetake.NOT_GREEN)
    [told] = [row for row in _audits(world_) if row["reason"] == basetake.NOT_GREEN]
    assert (told["event"], told["missing_check"]) == ("refused", ".github/workflows/test.yaml")
    assert basetake.NOT_GREEN in store.HEAD_REFUSALS
    assert not world_.leads(1)
    assert world_.writer.calls == []
    world_.new_head(1, sha("somebody pushed"), [world_.pulls[1].head])
    pushed = world_.request(1)
    world_.step()
    assert _ended(world_, pushed) == ("merged", None)


@pytest.mark.parametrize(
    ("kind", "by"),
    [
        ("workflow", "workflow_dispatch"),
        ("check run", "github-actions"),
        ("check run", basestate.SLUG),
        ("status", "dev-one"),
        ("status", AUTHOR),
    ],
)
def test_what_no_new_head_brings_again_by_itself_holds_nothing(world_: World, kind: str, by: str) -> None:
    ident = _base_taken(world_, kind, by)
    world_.step()
    assert _ended(world_, ident) == ("merged", None)


def test_a_persons_merge_waits_for_no_check_of_the_head_before(world_: World) -> None:
    ident = _base_taken(world_, "workflow", "pull_request")
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    assert _ended(world_, ident) == ("cancelled", "superseded")
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)


@pytest.mark.parametrize("refuse", ["merge_blockers", "checks", "review_missing", "hold"])
def test_what_may_not_be_merged_gets_no_base_merge(world_: World, refuse: str) -> None:
    """Every other condition holds first: a review with a defect, open checks, a late review record, a person's hold."""
    ident = _behind(world_, "a.py")
    world_.engine.refuse = (refuse,)
    world_.step()
    assert _ended(world_, ident) == ("refused", "assessment_failed")
    assert world_.calls == []


def test_a_persons_merge_is_never_held_back(world_: World) -> None:
    writer = world_.checkpoints.scene.writer
    world_.open(1, "a.py", many=True)  # the check of `World` holds for the hub's own requests alone
    world_.push("a.py")
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)
    assert world_.calls == []


def test_a_persons_merge_waits_for_no_place_and_the_overtaken_one_takes_the_base_in_again(world_: World) -> None:
    writer = world_.checkpoints.scene.writer
    world_.open(1, "a.py", many=True)
    world_.open(2, "b.py")
    world_.push("other.py")
    world_.request(2)
    world_.step()
    assert [call[0] for call in world_.calls] == [2]
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    world_.step()
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)
    world_.finish()
    assert [(call[0], call[3]) for call in world_.calls] == [(2, 1), (2, 2)]


def test_a_persons_request_takes_the_place_of_one_that_waits_for_the_base(world_: World) -> None:
    ident = _behind(world_, "a.py", many=True)
    world_.answer = _lost
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    assert _ended(world_, ident) == ("cancelled", "superseded")
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)


def test_a_persons_request_takes_the_place_of_one_that_waits_for_nothing_yet(world_: World) -> None:
    ident = _behind(world_, "a.py", many=True)
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    assert _ended(world_, ident) == ("cancelled", "superseded")
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)
    assert world_.calls == []


@pytest.mark.parametrize("merged", [False, True])
def test_a_persons_request_takes_the_place_of_one_with_an_attempt(world_: World, *, merged: bool) -> None:
    """The worker of the hub's request stopped, perhaps after GitHub merged the head: the person is not held, and the
    executor asks GitHub before it writes for the person."""
    ident = _behind(world_, "a.py", many=True)
    running(world_.checkpoints, ident, timedelta(seconds=-1))
    world_.answer = _lost
    world_.step()
    assert state(world_.checkpoints, ident)[:3] == ("queued", basetake.TAKING, 1)
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    assert _ended(world_, ident) == ("cancelled", "superseded")
    assert state(world_.checkpoints, str(body["id"]))[:3] == ("queued", None, 1)
    world_.writer.done = "c" * 40 if merged else None
    world_.step()
    assert _ended(world_, str(body["id"])) == ("merged", None)
    assert len(world_.writer.calls) == (0 if merged else 1)


WRITES = {
    "running": "state = 'running', lease_until = now() + interval '1 day', claim_id = gen_random_uuid()",
    "in the merge queue": "enqueued_at = now()",
    "a merge it may hide": "reason = 'merge_unconfirmed', unconfirmed_at = now()",
}
"""What a request of the hub looks like whose write GitHub may be carrying out."""


@pytest.mark.parametrize("name", WRITES)
def test_a_persons_request_waits_for_a_write_in_flight(world_: World, name: str) -> None:
    ident = _behind(world_, "a.py")
    world_.desk.execute(f"UPDATE hub.merge_request SET {WRITES[name]} WHERE id = %s", ident)
    before = row_of(world_.checkpoints, ident)
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, _body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 409
    assert row_of(world_.checkpoints, ident) == before


def test_which_requests_the_rule_reaches(world_: World) -> None:
    row = list(row_of(world_.checkpoints, _behind(world_, "a.py")))
    assert basetake.applies(tuple(row))
    for index, value in ((8, uuid7()), (9, requests.OUTSIDE), (9, "api"), (5, "staging"), (5, "main")):
        assert not basetake.applies((*row[:index], value, *row[index + 1 :])), value


def _covered(world: World) -> bool:
    """Whether the hub takes the base into pull request 1."""
    with world.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT " + basestate.COVERED + " FROM hub.core_pull p WHERE p.number = 1", {"app": list(basestate.APP)}
        ).fetchone()
    assert found is not None
    return bool(found[0])


def test_the_state_is_kept_of_every_pull_request_the_hub_may_merge(world_: World) -> None:
    """Whoever opened it and whatever the organization names a release branch; not into a base no path of the hub's own
    merges into, and not outside the coordinated repositories."""

    def stated() -> bool:
        with world_.hub.pool.connection() as connection:
            return basestate.stated(connection, UUID(repo_id(world_.checkpoints)), 1)

    world_.open(1, "a.py", author="dev-one")
    assert stated()
    world_.desk.execute(RELEASES, ["develop"])
    assert stated()
    for base in ("staging", "Main"):
        set_pull(world_.checkpoints, 1, base=base)
        assert not stated(), base
    set_pull(world_.checkpoints, 1, base="develop")
    world_.desk.execute("UPDATE hub.core_repo SET coordinated = false")
    assert not stated()


def test_whose_pull_requests_the_rule_reaches_is_what_the_hub_keeps(world_: World) -> None:
    """The App's own; a task's, whatever account its session acted with; nobody else's."""
    world_.open(1, "a.py")
    assert _covered(world_)
    set_pull(world_.checkpoints, 1, author="DFX-Agent[bot]")
    assert _covered(world_)
    set_pull(world_.checkpoints, 1, author="dev-one")
    assert not _covered(world_)  # its task is linked by the title alone
    task, _session = world_.checkpoints.outbox.session()
    involve(world_.checkpoints, 1, task, "A" * 43, "pushed")
    assert not _covered(world_)
    involve(world_.checkpoints, 1, task, "E" * 43, "created")
    assert _covered(world_)
    set_pull(world_.checkpoints, 1, author="another-account")  # the sessions act with another account from now on
    assert _covered(world_)


def test_a_foreign_author_stays_foreign_after_the_repository_was_replaced(world_: World) -> None:
    """The creation of the old pull request of the number says nothing about the new one under the same name."""
    world_.open(1, "a.py", author="dev-one")
    task, _session = world_.checkpoints.outbox.session()
    involve(world_.checkpoints, 1, task, "E" * 43, "created")
    assert _covered(world_)
    [(created,)] = world_.desk.rows("SELECT created_at FROM hub.core_pull WHERE number = 1")
    set_pull(world_.checkpoints, 1, created_at=created + timedelta(hours=1))  # somebody else's, opened later
    assert not _covered(world_)
    set_pull(world_.checkpoints, 1, author=AUTHOR)
    assert _covered(world_)


def test_the_pull_request_of_a_merge_owner_s_own_account_is_reached(world_: World) -> None:
    world_.open(1, "a.py", author="dev-one")
    desk, person = world_.desk, world_.checkpoints.scene.admin.id
    merged_in_facts(world_.checkpoints, 1)  # the mirror's row names the author's account, 1
    desk.execute(
        "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at) VALUES (%s, %s, %s, now())"
        " ON CONFLICT DO NOTHING",
        *(desk.org, person, person),
    )
    assert not _covered(world_)
    desk.execute(
        "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at) VALUES (%s, 1, now(), now())",
        person,
    )
    assert _covered(world_)


def test_a_task_s_pull_request_of_any_account_gets_its_base_merge(world_: World) -> None:
    ident = _behind(world_, "a.py", author="another-account")
    task, _session = world_.checkpoints.outbox.session()
    involve(world_.checkpoints, 1, task, "E" * 43, "created")
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


def test_no_release_branch_of_the_organization_is_reached(world_: World) -> None:
    world_.open(1, "a.py")
    for base in ("staging", "main", "Main"):
        set_pull(world_.checkpoints, 1, base=base)
        assert not _covered(world_), base
    set_pull(world_.checkpoints, 1, base="develop")
    assert _covered(world_)
    world_.desk.execute("UPDATE hub.org_release_branches SET branches = ARRAY['develop']")
    assert not _covered(world_)


@pytest.fixture
def locked(world_: World, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The audit events during which another transaction could not lock the row of a pull request."""
    found: list[str] = []
    audit = requests.audit

    def watched(connection: Any, row: Any, event: str, **values: Any) -> Any:
        try:
            with world_.hub.pool.connection() as other:
                other.execute("SELECT id FROM hub.core_pull FOR NO KEY UPDATE NOWAIT")
        except psycopg.errors.LockNotAvailable:
            found.append(event)
        return audit(connection, row, event, **values)

    monkeypatch.setattr(requests, "audit", watched)
    return found


@pytest.mark.parametrize("why", [basetake.REFUSED, basetake.UNWRITABLE, basetake.UNREAD, policy.FACTS_PENDING])
def test_no_pull_request_is_locked_while_the_audit_lock_is_taken(world_: World, locked: list[str], why: str) -> None:
    """Others take the audit lock first and the row of the pull request after it, so the two would wait for each other:
    the facts are marked for a new build in a transaction of its own."""
    ident = _behind(world_, "a.py")
    world_.pulls[1].readable = why != basetake.UNREAD
    world_.answer = lambda: why
    world_.step(with_state=why != policy.FACTS_PENDING)
    assert state(world_.checkpoints, ident)[1] == why
    assert locked == []
    [(again,)] = world_.desk.rows(
        "SELECT p.changed_at >= f.source_read_at FROM hub.core_pull p"
        " JOIN hub.core_pull_facts f USING (repo_id, number)"
    )
    assert again is True


def _taken_back(world: World) -> None:
    """The base is back at the commit the head contains, and the reader built that."""
    world.move(world.log[0][0])
    world.build(1)


def _unreadable(world: World) -> None:
    world.pulls[1].readable = False
    world.build(1)


def _moved_on(world: World) -> None:
    world.push("other.py")  # and no build of it yet


@pytest.mark.parametrize("change", [_taken_back, _unreadable, _moved_on])
def test_a_base_merge_the_newest_facts_do_not_ask_for_is_not_sent(
    world_: World, change: Callable[[World], None]
) -> None:
    ident = _behind(world_, "a.py")
    world_.minting = lambda: change(world_)
    world_.step()
    assert world_.calls == []
    assert world_.takes() == [(1, 1, "unsent", policy.FACTS_PENDING)]
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.minting = lambda: None
    world_.step()
    ends: dict[Callable[[World], None], tuple[str, str | None]] = {
        _taken_back: ("merged", None),
        _unreadable: ("queued", basetake.UNREAD),
        _moved_on: ("queued", basetake.TAKING),
    }
    assert _ended(world_, ident) == ends[change]
    assert len(world_.calls) == (1 if change is _moved_on else 0)


def _freeze(world: World, *, frozen: bool = True) -> None:
    world.desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, now())"
        " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
        world.desk.org,
        frozen,
        world.checkpoints.scene.admin.id,
    )


def _waiting(world: World, wait: str) -> str:
    """A request that waits for the base with `wait`."""
    ident = _behind(world, "a.py")
    if wait == basetake.BUSY:
        _works(world)
    elif wait == basetake.UNREAD:
        world.pulls[1].readable = False
    elif wait == basetake.UNSENT:
        world.answer = lambda: basetake.UNSENT
    else:
        world.answer = _lost
    world.step()
    assert _ended(world, ident) == ("queued", wait)
    return ident


@pytest.mark.parametrize("restarted", [False, True], ids=["the same process", "a new process"])
@pytest.mark.parametrize("held", ["frozen", "no writer"])
@pytest.mark.parametrize(
    ("wait", "end"),
    [
        (basetake.BUSY, basetake.OCCUPIED),
        (basetake.UNREAD, basetake.UNKNOWN),
        (basetake.UNSENT, basetake.NOT_SENT),
        (basetake.TAKING, basetake.LOST),
    ],
)
def test_a_wait_for_the_base_ends_while_nothing_may_merge(
    world_: World, wait: str, end: str, held: str, *, restarted: bool
) -> None:
    """A freeze or a missing writer lets no pass claim the request, and its wait is bounded all the same."""
    ident = _waiting(world_, wait)
    _hold(world_, held)
    if restarted:
        basewait.forget()
    calls = len(world_.calls)
    world_.step(basetake.HELD_SECONDS / 2)
    assert _ended(world_, ident) == ("queued", wait)
    world_.step(basetake.HELD_SECONDS / 2)
    assert _ended(world_, ident) == ("refused", end)
    assert not world_.leads(1)
    assert len(world_.calls) == calls
    assert world_.writer.calls == []


def _hold(world: World, held: str) -> None:
    """From now on no pass claims a request."""
    if held == "frozen":
        _freeze(world)
    else:
        world.writer.on = False


def _outdated(world: World) -> str:
    """A request that waits for a new build: the base moved after the kept one, whose state still names a tip."""
    world.open(1, "a.py")
    ident = world.request(1)
    world.build(1)
    world.push("a.py")
    world.step(build=False)
    assert _ended(world, ident) == ("queued", policy.FACTS_PENDING)
    return ident


@pytest.mark.parametrize("held", ["frozen", "no writer"])
def test_a_wait_on_a_state_that_stays_old_ends(world_: World, held: str) -> None:
    ident = _outdated(world_)
    _hold(world_, held)
    world_.step(basetake.HELD_SECONDS / 2, build=False)
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.step(basetake.HELD_SECONDS / 2, build=False)
    assert _ended(world_, ident) == ("refused", basetake.UNKNOWN)
    assert (world_.calls, world_.writer.calls) == ([], [])


def test_a_state_that_was_built_anew_or_is_old_only_just_now_ends_nothing(world_: World) -> None:
    ident = _outdated(world_)
    _freeze(world_)
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.push("other.py")  # old again, until the next build
    world_.step(build=False)
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    _freeze(world_, frozen=False)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


@pytest.mark.parametrize("held", ["frozen", "no writer"])
def test_an_unsent_call_whose_state_no_longer_reads_ends(world_: World, held: str) -> None:
    ident = _waiting(world_, basetake.UNSENT)
    _hold(world_, held)
    world_.pulls[1].readable = False
    calls = len(world_.calls)
    world_.step(basetake.HELD_SECONDS / 2)
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)
    world_.step(basetake.HELD_SECONDS / 2)
    assert _ended(world_, ident) == ("refused", basetake.UNKNOWN)
    assert len(world_.calls) == calls
    assert world_.writer.calls == []


@pytest.mark.parametrize("held", ["frozen", "no writer"])
def test_a_lost_call_ends_also_where_the_base_moved_meanwhile(world_: World, held: str) -> None:
    """Nothing is sent and nothing merges while its outcome is unknown, and the guard may tell a session after it."""
    ident = _waiting(world_, basetake.TAKING)
    _hold(world_, held)
    world_.push("other.py")
    world_.step(basetake.HELD_SECONDS / 2)
    assert _ended(world_, ident) == ("queued", basetake.TAKING)
    assert world_.leads(1)
    world_.step(basetake.HELD_SECONDS / 2)
    assert _ended(world_, ident) == ("refused", basetake.LOST)
    assert not world_.leads(1)
    _freeze(world_, frozen=False)
    world_.writer.on = True
    world_.step()
    assert len(world_.calls) == 1
    assert world_.writer.calls == []


def test_a_merge_that_waits_for_its_writer_is_no_wait_for_the_base(world_: World) -> None:
    """The request waited for the base before; that wait ended once the base held it no more."""
    world_.open(1, "a.py", readable=False)
    ident = world_.request(1)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.UNREAD)
    world_.pulls[1].readable = True
    world_.writer.answer, world_.writer.during = executor.UNWRITTEN, None
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)
    assert world_.desk.rows("SELECT base_since FROM hub.merge_request WHERE id = %s", ident) == [(None,)]
    _freeze(world_)
    world_.pulls[1].readable = False
    basewait.waits()
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)


def test_a_merge_the_rule_no_longer_covers_is_no_wait_for_the_base(world_: World) -> None:
    """The author changed while the request waited, and the head contains the base: its own merge write then waits for a
    writer, and nothing ends it, also where the rule covers the pull request again."""
    ident = _waiting(world_, basetake.UNREAD)
    set_pull(world_.checkpoints, 1, author="dev-one")
    world_.pulls[1].readable, world_.pulls[1].seen = True, len(world_.log) - 1
    world_.writer.answer, world_.writer.during = executor.UNWRITTEN, None
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)
    assert world_.desk.rows("SELECT base_since FROM hub.merge_request WHERE id = %s", ident) == [(None,)]
    set_pull(world_.checkpoints, 1, author=AUTHOR)
    _freeze(world_)
    basewait.waits()
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)


@pytest.mark.parametrize("built", [True, False], ids=["built anew", "never built again"])
def test_a_state_that_became_old_only_just_now_ends_no_claimed_request(world_: World, *, built: bool) -> None:
    """The request waited for longer than it may, but not for this read; one that stays old ends it all the same."""
    ident = _waiting(world_, basetake.BUSY)
    _freeze(world_)
    world_.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE type = 'github.push'")
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", basetake.BUSY)
    _freeze(world_, frozen=False)
    world_.push("other.py")
    world_.step(build=False)
    assert _ended(world_, ident) == ("queued", policy.FACTS_PENDING)
    world_.step(STEP if built else basetake.HELD_SECONDS, build=built)
    assert _ended(world_, ident) == (("queued", basetake.TAKING) if built else ("refused", basetake.UNKNOWN))


def test_a_wait_for_a_session_whose_head_is_behind_no_more_is_not_ended(world_: World) -> None:
    """The base went back during the freeze, so the work on the branch holds nothing back any more."""
    ident = _waiting(world_, basetake.BUSY)
    _freeze(world_)
    _taken_back(world_)
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", basetake.BUSY)
    _freeze(world_, frozen=False)
    world_.step()
    assert _ended(world_, ident) == ("merged", None)


@pytest.mark.parametrize("held", ["frozen", "no writer"])
def test_an_unsent_call_on_an_old_state_ends_as_every_old_state_does(world_: World, held: str) -> None:
    ident = _waiting(world_, basetake.UNSENT)
    _hold(world_, held)
    world_.push("other.py")
    world_.step(basetake.HELD_SECONDS, build=False)
    assert _ended(world_, ident) == ("refused", basetake.UNKNOWN)


def test_an_unsent_call_whose_state_became_old_just_now_waits_for_the_next_build(world_: World) -> None:
    ident = _waiting(world_, basetake.UNSENT)
    _freeze(world_)
    world_.step(basetake.HELD_SECONDS / 2)
    world_.push("other.py")
    world_.step(basetake.HELD_SECONDS / 2, build=False)
    assert _ended(world_, ident) == ("queued", basetake.UNSENT)
    world_.step()
    assert _ended(world_, ident) == ("refused", basetake.NOT_SENT)


def _unclear_merge(world: World) -> tuple[str, str]:
    """GitHub merged the first of two with the same file, and the hub has neither the answer nor the event: the first
    one's request, and the second one's, asked for only now on facts from before that merge."""
    world.reader_sees = False
    world.writer.answer = "unclear"
    world.open(1, "a.py")
    world.open(2, "a.py")
    first = world.request(1)
    world.step()
    assert _ended(world, first) == ("queued", executor.UNCLEAR)
    set_pull(world.checkpoints, 1, state="open")
    world.writer.answer = "merged"
    return first, world.request(2)


def _waits_for_the_next_build(world: World, second: str) -> None:
    """Nothing merges on the facts from before the unclear merge, and the next build finds the head behind."""
    world.step(build=False)
    assert _ended(world, second) == ("queued", policy.FACTS_PENDING)
    world.step()
    assert _ended(world, second) == ("queued", basetake.TAKING)
    assert len(world.writer.calls) == 1


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (executor.UNCLEAR, executor.UNCLEAR),
        (executor.READ_FAILED, executor.READ_FAILED),
        ("lease_expired", basetake.UNSENT),
    ],
)
def test_an_unclear_merge_counts_after_its_retry_found_no_writer(
    world_: World, monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    """The retry did not even read GitHub: which repositories the writer reaches was not known then. The reasons
    `unclear` and `read_failed` stay (`requests.PASSING_ENDS`), every other one becomes `UNSENT`
    (`executor._unwritten`), and the merge counts with each."""

    def unknown(_request: Any) -> str | None:
        raise WriterError(SCOPE_UNKNOWN)

    monkeypatch.setattr(world_.writer, "merged_at", unknown)
    first, second = _unclear_merge(world_)
    world_.desk.execute("UPDATE hub.merge_request SET reason = %s WHERE id = %s", before, first)
    world_.desk.execute("UPDATE hub.merge_request SET looked_at = %s WHERE id = %s", world_.hub.clock(), second)
    world_.step(executor.RECHECK_SECONDS, build=False)
    assert state(world_.checkpoints, first)[:3] == ("queued", after, 1)
    _waits_for_the_next_build(world_, second)


def test_an_unclear_merge_counts_after_a_persons_request_took_its_place(world_: World) -> None:
    first, second = _unclear_merge(world_)
    writer = world_.checkpoints.scene.writer
    assert grant(world_.checkpoints, writer.id)[0] == 200
    status, body = ask(world_.checkpoints, writer, 1, head_sha=world_.pulls[1].head)
    assert status == 200, body
    assert _ended(world_, first) == ("cancelled", "superseded")
    assert state(world_.checkpoints, str(body["id"]))[:3] == ("queued", None, 1)
    world_.writer.done = "c" * 40  # what the executor reads at GitHub before it writes for the person
    _waits_for_the_next_build(world_, second)
    assert _ended(world_, str(body["id"])) == ("merged", None)


def test_a_wait_that_ran_out_ends_only_once_no_request_of_its_base_runs(world_: World) -> None:
    ident = _waiting(world_, basetake.BUSY)
    world_.open(2, "elsewhere.py")
    other = world_.request(2)
    _freeze(world_)
    running(world_.checkpoints, other, timedelta(seconds=2 * basetake.HELD_SECONDS))
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", basetake.BUSY)
    running(world_.checkpoints, other, timedelta(seconds=-1))
    world_.step()
    assert _ended(world_, ident) == ("refused", basetake.OCCUPIED)


def test_the_end_of_a_wait_that_ran_out_is_noted_for_the_coordinators_step(
    world_: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-3487 point 5, also where no pass claims the request. Red before: the step waited for its sweep."""
    notes = noted.Noted()
    monkeypatch.setattr(noted, "NOTED", notes)
    ident = _waiting(world_, basetake.BUSY)
    _freeze(world_)
    notes.take()
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("refused", basetake.OCCUPIED)
    assert notes.take()[0] == [(UUID(repo_id(world_.checkpoints)), 1)]


def test_a_request_that_waits_for_something_else_by_now_is_not_ended(
    world_: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another worker put it back between the read of the overdue ones and the lock of its base."""
    ident = _waiting(world_, basetake.BUSY)
    _freeze(world_)
    lock = executor._lock_base
    bases: list[str] = []

    def changed(connection: Any, org: Any, repo: str, base: str) -> bool:
        bases.append(base)
        world_.desk.execute("UPDATE hub.merge_request SET reason = %s WHERE id = %s", executor.REQUEUED, ident)
        return lock(connection, org, repo, base)

    monkeypatch.setattr(executor, "_lock_base", changed)
    world_.step(basetake.HELD_SECONDS + STEP)
    assert bases == ["develop"]
    assert _ended(world_, ident) == ("queued", executor.REQUEUED)


@pytest.mark.parametrize(
    ("wait", "readable", "end"),
    [
        (basetake.UNREAD, True, ("queued", basetake.UNREAD)),
        (basetake.UNSENT, False, ("refused", basetake.UNKNOWN)),
    ],
    ids=["it reads again", "it no longer reads"],
)
def test_a_wait_that_ran_out_is_judged_again_under_the_lock(
    world_: World, monkeypatch: pytest.MonkeyPatch, wait: str, end: tuple[str, str], *, readable: bool
) -> None:
    """The reader keeps new facts between the read of the overdue ones and the lock of the base, and the request still
    waits with the same reason: only the facts under the lock say whether it ends and why. Red before: the first one
    ended `base_unknown` though its state read, the second one with the reason of the facts from before."""
    ident = _waiting(world_, wait)
    _freeze(world_)
    lock = executor._lock_base
    bases: list[str] = []

    def built(connection: Any, org: Any, repo: str, base: str) -> bool:
        bases.append(base)
        world_.pulls[1].readable = readable
        world_.build(1)
        return lock(connection, org, repo, base)

    monkeypatch.setattr(executor, "_lock_base", built)
    world_.step(basetake.HELD_SECONDS + STEP)
    assert bases == ["develop"]
    assert _ended(world_, ident) == end
    if readable:
        _freeze(world_, frozen=False)
        world_.step()
        assert _ended(world_, ident) == ("queued", basetake.TAKING)


def test_one_wait_that_cannot_be_ended_stops_no_other(world_: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world_.open(1, "a.py", readable=False)
    world_.open(2, "b.py", readable=False)
    first, second = world_.request(1), world_.request(2)
    world_.step()
    assert [_ended(world_, each) for each in (first, second)] == [("queued", basetake.UNREAD)] * 2
    _freeze(world_)
    free = basetake.free
    failed: list[UUID] = []

    def broken(connection: Any, pull_: UUID, now: Any) -> None:
        if not failed:
            failed.append(pull_)
            raise RuntimeError("the first one fails")
        free(connection, pull_, now)

    monkeypatch.setattr(basetake, "free", broken)
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, first) == ("queued", basetake.UNREAD)
    assert _ended(world_, second) == ("refused", basetake.UNKNOWN)
    world_.step()
    assert _ended(world_, first) == ("refused", basetake.UNKNOWN)


def test_a_wait_that_is_over_goes_on_after_the_freeze(world_: World) -> None:
    """The work on the branch ended during the freeze: nothing is refused for it."""
    ident = _waiting(world_, basetake.BUSY)
    _freeze(world_)
    world_.desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE type = 'github.push'")
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", basetake.BUSY)
    _freeze(world_, frozen=False)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)


def _unasked(monkeypatch: pytest.MonkeyPatch) -> None:
    """From now on a pass that looks for a wait fails."""
    for name in ("ANY_WAIT", "OVERDUE"):
        monkeypatch.setattr(basetake, name, "SELECT 1 FROM hub.no_such_table")


def test_the_last_wait_that_ends_stops_the_statements_and_the_wake(
    world_: World, monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    world_.open(1, "a.py", readable=False)
    ident = world_.request(1)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.UNREAD)
    world_.pulls[1].readable = True
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("merged", None)
    world_.step()  # finds that no request waits any more
    _unasked(monkeypatch)
    woken.clear()
    world_.step()
    assert not basewait.moved()
    assert woken == []


def _marked(world: World, ident: str) -> bool:
    """Whether the request still carries the begin of a wait for the base."""
    return world.desk.rows("SELECT base_since IS NOT NULL FROM hub.merge_request WHERE id = %s", ident) == [(True,)]


def test_a_call_a_freeze_stopped_leaves_no_wait_for_the_base(world_: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The freeze comes while the token is minted: no pass looks for a wait during it, and its time does not count
    against the call, which is sent once it is over. Red before: every pass asked twice, and after a longer freeze the
    request ended `base_unsent` although GitHub was never asked."""
    ident = _behind(world_, "a.py")
    world_.minting = lambda: _freeze(world_)
    world_.step()
    assert _ended(world_, ident) == ("queued", executor.REQUEUED)
    assert world_.takes() == [(1, 1, "unsent", executor.REQUEUED)]
    assert not _marked(world_, ident)
    world_.step()  # finds that no request waits for the base
    with monkeypatch.context() as unasked:
        _unasked(unasked)
        world_.step(basetake.HELD_SECONDS)
    assert (_ended(world_, ident), world_.calls) == (("queued", executor.REQUEUED), [])
    world_.minting = lambda: None
    _freeze(world_, frozen=False)
    world_.step()
    assert _ended(world_, ident) == ("queued", basetake.TAKING)
    assert [call[3] for call in world_.calls] == [1]


def test_a_freeze_during_the_assessment_leaves_no_wait_to_ask_for(
    world_: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request waited for the base before, and the claim that looks at it again meets the freeze: it waits for the
    end of the freeze then, whatever mark its earlier wait left. Red before: every pass asked twice."""
    ident = _waiting(world_, basetake.BUSY)
    world_.engine.during = lambda: _freeze(world_)
    world_.step(executor.RECHECK_SECONDS + 1)
    assert _ended(world_, ident) == ("queued", executor.REQUEUED)
    assert _marked(world_, ident)
    world_.step()  # finds that no request waits for the base
    _unasked(monkeypatch)
    world_.step()
    assert _ended(world_, ident) == ("queued", executor.REQUEUED)


def test_a_request_the_process_before_puts_back_during_a_deploy_is_found(
    world_: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new process asked when nothing waited yet; the old one then puts a request back, which it cannot tell."""
    now = [1000.0]
    monkeypatch.setattr(basewait, "_monotonic", lambda: now[0])
    basewait.forget()
    world_.step()
    with monkeypatch.context() as older:
        older.setattr(basewait, "waits", lambda: None)
        ident = _waiting(world_, basetake.UNREAD)
    _freeze(world_)
    world_.step(basetake.HELD_SECONDS + STEP)
    assert _ended(world_, ident) == ("queued", basetake.UNREAD)  # this pass does not ask: not one statement per pass
    now[0] += basewait.REPEAT_SECONDS
    world_.step()
    assert _ended(world_, ident) == ("refused", basetake.UNKNOWN)
    world_.step()
    now[0] += basewait.OVERLAP_SECONDS
    _unasked(monkeypatch)
    world_.step()


def test_a_wait_told_while_a_pass_reads_the_database_is_kept(woken: list[str]) -> None:
    """Follow-up of #5251: the pass read that nothing waits just before the commit of a cancel, which told its wait
    before the pass learned the answer. An event still begins a pass. Red before: the answer erased that wait."""
    basewait.waits()
    assert basewait.asks()
    basewait.waits()
    basewait.learn(False)
    assert basewait.moved()
    assert basewait.asks()
    basewait.learn(False)  # nothing was told since this pass asked
    assert not basewait.moved()
    assert woken == [basewait.EXECUTE_JOB]


def test_a_new_process_asks_for_the_waits_of_the_one_before_it_a_few_times(monkeypatch: pytest.MonkeyPatch) -> None:
    now, asked = [1000.0], 0
    monkeypatch.setattr(basewait, "_monotonic", lambda: now[0])
    basewait.forget()
    for _ in range(1000):  # a pass every 10 seconds
        if basewait.asks():
            basewait.learn(False)
            asked += 1
        now[0] += 10
    assert asked == basewait.OVERLAP_SECONDS / basewait.REPEAT_SECONDS + 1
    basewait.waits()
    assert basewait.asks()


def test_no_statement_looks_for_a_wait_while_nothing_waits(world_: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _unasked(monkeypatch)
    world_.open(1, "a.py")
    ident = world_.request(1)
    world_.step()
    assert _ended(world_, ident) == ("merged", None)
    world_.writer.on = False
    world_.step()
    basewait.waits()
    with pytest.raises(psycopg.errors.UndefinedTable):
        world_.step()


def test_a_wait_of_an_earlier_process_is_known_after_the_first_pass(world_: World, woken: list[str]) -> None:
    _waiting(world_, basetake.BUSY)
    basewait.forget()
    assert not basewait.moved()
    world_.step(2)
    woken.clear()
    assert basewait.moved()
    assert woken == [basewait.EXECUTE_JOB]


def test_an_unsent_order_used_again_takes_the_next_round(world_: World) -> None:
    """Its tip came back after a call for another one was made, which counts."""
    _behind(world_, "a.py")
    first = world_.tip
    world_.answer = lambda: basetake.UNSENT
    world_.step()
    world_.push("other.py")
    world_.answer = _lost
    world_.step(executor.RECHECK_SECONDS + 1)
    world_.move(first)
    world_.answer = lambda: None
    world_.step(basetake.CONFIRM_SECONDS + 1)
    assert [call[3] for call in world_.calls] == [1, 1, 2]
    assert world_.calls[-1][2] == first
    assert world_.takes() == [(1, 1, "sent", None), (1, 2, "sent", None)]


def test_a_head_that_moved_by_a_lost_base_merge_is_no_refusal(world_: World) -> None:
    """GitHub made the first merge, its answer was lost and its event is late. The base moves, so the next call names
    the old head, which GitHub no longer finds: the request ends as for every moved head."""
    ident = _behind(world_, "a.py")
    world_.answer = _lost
    world_.step()
    world_.push("other.py")
    world_.answer = lambda: basetake.MOVED
    world_.step(basetake.CONFIRM_SECONDS + 1)
    assert len(world_.calls) == 2
    assert _ended(world_, ident) == ("refused", "stale_head")
    world_.take_in(1)
    world_.finish()
    assert len(world_.calls) == 2


def test_a_lost_merge_answer_and_its_late_push_merge_nothing_on_the_older_state(world_: World) -> None:
    """GitHub merged one of two with the same file, but the hub has neither the answer nor the event of the base."""
    world_.reader_sees = False
    world_.writer.answer = "unclear"
    world_.open(1, "a.py")
    world_.open(2, "a.py")
    first, second = world_.request(1), world_.request(2)
    world_.step()
    assert _ended(world_, first) == ("queued", executor.UNCLEAR)
    world_.step(build=False)
    assert _ended(world_, second) == ("queued", policy.FACTS_PENDING)
    world_.step()
    assert _ended(world_, second) == ("queued", basetake.TAKING)
    assert len(world_.writer.calls) == 1


def test_an_order_never_released_for_the_send_makes_no_head_the_hubs(world_: World) -> None:
    """The hub stopped before the send, and somebody else merged the base into that head without a signature."""
    _behind(world_, "a.py")
    world_.minting = _stopped
    with pytest.raises(KeyboardInterrupt):
        world_.step()
    assert world_.desk.rows("SELECT state, sent_at FROM hub.base_take") == [("sent", None)]
    world_.take_in(1)
    world_.pulls[1].verified = False
    world_.step()
    new = world_.request(1)
    world_.step()
    assert _ended(world_, new) == ("merged", None)


def _released(world: World) -> None:
    """An admin of the repository releases the present head's change of the rules documents (ADR-4767)."""
    now, repo = world.hub.clock(), repo_id(world.checkpoints)
    world.desk.execute(
        "INSERT INTO hub.github_right (repo_id, account_id, org_id, role, read_at) VALUES (%s, 101, %s, 'admin', %s)"
        " ON CONFLICT DO NOTHING",
        *(repo, world.desk.org, now),
    )
    world.desk.execute(
        "INSERT INTO hub.rules_release (id, org_id, repo_id, number, head_sha, person_id, account_id, role_read_at,"
        " released_at) VALUES (%s, %s, %s, 1, %s, %s, 101, %s, %s)",
        *(uuid7(), world.desk.org, repo, world.pulls[1].head, world.checkpoints.scene.admin.id, now, now),
    )


def test_a_base_merge_ends_an_admins_release_of_the_rules_documents(world_: World) -> None:
    """The release names one head, and the base merge makes another one: it is released anew before it merges."""
    world_.open(1, "CONTRIBUTING.md", rules="only")
    _released(world_)
    world_.push("CONTRIBUTING.md")
    old = world_.request(1)
    world_.step()
    assert _ended(world_, old) == ("queued", basetake.TAKING)
    world_.step()
    new = world_.request(1)
    world_.step()
    assert _ended(world_, new) == ("refused", executor.FAILED)
    assert world_.desk.rows("SELECT blockers FROM hub.merge_request WHERE id = %s", new) == [(["rules_release"],)]
    assert world_.writer.calls == []
    _released(world_)
    again = world_.request(1, "-released")
    world_.step()
    assert _ended(world_, again) == ("merged", None)


def test_the_audit_names_what_held_the_request_in_printable_ascii() -> None:
    def named(check: str) -> object:
        return basetake.named(basetake.Found(basetake.NOT_GREEN, check=check))

    assert named("Pr\u00fcfung / unit") == {"missing_check": "Pr?fung / unit"}
    assert named("x" * 256) == {"missing_check": "x" * 256}
    assert named("x" * 257) == {"missing_check": "x" * 253 + "..."}
    assert basetake.named(basetake.Found("merge_check_red", run=7)) == {"check_run": 7}
    assert basetake.named(basetake.Found(basetake.PLACE)) is None


def test_the_times_in_the_statements_are_the_constants() -> None:
    """The statements name their intervals as text, since their parameters are those of the pass."""
    assert basetake.CONFIRM_SECONDS == executor.CONFIRM_SECONDS == 600
    assert basetake.holds("now()").count("interval '10 minutes'") == 1
    assert basetake.left_out("now()").count("interval '10 minutes'") == 2
    assert basetake._OLDER.count("interval '10 minutes'") == 1
    assert basetake.left_out("now()").count(f"interval '{basetake.HELD_SECONDS // 60} minutes'") == 1
    assert f"interval '{executor.RECHECK_SECONDS} seconds'" in executor._PASS
    assert basetake.HELD_SECONDS == executor.FACTS_WAIT_SECONDS
