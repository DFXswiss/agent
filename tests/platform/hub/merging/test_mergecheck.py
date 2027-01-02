"""U-HUB-merging (ADR-1660 section 4, "The merge result is checked"): the hub's own requests merge only where the light
checks were green on the content the base will have, several of them with one run, and the one that turns them red ends.

`Checked` plays GitHub, its runners and the mirror around the executor and the job `merging.check`: the base with the
pull requests it holds, the branch of a group, and the light runs of each commit, which are red where `broken` says so
of the pull requests in it. At every merge of the hub it checks what the rule promises: the base does not turn red."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.coordinator import light
from agent_hub.merging import basetake, mergecheck, requests
from agent_hub.merging import signals as merging_signals
from agent_hub.merging.mergecheck import Built, Member, Order, Seen, State, Verdict
from agent_hub.merging.policy import Pinned, Written
from agent_hub.pulls import owner
from agent_hub.pulls.redbranch import told
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Writer, ask, grant, repo_id, set_pull
from tests.platform.hub.merging.test_basetake import STEP, World, _audits, _ended, sha

GITHUB = 4242
REPO = "dfxswiss/agent"
FILES = ("platform-pr-check.yml", "platform-static.yml")
Content = frozenset[int]


@dataclass
class Merger(Writer):
    """The writer whose merge answers the commit GitHub made, the new head of the base."""

    world: Checked | None = None

    def merge(self, request: Pinned, method: str) -> Written:
        written = super().merge(request, method)
        assert self.world is not None
        return replace(written, merge_sha=self.world.tip) if written.outcome == "merged" else written


class Checked(World):
    """The world of the merge check (module docstring)."""

    def __init__(
        self,
        checkpoints: Checkpoints,
        broken: Callable[[Content], bool] = lambda _held: False,
        *,
        setting: bool | None = True,
    ) -> None:
        """`setting` is `merge_result` of the merge rule of the base, None without a rule."""
        self.broken = broken
        self.held: Content = frozenset()
        self.groups: list[tuple[int, ...]] = []
        self.content: dict[str, Content] = {}
        self.conflicting: frozenset[int] = frozenset()
        self.refusing: frozenset[int] = frozenset()
        self.fails: str | None = None
        self.strict = True
        self.runs = itertools.count(1000)
        super().__init__(checkpoints)
        self.writer = Merger(during=self._merged, world=self)
        self.desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", GITHUB, repo_id(checkpoints))
        self._head(self.tip, None)
        self.content[self.tip] = self.held
        mergecheck.BUILDER[0] = self.builder
        if setting is not None:
            self.rule(on=setting)

    def rule(self, *, on: bool, repo: str = REPO, base: str = "develop") -> None:
        """The setting of the organization, as an admin's save stores it."""
        self.desk.execute(
            "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, merge_result, set_at)"
            " VALUES (%s, %s, %s, 'both', 'all', %s, now()) ON CONFLICT (org_id, repo, base) DO UPDATE"
            " SET merge_result = EXCLUDED.merge_result, set_at = EXCLUDED.set_at",
            *(self.desk.org, repo, base, on),
        )

    def _head(self, tip: str, before: str | None) -> None:
        self.desk.execute(
            "INSERT INTO hub.core_branch_head (branch_id, org_id, head_sha, before_sha, seen_at)"
            " SELECT b.id, b.org_id, %s, %s, %s FROM hub.core_branch b WHERE b.repo_id = %s",
            *(tip, before, self.hub.clock(), repo_id(self.checkpoints)),
        )

    def move(self, tip: str, *files: str, seen: bool = True) -> None:
        before = self.tip
        super().move(tip, *files, seen=seen)
        self.content[tip] = self.held
        if seen:
            self._head(tip, before)

    def _merged(self) -> None:
        head = self.writer.calls[-1][1]
        [found] = [each for each in self.pulls.values() if each.head == head]
        was, self.held = self.held, self.held | {found.number}
        if self.strict:
            assert self.broken(was) or not self.broken(self.held), f"#{found.number} turned the base red"
        found.open = False
        self.hub.clock.advance(1)
        self.push(*found.files)
        set_pull(self.checkpoints, found.number, state="merged")

    def by_hand(self, number: int) -> None:
        """Somebody merges a pull request the hub has no request for."""
        self.held = self.held | {number}
        self.push(f"hand{number}.py")

    def builder(self, order: Order) -> Built:
        assert order.tip == self.tip
        if self.fails is not None:
            raise mergecheck.BuildFailed(self.fails)
        merged = tuple(each for each in order.members if each.number not in self.conflicting | self.refusing)
        left = tuple(each for each in order.members if each.number in self.conflicting)
        refused = tuple(each for each in order.members if each.number in self.refusing)
        if not merged:
            return Built(None, (), left, left, refused)
        commit = sha("group", len(self.groups))
        self.groups.append(tuple(each.number for each in merged))
        self.content[commit] = self.held | {each.number for each in merged}
        return Built(commit, merged, left, left, refused)

    def run(self, commit: str, conclusion: str | None = None, files: tuple[str, ...] = FILES) -> int:
        """The light runs of a commit end, by default as `broken` says; the ID of the first one."""
        word = conclusion or ("failure" if self.broken(self.content[commit]) else "success")
        idents = [next(self.runs) for _file in files]
        for ident, file in zip(idents, files, strict=True):
            self.desk.execute(
                "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
                " status, conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source, owner,"
                " event) VALUES (%s, %s, %s, 1, %s, 1, 'completed', %s, '{}', %s, sha256('x'), 1, %s, %s, 'delivery',"
                " 'dfxswiss', 'workflow_dispatch')",
                *(ident, GITHUB, commit, f".github/workflows/{file}", word, *[self.hub.clock()] * 3),
            )
        return idents[0]

    @property
    def kept(self) -> State:
        [(found,)] = self.desk.rows("SELECT merge_check FROM hub.core_branch")
        return mergecheck.load(found)

    def behind(self, *numbers: int) -> dict[int, str]:
        """Pull requests of files of their own whose heads do not contain the newest base, and their requests."""
        for number in numbers:
            self.open(number, f"own{number}.py")
        self.push("other.py")
        return {number: self.request(number) for number in numbers}

    def turn(self, seconds: float = STEP) -> None:
        """A pass of the executor and one of the check."""
        self.step(seconds)
        mergecheck.run_pass(self.hub.pool, self.hub.clock)

    def finished(self, requests_: dict[int, str], turns: int = 400) -> dict[int, str]:
        """Passes, with the runs of every group and every head of the base, until each request ended; the ends."""
        for _ in range(turns):
            for commit in (self.kept.commit, self.tip):
                known = "SELECT 1 FROM hub.gh_workflow_run WHERE head_sha = %s LIMIT 1"
                if commit is not None and not self.desk.rows(known, commit):
                    self.run(commit)
            self.turn()
            ends = {number: _ended(self, ident)[0] for number, ident in requests_.items()}
            if not {"queued", "running"} & set(ends.values()):
                return ends
        raise AssertionError(f"still waiting: {ends}, {self.kept}")


@pytest.fixture
def world(checkpoints: Checkpoints) -> Checked:
    return Checked(checkpoints)


def test_a_head_that_contains_the_newest_base_is_checked_as_well(world: Checked) -> None:
    """Its own light checks judged neither the whole lists of the release gate nor the time of the merge."""
    world.open(1, "a.py")
    ident = world.request(1)
    world.turn()
    assert _ended(world, ident) == ("queued", requests.CHECK_WAIT)
    assert world.finished({1: ident}) == {1: "merged"}
    assert world.groups == [(1,)]


@pytest.mark.parametrize(
    ("left", "ignored", "held"),
    [
        (timedelta(minutes=-1), None, True),
        (timedelta(minutes=30), None, True),
        (timedelta(hours=20), None, False),
        (timedelta(minutes=-1), timedelta(days=2), False),
        (timedelta(minutes=-1), timedelta(minutes=30), True),
        (timedelta(minutes=-1), timedelta(days=40), True),
    ],
)
def test_a_row_that_gets_too_old_blames_nobody_and_its_renewal_merges(
    checkpoints: Checkpoints, *, left: timedelta, ignored: timedelta | None, held: bool
) -> None:
    """Number 3 renews the row; the last run of the base was green. Without such a row 1 and 2 are red by themselves."""
    world = Checked(checkpoints, broken=lambda content: 3 not in content and bool(content))
    world.strict = False
    now = world.hub.clock()
    keys = (world.desk.org, repo_id(checkpoints))
    world.desk.execute(
        "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at)"
        " VALUES (%s, %s, 'develop', 'response-times', 'x.csv', repeat('a', 40), %s)",
        *(*keys, now),
    )
    world.desk.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, ignored_until)"
        " VALUES (%s, %s, 'develop', 'response-times', 'GET /a', 'run', %s, %s)",
        *(*keys, now - owner.MAX_AGE + left, None if ignored is None else now + ignored),
    )
    asked = world.behind(1, 2)
    world.run(world.tip, "success")
    if not held:
        assert world.finished(asked) == {1: "refused", 2: "refused"}
        return
    for _ in range(60):
        if world.kept.commit is not None:
            world.run(world.kept.commit)
        world.turn()
    assert world.kept.blamed == ()
    assert {_ended(world, ident) for ident in asked.values()} == {("queued", requests.CHECK_WAIT)}
    assert len(world.groups) <= 3  # all of them, then each alone, and nothing more until somebody else comes
    world.open(3, "own3.py")
    assert world.finished({3: world.request(3)}) == {3: "merged"}


def test_several_wait_for_one_run_and_then_merge_without_a_base_merge(world: Checked) -> None:
    asked = world.behind(1, 2, 3)
    world.turn()
    assert {_ended(world, ident) for ident in asked.values()} == {("queued", requests.CHECK_WAIT)}
    assert world.leads(1)  # the guard of open pull requests starts no session for it
    world.turn()
    assert world.groups == [(1, 2, 3)]
    for _ in range(3):  # no result yet: nothing merges, nothing is built again
        world.turn()
    assert (world.writer.calls, len(world.groups)) == ([], 1)
    world.run(str(world.kept.commit), files=FILES[:1])
    world.turn()
    assert world.kept.phase == mergecheck.RUNNING  # one workflow of two
    world.run(str(world.kept.commit), files=FILES[1:])
    for _ in range(5):
        world.turn()
    assert {_ended(world, ident) for ident in asked.values()} == {("merged", None)}
    assert (len(world.groups), world.calls) == (1, [])


def test_two_that_are_red_together_the_first_merges_and_the_other_ends_with_its_run(checkpoints: Checkpoints) -> None:
    world = Checked(checkpoints, broken=lambda held: {2, 3} <= held)
    asked = world.behind(1, 2, 3, 4)
    ends = world.finished(asked)
    assert ends == {1: "merged", 2: "merged", 3: "refused", 4: "merged"}
    assert world.groups[:3] == [(1, 2, 3, 4), (1, 2), (3,)]
    assert _ended(world, asked[3]) == ("refused", requests.CHECK_RED)
    [told] = [row for row in _audits(world) if row.get("check_run") is not None]
    assert world.groups.count((3,)) == 2  # red alone twice, never for one red run
    alone = sha("group", max(at for at, group in enumerate(world.groups) if group == (3,)))
    [(red,)] = world.desk.rows("SELECT max(id) FROM hub.gh_workflow_run WHERE head_sha = %s", alone)
    assert (told["event"], told["reason"], told["check_run"]) == ("refused", requests.CHECK_RED, red)


def test_a_test_that_is_red_only_once_holds_nobody_back(world: Checked) -> None:
    asked = world.behind(1)
    world.turn()
    world.turn()
    world.run(str(world.kept.commit), "failure")
    assert world.finished(asked) == {1: "merged"}
    assert world.groups == [(1,), (1,)]


@pytest.mark.parametrize("ended", ["cancelled", "timed_out"])
def test_a_run_without_a_result_says_nothing_and_is_done_again(world: Checked, ended: str) -> None:
    asked = world.behind(1, 2)
    world.turn()
    world.turn()
    world.run(str(world.kept.commit), ended)
    assert world.finished(asked) == {1: "merged", 2: "merged"}
    assert world.groups == [(1, 2), (1, 2)]


@pytest.mark.parametrize("green", [False, True])
def test_a_merge_by_hand_voids_the_result(checkpoints: Checkpoints, *, green: bool) -> None:
    """Number 9 and number 2 are red together: the group of 1 and 2 was green before 9 came in."""
    world = Checked(checkpoints, broken=lambda held: {2, 9} <= held)
    asked = world.behind(1, 2)
    world.turn()
    world.turn()
    if green:
        world.run(str(world.kept.commit))
    world.by_hand(9)
    assert world.finished(asked) == {1: "merged", 2: "refused"}
    assert world.groups[0] == (1, 2)


def test_where_the_base_is_red_the_repair_merges_and_nobody_is_blamed_for_it(checkpoints: Checkpoints) -> None:
    """The base needs number 3, and number 1 is red by itself: so a group of all is red too."""
    world = Checked(checkpoints, broken=lambda held: 3 not in held or 1 in held)
    asked = world.behind(1, 2, 3)
    ends = world.finished(asked)
    assert ends == {1: "refused", 2: "merged", 3: "merged"}
    assert world.groups[:2] == [(1, 2, 3), (3,)]


def test_two_renewals_that_come_one_after_the_other_merge_together(checkpoints: Checkpoints) -> None:
    """The base is green only with both; before, each was tried alone once and none ever again."""
    world = Checked(checkpoints, broken=lambda held: not {1, 2} <= held)
    world.strict = False
    first = world.behind(1)
    for _ in range(5):
        for commit in (world.kept.commit, world.tip):
            if commit is not None:
                world.run(commit)
        world.turn()
    assert (world.groups, world.kept.broken) == ([(1,)], world.tip)
    world.open(2, "own2.py")
    assert world.finished({**first, 2: world.request(2)}) == {1: "merged", 2: "merged"}
    assert world.groups[-1] == (1, 2)


def test_a_repair_that_was_red_by_chance_is_tried_again(checkpoints: Checkpoints) -> None:
    world = Checked(checkpoints, broken=lambda held: 1 not in held)
    asked = world.behind(1)
    world.turn()
    world.turn()
    world.run(world.tip)
    world.run(str(world.kept.commit), "failure")
    world.turn()
    assert world.kept.broken == world.tip
    assert world.finished(asked) == {1: "merged"}
    assert world.groups == [(1,), (1,)]


def test_a_base_that_is_a_green_group_counts_as_green_before_its_own_run(checkpoints: Checkpoints) -> None:
    """No run of the base ever ends, as where each merge cancels the one before; the cause is named all the same."""
    world = Checked(checkpoints, broken=lambda held: 2 in held)
    asked = world.behind(1, 2)
    for _ in range(80):
        if world.kept.commit is not None and world.kept.phase == mergecheck.RUNNING:
            world.run(world.kept.commit)
        world.turn()
    assert _ended(world, asked[1]) == ("merged", None)
    assert _ended(world, asked[2]) == ("refused", requests.CHECK_RED)


def test_a_head_rests_while_the_base_has_no_result(checkpoints: Checkpoints) -> None:
    world = Checked(checkpoints, broken=lambda held: 1 in held)
    asked = world.behind(1)
    for _ in range(80):
        if world.kept.commit is not None:
            world.run(world.kept.commit)
        world.turn()
    assert world.groups == [(1,), (1,)]  # and no run more for it
    assert _ended(world, asked[1]) == ("queued", requests.CHECK_WAIT)
    world.run(world.tip)
    world.turn()
    world.turn()
    assert _ended(world, asked[1]) == ("refused", requests.CHECK_RED)


def test_a_member_github_refuses_holds_nobody_back_and_ends(world: Checked) -> None:
    world.refusing = frozenset({1})
    asked = world.behind(1, 2, 3)
    assert world.finished(asked) == {1: "refused", 2: "merged", 3: "merged"}
    assert world.groups == [(2, 3)]
    assert _ended(world, asked[1]) == ("refused", mergecheck.REFUSED)


def test_a_member_that_conflicts_is_left_out_and_looked_at_anew(world: Checked) -> None:
    world.conflicting = frozenset({2})
    asked = world.behind(1, 2, 3)
    world.turn()
    world.turn()
    assert world.groups == [(1, 3)]
    [(looked,)] = world.desk.rows("SELECT looked_at FROM hub.merge_request WHERE id = %s", asked[2])
    assert looked is None
    world.conflicting = frozenset()
    assert set(world.finished(asked).values()) == {"merged"}


def test_a_build_that_fails_is_tried_again_after_its_time(world: Checked) -> None:
    asked = world.behind(1)
    world.fails = "github_500"
    world.turn()
    world.turn()
    assert world.kept.phase == mergecheck.IDLE
    world.fails = None
    world.turn()
    assert world.groups == []
    assert world.finished(asked) == {1: "merged"}


def test_a_new_head_leaves_the_group_and_the_others_are_checked_again(world: Checked) -> None:
    asked = world.behind(1, 2)
    world.turn()
    world.turn()
    world.new_head(1, sha("pushed"), [sha("somebody's commit")])
    ends = world.finished(asked)
    assert ends == {1: "refused", 2: "merged"}
    assert world.groups == [(1, 2), (2,)]


def test_a_persons_request_is_never_held(world: Checked) -> None:
    writer = world.checkpoints.scene.writer
    world.open(1, "a.py")
    world.push("other.py")
    assert grant(world.checkpoints, writer.id)[0] == 200
    status, body = ask(world.checkpoints, writer, 1, head_sha=world.pulls[1].head)
    assert status == 200, body
    world.turn()
    assert _ended(world, str(body["id"])) == ("merged", None)


def test_without_a_builder_the_base_rule_alone_holds(world: Checked) -> None:
    mergecheck.BUILDER[0] = None
    asked = world.behind(1)
    world.turn()
    assert _ended(world, asked[1]) == ("queued", basetake.TAKING)


def test_the_rule_reaches_only_a_base_whose_setting_is_on(world: Checked) -> None:
    def reached(base: str = "develop", org: object = None) -> bool:
        row = (None, org or world.desk.org, None, REPO, None, base)
        with world.hub.pool.connection() as connection:
            return mergecheck.covers(connection, row) is not None

    assert (reached(), reached("next"), reached(org=UUID(int=1))) == (True, False, False)
    world.rule(on=False)
    assert not reached()


@pytest.mark.parametrize("setting", [None, False], ids=["no rule", "off"])
def test_where_the_setting_is_off_the_base_rule_alone_holds(checkpoints: Checkpoints, setting: bool | None) -> None:
    world = Checked(checkpoints, setting=setting)
    asked = world.behind(1)
    world.turn()
    assert _ended(world, asked[1]) == ("queued", basetake.TAKING)
    assert (world.groups, world.kept) == ([], State())
    world.finish()
    assert len(world.calls) == 1


def test_a_setting_turned_off_ends_the_group_and_whoever_waits_goes_on(world: Checked) -> None:
    """Red before the job looked at a base whose setting is off: both waited for half an hour."""
    asked = world.behind(1, 2)
    world.turn()
    world.turn()
    assert world.kept.phase == mergecheck.RUNNING
    world.rule(on=False)
    world.turn()
    assert world.kept.phase == mergecheck.IDLE
    for _ in range(5):
        world.turn()
    assert _ended(world, asked[1]) == ("refused", "stale_head")  # the base is taken in, one after the other
    assert _ended(world, asked[2]) == ("queued", basetake.PLACE)
    world.finish()
    assert [call[0] for call in world.calls] == [1, 2]
    assert len(world.groups) == 1


def test_a_repository_without_a_known_light_workflow_is_never_stuck(
    world: Checked, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setting is on, but nothing could turn green: it counts as off, also for a request that waits already."""
    asked = world.behind(1)
    world.turn()
    assert _ended(world, asked[1]) == ("queued", requests.CHECK_WAIT)
    monkeypatch.setattr(light, "LIGHT", {})
    for _ in range(3):
        world.turn()
    assert [call[0] for call in world.calls] == [1]
    world.finish()


def test_a_freeze_builds_nothing(world: Checked) -> None:
    asked = world.behind(1)
    world.turn()
    world.turn()
    world.desk.execute("UPDATE hub.core_branch SET merge_check = NULL")
    world.desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())"
        " ON CONFLICT (org_id) DO UPDATE SET frozen = true",
        *(world.desk.org, world.checkpoints.scene.admin.id),
    )
    world.turn(mergecheck.SPACING_SECONDS)
    assert len(world.groups) == 1
    assert _ended(world, asked[1]) == ("queued", requests.CHECK_WAIT)


def test_two_processes_never_keep_over_each_other(world: Checked) -> None:
    [(branch,)] = world.desk.rows("SELECT id FROM hub.core_branch")
    first, second = State(group="one"), State(group="two")
    assert mergecheck._keep(world.hub.pool, branch, None, first)
    assert not mergecheck._keep(world.hub.pool, branch, None, second)
    assert world.kept == first
    assert mergecheck._keep(world.hub.pool, branch, mergecheck.dump(first), second)


def test_a_pass_without_work_reads_one_statement_and_changes_nothing(world: Checked) -> None:
    assert mergecheck.run_pass(world.hub.pool, world.hub.clock) == 0
    assert world.desk.rows("SELECT merge_check FROM hub.core_branch") == [(None,)]


# The pure rules.

NOW = datetime(2027, 1, 2, 10, tzinfo=UTC)
A, B, C = (Member(UUID(int=number), number, f"{number:040x}") for number in (1, 2, 3))
TIP, NEXT = "d" * 40, "e" * 40
RUNNING = State(mergecheck.RUNNING, "g", TIP, (A, B), "c" * 40, NOW, NOW)
OPEN = frozenset({A.request, B.request})


def _seen(**values: Any) -> Seen:
    return Seen(**{"now": NOW + timedelta(seconds=30), "tip": TIP, "open": OPEN, **values})


def test_the_kept_state_comes_back_and_one_out_of_form_counts_as_none() -> None:
    state = replace(RUNNING, suspects=(A.head,), broken=TIP, passed=(B.head,), blamed=((C.head, 7),))
    state = replace(state, rest=NOW, alone=A.head, tried=(A.head, B.head), proven=NEXT)
    state = replace(state, unsure=((B.head, TIP, 8),), refused=((C.head, 2),))
    assert mergecheck.load(mergecheck.dump(state)) == state
    for kept in (None, 7, {}, {**mergecheck.dump(state), "phase": "other"}, {**mergecheck.dump(state), "at": None}):
        assert mergecheck.load(kept) == State()
    assert mergecheck.load({**mergecheck.dump(state), "members": [["x"]]}) == State()


@pytest.mark.parametrize(
    ("way", "found"),
    [
        ([(NEXT, TIP)], [NEXT]),
        ([(NEXT, "f" * 40), ("f" * 40, TIP), (TIP, None)], [NEXT, "f" * 40]),
        ([(TIP, None)], []),
        ([(NEXT, None)], None),
        ([(NEXT, "f" * 40)], None),
        ([], None),
    ],
)
def test_the_heads_since_the_group_began(way: list[Any], found: list[str] | None) -> None:
    assert mergecheck.between(way, TIP) == found


def test_what_the_newest_run_of_each_workflow_says() -> None:
    files = ("a", "b")

    def said(*runs: tuple[str, int, str, str | None]) -> Verdict:
        return mergecheck.verdict([(TIP, *run) for run in runs], TIP, files)

    begun = Verdict(begun=True)
    assert said(("a", 1, "completed", "success")) == begun
    assert said(("a", 1, "completed", "success"), ("b", 2, "in_progress", None)) == begun
    assert said(("a", 1, "completed", "success"), ("b", 2, "completed", "neutral")).word == mergecheck.PASSED
    assert said(("a", 1, "in_progress", None), ("b", 2, "completed", "failure")) == Verdict(mergecheck.FAILED, 2)
    assert said(("a", 1, "completed", "cancelled")).word == mergecheck.LOST
    assert said(("a", 3, "in_progress", None), ("a", 1, "completed", "failure")) == begun  # the newest one counts
    assert mergecheck.verdict([], None, ()) == Verdict()


def test_a_group_that_gets_no_end_is_dropped_after_its_time() -> None:
    late = {
        mergecheck.BUILDING: mergecheck.BUILD_SECONDS,
        mergecheck.RUNNING: mergecheck.RESULT_SECONDS,
        mergecheck.GREEN: mergecheck.GREEN_SECONDS,
    }
    for phase, seconds in late.items():
        state = replace(RUNNING, phase=phase)
        assert mergecheck.settle(state, _seen(now=NOW + timedelta(seconds=seconds - 1))) == state
        assert mergecheck.settle(state, _seen(now=NOW + timedelta(seconds=seconds))).phase == mergecheck.IDLE
    # a run the hub knows may wait for its runner
    waits = _seen(now=NOW + timedelta(seconds=mergecheck.RESULT_SECONDS), group=Verdict(begun=True))
    assert mergecheck.settle(RUNNING, waits) == RUNNING
    late_run = replace(waits, now=NOW + timedelta(seconds=mergecheck.RUN_SECONDS))
    assert mergecheck.settle(RUNNING, late_run).phase == mergecheck.IDLE


def test_a_member_that_merges_right_now_keeps_the_group() -> None:
    green = replace(RUNNING, phase=mergecheck.GREEN)
    assert mergecheck.settle(green, _seen(stands=False, busy=True)) == green
    assert mergecheck.settle(green, _seen(stands=False)).phase == mergecheck.IDLE


def test_a_head_is_blamed_only_when_it_is_red_alone_twice_and_the_base_is_green() -> None:
    red, green = Verdict(mergecheck.FAILED, 9), Verdict(mergecheck.PASSED)
    alone = replace(RUNNING, members=(A,), suspects=(A.head, B.head))  # red in a group before
    once = mergecheck.settle(alone, _seen(group=red, base=green))
    assert (once.suspects, once.alone, once.blamed) == ((A.head,), A.head, ())
    again = replace(alone, suspects=(A.head,), alone=A.head)
    assert mergecheck.settle(again, _seen(group=red, base=green)).blamed == ((A.head, 9),)
    assert mergecheck.settle(again, _seen(group=red, base=Verdict(mergecheck.FAILED))).blamed == ()


@pytest.mark.parametrize("word", [mergecheck.OPEN, mergecheck.LOST])
def test_a_head_red_twice_rests_until_the_base_has_a_result_or_moves(word: str) -> None:
    again = replace(RUNNING, members=(A,), suspects=(A.head,), alone=A.head)
    rests = mergecheck.settle(again, _seen(group=Verdict(mergecheck.FAILED, 9), base=Verdict(word)))
    assert (rests.phase, rests.blamed, rests.unsure) == (mergecheck.IDLE, (), ((A.head, TIP, 9),))
    later = _seen(now=NOW + timedelta(hours=1), waiting=(A, B), base=Verdict(word))
    assert mergecheck.choose(mergecheck.settle(rests, later), later, "g").members == (B,)
    assert mergecheck.settle(rests, _seen(base=Verdict(mergecheck.PASSED))).blamed == ((A.head, 9),)
    for seen in (_seen(base=Verdict(mergecheck.FAILED)), _seen(tip=NEXT), _seen(tip=NEXT, base=later.base)):
        settled = mergecheck.settle(rests, seen)
        assert (settled.blamed, settled.unsure) == ((), ())
    assert mergecheck.settle(rests, _seen(tip=None, base=Verdict(mergecheck.PASSED))) == rests


def test_a_group_that_merged_proves_the_base_only_as_the_hubs_newest_merge() -> None:
    green = replace(RUNNING, phase=mergecheck.GREEN)
    done: dict[str, Any] = {"tip": NEXT, "open": frozenset()}
    assert mergecheck.settle(green, _seen(**done, own=True)).proven == NEXT
    assert mergecheck.settle(green, _seen(**done)).proven is None
    assert mergecheck.settle(green, _seen(open=frozenset(), tip=None)) == green  # the push event is on its way


def test_on_a_red_base_all_are_tried_together_then_each_alone_and_later_again() -> None:
    red = Verdict(mergecheck.FAILED, 9)
    state = State(broken=TIP, tried=_all(A, B), hold=NOW)
    seen = _seen(waiting=(A, B), base=red)
    order = []
    for _ in range(2):
        state = mergecheck.choose(state, seen, "g")
        order.append(state.members)
        state = mergecheck.settle(replace(state, phase=mergecheck.RUNNING), replace(seen, group=red))
    assert order == [(B,), (A,)]
    assert mergecheck.choose(state, seen, "g") == state
    came = mergecheck.choose(state, replace(seen, waiting=(A, B, C)), "g")
    assert (came.members, came.tried) == ((A, B, C), _all(A, B, C))
    pause = NOW + timedelta(seconds=mergecheck.PAUSE_SECONDS)
    later = mergecheck.choose(state, replace(seen, now=pause), "g")
    assert (later.members, later.passed) == ((A, B), ())


def _all(*members: Member) -> tuple[str, ...]:
    return tuple(each.head for each in members)


def test_what_a_build_leaves_behind() -> None:
    building = replace(RUNNING, phase=mergecheck.BUILDING, suspects=(A.head, B.head))
    failed = mergecheck.built(building, None, NOW)
    soon, rested = (_seen(now=NOW + timedelta(seconds=seconds), waiting=(A, B)) for seconds in (59, 60))
    assert mergecheck.choose(failed, soon, "g") == failed
    assert mergecheck.choose(failed, rested, "g").members == (A,)  # the search goes on
    state = building
    for count in range(1, mergecheck.REFUSED_MOST + 1):
        state = mergecheck.built(state, Built("c" * 40, (B,), refused=(A,)), NOW)
        assert state.refused == ((A.head, count),)
        assert (A.head in mergecheck.ended(state)) is (count == mergecheck.REFUSED_MOST)
    assert mergecheck.choose(replace(State(), refused=state.refused), rested, "g").members == (B,)
    assert mergecheck.built(state, Built("c" * 40, (A, B)), NOW).refused == ()


def test_a_fresh_group_waits_for_its_time_and_the_search_does_not() -> None:
    later = NOW + timedelta(hours=1)
    seen = _seen(waiting=(A, B, C))
    assert mergecheck.choose(State(hold=later), seen, "g") == State(hold=later)
    found = mergecheck.choose(State(hold=later, suspects=(A.head, B.head, C.head)), seen, "g")
    assert (found.members, found.hold) == ((A, B), later)
    fresh = mergecheck.choose(State(), seen, "g")
    assert (fresh.members, fresh.hold) == ((A, B, C), seen.now + timedelta(seconds=mergecheck.SPACING_SECONDS))
    assert mergecheck.choose(State(blamed=((A.head, 1),)), seen, "g").members == (B, C)
    assert mergecheck.choose(State(), replace(seen, tip=None), "g") == State()


def test_a_group_has_a_most_of_members() -> None:
    many = tuple(Member(UUID(int=number), number, f"{number:040x}") for number in range(1, 90))
    assert mergecheck.choose(State(), _seen(waiting=many), "g").members == many[: mergecheck.MOST]


def test_an_event_of_a_branch_wakes_the_check_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mirror announces the end of a run and a moved base (`told`); no interval is waited for (KONZEPT E-105)."""
    woken: list[str] = []
    monkeypatch.setattr(merging_signals, "wake", woken.append)
    monkeypatch.setattr(told, "wake", lambda _job: True)
    monkeypatch.setattr(told, "TOLD", told.Told())
    signals.configure(merging_signals.SUBSCRIBERS)
    try:
        told.announce([])
        assert woken == []
        told.announce([A.request])
        told.again()
    finally:
        signals.configure()
    assert woken == [mergecheck.CHECK_JOB] * 2


class NoDatabase:
    """A connection that answers no statement."""

    def execute(self, *_args: object) -> None:
        raise AssertionError("no statement is asked here")


def test_without_a_builder_or_a_light_workflow_the_rule_asks_nothing() -> None:
    nowhere: Any = NoDatabase()
    row: tuple[Any, ...] = (None, None, None, REPO, None, "develop")
    assert mergecheck.covers(nowhere, row) is None
    mergecheck.BUILDER[0] = lambda _order: Built(None, ())
    assert mergecheck.covers(nowhere, (None, None, None, "dfxswiss/api", None, "develop")) is None
    assert requests.CHECK_WAIT not in basetake.WAITS  # its waits are bounded by other times
