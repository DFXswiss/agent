"""U-HUB-glance-check: the job `glance.stages` (`agent_hub.glance.check`) and its GitHub source
(`agent_hub.glance.github`) against PostgreSQL, a real git repository in place of GitHub's comparisons and a fake
GraphQL answer for the source's query."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.features import TASK_TODOS, Switches
from agent_hub.glance import check
from agent_hub.glance.github import AppSource, parse, query_of
from agent_hub.glance.stages import Compared
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError, GraphQLAnswer, GraphQLIssue
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub import installation
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.glance.core import SHA_C, SHA_D, Core, minutes
from tests.platform.hub.glance.gitrepo import GitRepo, GitSource
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import frames


class _Guard:
    """The guard's states, one per reading; the last one stays."""

    def __init__(self, states: tuple[str, ...]) -> None:
        self.states = list(states)
        self.read = 0

    def state(self, _now: float) -> str:
        self.read += 1
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


class _App:
    """In place of the GitHub App client: its rate guard only (the source is replaced)."""

    def __init__(self, *states: str) -> None:
        self.guard = _Guard(states or ("ok",))

    async def graphql(self, query: str, variables: Any = None) -> GraphQLAnswer:
        raise AssertionError("the tests replace the source; no query reaches the App")


@pytest.fixture(autouse=True)
def fresh_check_state() -> Iterator[None]:
    yield
    check.STATE.app, check.STATE.scope, check.STATE.made = None, None, False


def _context(ops: Ops, switches: Switches | None = None) -> Any:
    config = ops.hub.app.state.hub.config
    if switches is not None:
        config = SimpleNamespace(features=switches)
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: FIXED_NOW, config=config)


def _scene(ops: Ops) -> tuple[str, Core, str]:
    task, _session = ops.session()
    [(org,)] = ops.desk.rows("SELECT org_id FROM hub.task WHERE id = %s", task)
    core = Core(ops.desk, str(org))
    return task, core, core.repo()


def _stages(ops: Ops, repo_id: str, number: int) -> dict[str, tuple[Any, ...]]:
    found = ops.desk.rows(
        "SELECT branch, state, via, reason, release_number, carrier_sha FROM hub.core_pull_stage"
        " WHERE repo_id = %s AND number = %s",
        repo_id,
        number,
    )
    return {str(row[0]): tuple(row[1:]) for row in found}


def _use(monkeypatch: pytest.MonkeyPatch, source: Any) -> None:
    monkeypatch.setattr(check, "AppSource", lambda _app, _name: source)


def test_a_squash_release_reaches_staging_and_a_moved_main_is_checked_again(
    ops: Ops, published: MemoryPublisher, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, core, repo_id = _scene(ops)
    git = GitRepo(tmp_path / "repo")
    merge = git.merge("develop", git.feature("feature"))
    develop = git.head("develop")
    squashed = git.squash("staging", "develop")
    core.pull(repo_id, 10, state="merged", merged_at=minutes(20), closed_at=minutes(20))
    core.link(repo_id, 10, task)
    core.pull(
        repo_id,
        11,
        state="merged",
        release=True,
        base="staging",
        head="develop",
        head_sha=develop,
        merged_at=minutes(30),
        closed_at=minutes(30),
        **{"class": "release"},
    )
    source = GitSource(git, {10: merge, 11: squashed})
    _use(monkeypatch, source)
    assert check.run_pass(_context(ops), _App()) == framed(task)
    assert _stages(ops, repo_id, 10) == {
        "staging": ("reached", "release_pull", None, 11, squashed),
        "main": ("outstanding", None, None, None, None),
    }
    assert [frame["task_id"] for frame in frames(published, "task")] == [task]
    # not due again: checked now and no branch head moved
    asked = len(source.asked)
    assert check.run_pass(_context(ops), _App()) == []
    assert len(source.asked) == asked
    # main moves: its new head differs from the one the check saw
    git.merge("main", "staging")
    core.branch(repo_id, "main", git.head("main"))
    assert check.run_pass(_context(ops), _App()) == framed(task)
    assert _stages(ops, repo_id, 10)["main"] == ("reached", "ancestor", None, None, squashed)
    [(versions,)] = ops.desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull_stage'")
    assert versions == 1


def framed(task: str) -> list[UUID]:
    """The answer of a pass that sent the frame of `task` alone."""
    return [UUID(task)]


def test_the_merge_commit_is_asked_once_and_kept(ops: Ops, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task, core, repo_id = _scene(ops)
    git = GitRepo(tmp_path / "repo")
    merge = git.merge("develop", git.feature("feature"))
    core.pull(repo_id, 10, state="merged")
    core.link(repo_id, 10, task)
    source = GitSource(git, {10: merge})
    _use(monkeypatch, source)
    check.run_pass(_context(ops), _App())
    assert source.asked[0] == ((), (10,))
    ops.desk.execute("UPDATE hub.core_pull_stage SET checked_at = %s", minutes(-100000))
    source.asked.clear()
    check.run_pass(_context(ops), _App())
    assert all(pulls != (10,) for _, pulls in source.asked)
    [(kept,)] = ops.desk.rows("SELECT DISTINCT merge_sha FROM hub.core_pull_stage WHERE number = 10")
    assert kept == merge


class _Failing:
    def __init__(self, code: str) -> None:
        self.code = code

    async def ask(self, _compares: Any, _pulls: Any) -> Any:
        raise GitHubAppError(self.code)


@pytest.mark.parametrize(
    ("code", "reason"), [("not_found", "not_installed"), ("forbidden", "forbidden"), ("timeout", "compare_failed")]
)
def test_a_failure_of_github_without_rows_writes_its_reason(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, code: str, reason: str
) -> None:
    task, core, repo_id = _scene(ops)
    core.pull(repo_id, 10, state="merged")
    core.link(repo_id, 10, task)
    _use(monkeypatch, _Failing(code))
    check.run_pass(_context(ops), _App())
    assert _stages(ops, repo_id, 10) == {
        "staging": ("unknown", None, reason, None, None),
        "main": ("unknown", None, reason, None, None),
    }


@pytest.mark.parametrize("answered", [False, True], ids=["github-fails", "github-answers"])
@pytest.mark.parametrize("on", [False, True])
def test_the_check_passes_the_switch_task_todos_to_the_stage_writer(
    ops: Ops, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: bool, answered: bool
) -> None:
    """`_check` reads the switch `task_todos` of the job's features and hands it to `write`, on the branch of a
    failure of GitHub and on the branch of its answer (Review 2 of #2423): the new stage rows queue the count of the
    repository's release pull requests (`agent_hub.records.contained`) only while it is on."""
    task, core, repo_id = _scene(ops)
    core.pull(repo_id, 10, state="merged")
    core.link(repo_id, 10, task)
    if answered:
        git = GitRepo(tmp_path / "repo")
        _use(monkeypatch, GitSource(git, {10: git.merge("develop", git.feature("feature"))}))
    else:
        _use(monkeypatch, _Failing("timeout"))
    check.run_pass(_context(ops, Switches("local", frozenset({TASK_TODOS}) if on else frozenset())), _App())
    assert len(_stages(ops, repo_id, 10)) == 2
    queued = ops.desk.rows("SELECT counted_at FROM hub.release_todos_due WHERE repo_id = %s", repo_id)
    assert queued == ([(None,)] if on else [])


def test_a_failure_of_github_keeps_the_rows_and_moves_their_check_time(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, core, repo_id = _scene(ops)
    core.pull(repo_id, 10, state="merged")
    core.link(repo_id, 10, task)
    core.stage(repo_id, 10, "staging", "outstanding", checked_at=minutes(-100000))
    core.stage(repo_id, 10, "main", "outstanding", checked_at=minutes(-100000))
    _use(monkeypatch, _Failing("unavailable"))
    assert check.run_pass(_context(ops), _App()) == []
    rows = ops.desk.rows("SELECT state, checked_at FROM hub.core_pull_stage WHERE number = 10")
    assert {(state, at) for state, at in rows} == {("outstanding", FIXED_NOW)}


def test_a_rate_limit_ends_the_pass_and_writes_nothing(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    task, core, repo_id = _scene(ops)
    core.pull(repo_id, 10, state="merged")
    core.link(repo_id, 10, task)
    _use(monkeypatch, _Failing("throttled"))
    check.run_pass(_context(ops), _App())
    assert _stages(ops, repo_id, 10) == {}


def test_without_the_app_or_while_the_guard_holds_only_reverts_are_found(
    ops: Ops, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, core, repo_id = _scene(ops)
    core.pull(repo_id, 10, state="merged", title="Pull ten")
    core.link(repo_id, 10, task)
    core.pull(repo_id, 20, state="merged", title='Revert "Pull ten"')
    # merged before the pull request it names: no revert of it
    core.pull(repo_id, 5, state="merged", title='Revert "Pull ten"', merged_at=minutes(1), closed_at=minutes(1))
    # into another base: no revert of it
    core.pull(repo_id, 21, state="merged", title='Revert "Pull ten"', base="staging")
    _use(monkeypatch, _Failing("timeout"))
    assert check.run_pass(_context(ops), None) == framed(task)
    assert ops.desk.rows("SELECT number, by_number FROM hub.core_pull_revert") == [(10, 20)]
    assert check.run_pass(_context(ops), _App("throttled")) == []
    assert _stages(ops, repo_id, 10) == {}
    assert len(frames(published, "task")) == 1


def test_below_the_slow_mark_the_job_yields_the_budget_to_the_pull_reader(
    ops: Ops, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1137 section 3: below 1,000 remaining points the pull reader stretches its reconciliation; the stage job
    then sends no query at all, also when the guard drops below the mark during a pass."""
    task, core, repo_id = _scene(ops)
    git = GitRepo(tmp_path / "repo")
    merge = git.merge("develop", git.feature("feature"))
    later = git.merge("develop", git.feature("other"))
    core.pull(repo_id, 10, state="merged", merged_at=minutes(20), closed_at=minutes(20))
    core.link(repo_id, 10, task)
    core.pull(repo_id, 12, state="merged", merged_at=minutes(10), closed_at=minutes(10))
    core.link(repo_id, 12, task)
    source = GitSource(git, {10: merge, 12: later})
    _use(monkeypatch, source)
    assert check.run_pass(_context(ops), _App("slow")) == []
    assert source.asked == []
    assert _stages(ops, repo_id, 10) == {}
    # ok when the pass starts and for the newest pull request, slow before the next one: the pass ends there
    assert check.run_pass(_context(ops), _App("ok", "ok", "slow")) == framed(task)
    assert _stages(ops, repo_id, 10) != {}
    assert _stages(ops, repo_id, 12) == {}


def test_a_pull_request_not_due_is_left_alone(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    task, core, repo_id = _scene(ops)
    other = core.repo("dfxswiss/docs", read_error="not_installed")
    core.pull(repo_id, 1, state="merged", base="main")  # main is the last branch: no later stage
    core.link(repo_id, 1, task)
    core.pull(repo_id, 2, state="open")
    core.link(repo_id, 2, task)
    core.pull(repo_id, 3, state="merged")  # linked to no task, no task prefix in its title
    core.pull(repo_id, 4, state="merged", merged_at=minutes(-200 * 24 * 60), closed_at=minutes(-200 * 24 * 60))
    core.link(repo_id, 4, task)
    core.pull(other, 5, state="merged")
    core.link(other, 5, task)
    core.pull(repo_id, 6, state="merged")
    core.link(repo_id, 6, task)
    core.stage(repo_id, 6, "staging", "reached")
    core.stage(repo_id, 6, "main", "reached")
    _use(monkeypatch, _Failing("timeout"))
    with ops.hub.pool.connection() as connection:
        assert check.due(connection, FIXED_NOW, check.flows()) == []
    core.pull(repo_id, 7, state="merged", title=f"{task[:8]} - By its title")
    with ops.hub.pool.connection() as connection:
        assert [d.number for d in check.due(connection, FIXED_NOW, check.flows())] == [7]


def _checked(source: GitSource, since: int) -> list[int]:
    """The pull requests whose merge commit the source was asked for after its first `since` questions."""
    return [number for _, pulls in source.asked[since:] for number in pulls]


def test_more_due_pull_requests_than_a_pass_takes_are_checked_by_need_and_none_starves(
    ops: Ops, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1175: the due list is ordered by need, not by the merge time alone, so an older pull request is
    never starved by newer ones, and an outstanding stage is checked again only when its branch head moved."""
    task, core, repo_id = _scene(ops)
    git = GitRepo(tmp_path / "repo")
    merge = git.merge("develop", git.feature("feature"))
    core.branch(repo_id, "staging", git.head("staging"))
    core.branch(repo_id, "main", git.head("main"))
    numbers = list(range(1, check.TAKE + 4))
    for number in numbers:
        core.pull(repo_id, number, state="merged")
        core.link(repo_id, number, task)
    source = GitSource(git, dict.fromkeys(numbers, merge))
    _use(monkeypatch, source)
    clock = [FIXED_NOW]
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: clock[0], config=ops.hub.app.state.hub.config)
    newest = sorted(numbers, reverse=True)

    def run(seconds: float) -> set[int]:
        """One pass `seconds` after the last one; the pull requests it checked."""
        clock[0] += timedelta(seconds=seconds)
        check.run_pass(context, _App())
        found = ops.desk.rows("SELECT DISTINCT number FROM hub.core_pull_stage WHERE checked_at = %s", clock[0])
        return {int(number) for (number,) in found}

    # never checked first, the newest merge first, over two passes
    assert run(0) == set(newest[: check.TAKE])
    assert run(check.PASS_SECONDS) == set(newest[check.TAKE :])
    assert sorted(_checked(source, 0)) == numbers
    assert {_stages(ops, repo_id, n)["main"][0] for n in numbers} == {"outstanding"}
    # an outstanding stage whose branch head did not move is not checked again, however long ago its check was
    assert run(3 * check.RECHECK.total_seconds()) == set()
    # main moves: every pull request is due, the oldest check first, and each one is checked within two passes
    git.commit("main", "hotfix.txt")
    ops.desk.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'main'", git.head("main"))
    assert run(check.PASS_SECONDS) == set(newest[: check.TAKE])
    assert run(check.PASS_SECONDS) == set(newest[check.TAKE :])
    assert run(check.PASS_SECONDS) == set()


def test_pull_requests_outside_the_scope_never_take_the_places_of_a_pass(
    ops: Ops, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1778: the scope applies before the statement's limit. A listed repository the installation does not reach
    keeps `read_error` empty (the reader no longer reads it), so its merged pull requests stay due and, never checked,
    would hold the top of the order forever; with `TAKE` newer ones there, the one in-scope pull request is still
    checked in the first pass, and nothing of the other repository is asked or written."""
    task, core, repo_id = _scene(ops)
    [(org,)] = ops.desk.rows("SELECT org_id FROM hub.task WHERE id = %s", task)
    outside = core.repo("synthetic-org/outside")
    flow = ("develop", "staging", "main")
    monkeypatch.setattr(check, "flows", lambda: {"dfxswiss/agent": flow, "synthetic-org/outside": flow})
    git = GitRepo(tmp_path / "repo")
    merge = git.merge("develop", git.feature("feature"))
    core.branch(repo_id, "staging", git.head("staging"))
    core.branch(repo_id, "main", git.head("main"))
    core.pull(repo_id, 1, state="merged")
    core.link(repo_id, 1, task)
    newer = list(range(2, check.TAKE + 2))
    for number in newer:  # newer merges, never checked: without the scope first in the order
        core.pull(outside, number, state="merged")
        core.link(outside, number, task)
    with ops.hub.pool.connection() as connection:
        unscoped = [d.number for d in check.due(connection, FIXED_NOW, check.flows())]
    assert sorted(unscoped) == newer  # the statement alone would take only the outside ones
    scope = github_access.Scope(str(org))
    scope.set_installed(frozenset({"dfxswiss/agent"}))  # the installation does not reach `synthetic-org/outside`
    with ops.hub.pool.connection() as connection:
        scope.refresh(connection)
        assert [d.number for d in check.due(connection, FIXED_NOW, check.flows(), permits=scope.permits)] == [1]
    source = GitSource(git, {1: merge})
    _use(monkeypatch, source)
    check.STATE.scope = scope
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: FIXED_NOW, config=ops.hub.app.state.hub.config)
    check.run_pass(context, _App())
    assert _checked(source, 0) == [1]
    assert _stages(ops, repo_id, 1)["main"][0] == "outstanding"
    assert ops.desk.rows("SELECT count(*) FROM hub.core_pull_stage WHERE repo_id = %s", outside) == [(0,)]


def test_an_unknown_stage_is_checked_again_after_recheck_and_an_outstanding_one_only_when_its_head_moved(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, core, repo_id = _scene(ops)
    core.branch(repo_id, "staging", SHA_C)
    core.branch(repo_id, "main", SHA_C)
    old = FIXED_NOW - check.RECHECK - timedelta(minutes=1)
    fresh = FIXED_NOW - check.RECHECK + timedelta(minutes=1)
    for number, state, at in ((1, "outstanding", old), (2, "unknown", old), (3, "unknown", fresh)):
        core.pull(repo_id, number, state="merged")
        core.link(repo_id, number, task)
        reason = "compare_failed" if state == "unknown" else None
        core.stage(repo_id, number, "staging", "reached")
        core.stage(repo_id, number, "main", state, reason=reason, checked_at=at)
    # 4: main's head moved since its check (the newest check of all, still first after the never-checked ones)
    core.pull(repo_id, 4, state="merged")
    core.link(repo_id, 4, task)
    core.stage(repo_id, 4, "staging", "reached")
    core.stage(repo_id, 4, "main", "outstanding", branch_sha=SHA_D, checked_at=FIXED_NOW)
    # 5: never checked
    core.pull(repo_id, 5, state="merged")
    core.link(repo_id, 5, task)
    _use(monkeypatch, _Failing("timeout"))
    with ops.hub.pool.connection() as connection:
        assert [d.number for d in check.due(connection, FIXED_NOW, check.flows())] == [5, 4, 2]


def _due_numbers(ops: Ops, at: Any) -> list[int]:
    with ops.hub.pool.connection() as connection:
        return [d.number for d in check.due(connection, at, check.flows())]


def test_an_unknown_stage_without_a_seen_head_waits_for_recheck(ops: Ops) -> None:
    """Review 1 of #1175: a row whose check saw no head (`branch_sha` NULL) never counts as a moved branch."""
    task, core, repo_id = _scene(ops)
    core.branch(repo_id, "staging", SHA_C)
    core.branch(repo_id, "main", SHA_C)
    core.pull(repo_id, 1, state="merged")
    core.link(repo_id, 1, task)
    for branch in ("staging", "main"):
        core.stage(repo_id, 1, branch, "unknown", reason="compare_failed", branch_sha=None, checked_at=FIXED_NOW)
    assert _due_numbers(ops, FIXED_NOW + timedelta(seconds=check.PASS_SECONDS)) == []
    assert _due_numbers(ops, FIXED_NOW + check.RECHECK - timedelta(seconds=1)) == []
    assert _due_numbers(ops, FIXED_NOW + check.RECHECK) == [1]


def test_a_release_the_hub_stores_as_merged_after_the_check_makes_the_outstanding_stage_due(
    ops: Ops, published: MemoryPublisher, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1175, defect 1: the check ran after GitHub squash-merged the release pull request and moved
    `staging`, but before the hub stored the release as merged; the branch does not move again, yet the stored merge
    makes the stage due, and the next pass finds it reached by that release."""
    task, core, repo_id = _scene(ops)
    git = GitRepo(tmp_path / "repo")
    merge = git.merge("develop", git.feature("feature"))
    develop = git.head("develop")
    squashed = git.squash("staging", "develop")
    # the hub already knows staging's new head, but still holds the release pull request as open
    core.branch(repo_id, "staging", squashed)
    core.branch(repo_id, "main", git.head("main"))
    core.pull(repo_id, 10, state="merged", merged_at=minutes(20), closed_at=minutes(20))
    core.link(repo_id, 10, task)
    release = {"release": True, "base": "staging", "head": "develop", "head_sha": develop, "class": "release"}
    core.pull(repo_id, 11, state="open", **release)
    source = GitSource(git, {10: merge, 11: squashed})
    _use(monkeypatch, source)
    clock = [FIXED_NOW]
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: clock[0], config=ops.hub.app.state.hub.config)
    assert check.run_pass(context, _App()) == framed(task)
    rows = ops.desk.rows("SELECT branch, state, branch_sha FROM hub.core_pull_stage WHERE number = 10")
    assert {tuple(row) for row in rows} == {
        ("staging", "outstanding", squashed),
        ("main", "outstanding", git.head("main")),
    }
    # no branch moved: not due again, however long ago the check was
    clock[0] += 3 * check.RECHECK
    asked = len(source.asked)
    assert check.run_pass(context, _App()) == []
    assert len(source.asked) == asked
    # the hub stores the release as merged (merged on GitHub before the check), and nothing moves
    ops.desk.execute(
        "UPDATE hub.core_pull SET state = 'merged', merged_at = %s, closed_at = %s WHERE number = 11",
        minutes(30),
        minutes(30),
    )
    clock[0] += timedelta(seconds=check.PASS_SECONDS)
    core.change(repo_id, 11, "merged", clock[0])
    assert _due_numbers(ops, clock[0]) == [10]
    assert check.run_pass(context, _App()) == framed(task)
    assert _stages(ops, repo_id, 10)["staging"] == ("reached", "release_pull", None, 11, squashed)
    assert _stages(ops, repo_id, 10)["main"] == ("outstanding", None, None, None, None)
    # staging is reached and the release went into staging, not main: not due again
    clock[0] += timedelta(seconds=check.PASS_SECONDS)
    assert _due_numbers(ops, clock[0]) == []


def test_only_a_newer_stored_merge_of_a_release_into_the_stage_s_branch_makes_it_due(ops: Ops) -> None:
    """Defect 1 of Review 2 of #1175: what of the change feed makes an outstanding stage due again."""
    task, core, repo_id = _scene(ops)
    core.branch(repo_id, "staging", SHA_C)
    core.branch(repo_id, "main", SHA_C)
    core.pull(repo_id, 10, state="merged", merged_at=minutes(20), closed_at=minutes(20))
    core.link(repo_id, 10, task)
    core.stage(repo_id, 10, "staging", "outstanding", checked_at=FIXED_NOW)
    core.stage(repo_id, 10, "main", "reached")
    release = {"state": "merged", "release": True, "head": "develop", "class": "release"}
    after = FIXED_NOW + timedelta(seconds=1)
    before = FIXED_NOW - check.STORE_SLACK - timedelta(seconds=1)
    # a merged pull request that is no release, stored after the check
    core.pull(repo_id, 11, state="merged", base="staging", merged_at=minutes(30), closed_at=minutes(30))
    core.change(repo_id, 11, "merged", after)
    # a release into another branch, stored after the check
    core.pull(repo_id, 12, base="main", merged_at=minutes(30), closed_at=minutes(30), **release)
    core.change(repo_id, 12, "merged", after)
    # a release into staging merged before the pull request (it cannot carry it), stored after the check
    core.pull(repo_id, 13, base="staging", merged_at=minutes(10), closed_at=minutes(10), **release)
    core.change(repo_id, 13, "merged", after)
    # a release into staging merged after the pull request, stored longer than STORE_SLACK before the check, and
    # another change of it after
    core.pull(repo_id, 14, base="staging", merged_at=minutes(30), closed_at=minutes(30), **release)
    core.change(repo_id, 14, "merged", before)
    core.change(repo_id, 14, "class", after)
    assert _due_numbers(ops, FIXED_NOW + timedelta(minutes=1)) == []
    # the same release with a store time within STORE_SLACK before the check: its hand-off may have committed after the
    # check read the releases
    core.change(repo_id, 14, "merged", FIXED_NOW - check.STORE_SLACK)
    assert _due_numbers(ops, FIXED_NOW + timedelta(minutes=1)) == [10]
    # a stage that is reached is never due for it
    reached = "state = 'reached', via = 'ancestor', reached_at = %s, carrier_sha = %s"
    ops.desk.execute(f"UPDATE hub.core_pull_stage SET {reached} WHERE number = 10", FIXED_NOW, SHA_C)
    assert _due_numbers(ops, FIXED_NOW + timedelta(minutes=1)) == []


def test_a_failed_check_after_a_branch_move_is_not_due_again_before_recheck(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, core, repo_id = _scene(ops)
    core.branch(repo_id, "staging", SHA_C)
    core.branch(repo_id, "main", SHA_D)  # main moved since the check saw SHA_C
    core.pull(repo_id, 1, state="merged")
    core.link(repo_id, 1, task)
    core.stage(repo_id, 1, "staging", "outstanding", checked_at=FIXED_NOW - timedelta(minutes=1))
    core.stage(repo_id, 1, "main", "outstanding", checked_at=FIXED_NOW - timedelta(minutes=1))
    assert _due_numbers(ops, FIXED_NOW) == [1]
    _use(monkeypatch, _Failing("unavailable"))
    check.run_pass(_context(ops), _App())
    rows = ops.desk.rows("SELECT state, branch_sha, checked_at FROM hub.core_pull_stage WHERE number = 1")
    assert {tuple(row) for row in rows} == {("outstanding", None, FIXED_NOW)}
    # not due as moved in the next pass, only after RECHECK
    assert _due_numbers(ops, FIXED_NOW + timedelta(seconds=check.PASS_SECONDS)) == []
    assert _due_numbers(ops, FIXED_NOW + check.RECHECK) == [1]


def test_the_job_runs_only_while_the_feature_is_on_and_in_one_process(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, core, repo_id = _scene(ops)
    core.pull(repo_id, 10, state="merged", title="Pull ten")
    core.link(repo_id, 10, task)
    core.pull(repo_id, 20, state="merged", title='Revert "Pull ten"')
    assert check.check_stages(_context(ops, Switches("stg"))) == []
    assert ops.desk.rows("SELECT count(*) FROM hub.core_pull_revert") == [(0,)]
    with ops.hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (check.LOCK_KEY,))
        assert check.check_stages(_context(ops)) == []
        holder.execute("SELECT pg_advisory_unlock(%s)", (check.LOCK_KEY,))
    assert check.check_stages(_context(ops)) == framed(task)


def test_the_app_is_made_once_from_the_configuration() -> None:
    assert check.app_of(SimpleNamespace(config=SimpleNamespace())) is None
    check.STATE.made = False
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    # ADR-1778: credentials without the organization they were provisioned for are no installation
    assert check.app_of(SimpleNamespace(config=SimpleNamespace(github_app=AppCredentials(1, 2, key)))) is None
    check.STATE.made = False
    made = check.app_of(SimpleNamespace(config=installation.config()))
    assert isinstance(made, GitHubApp)
    assert check.STATE.scope is not None
    assert check.STATE.scope.org_id == installation.ORG_A
    assert check.app_of(SimpleNamespace(config=SimpleNamespace())) is made


# --- the GitHub source ---


def test_the_query_asks_each_branch_once_with_its_comparisons_and_the_merge_commits() -> None:
    text, aliases = query_of([("staging", SHA_C), ("develop", SHA_C), ("staging", "e" * 40)], [11, 12])
    assert text.count('ref(qualifiedName: "refs/heads/staging")') == 1
    assert 'compare(headRef: "' + SHA_C + '")' in text
    assert "p11: pullRequest(number: 11) { mergeCommit { oid } }" in text
    assert "rateLimit { remaining resetAt }" in text
    assert aliases[("staging", SHA_C)][0] == aliases["staging"]


@pytest.mark.parametrize(
    ("compares", "pulls"),
    [([("staging; x", SHA_C)], []), ([("staging", "not-a-sha")], []), ([], [0]), ([], ["1"])],
)
def test_the_query_takes_only_names_and_commits_of_their_form(compares: Any, pulls: Any) -> None:
    with pytest.raises(ValueError, match="out of form"):
        query_of(compares, pulls)


def test_the_answer_is_parsed_part_by_part() -> None:
    compares, pulls = [("staging", SHA_C), ("main", SHA_C), ("develop", SHA_C)], [11, 12]
    _text, aliases = query_of(compares, pulls)
    data = {
        "repository": {
            aliases["staging"]: {
                "target": {"oid": "1" * 40},
                aliases[("staging", SHA_C)][1]: {"status": "BEHIND", "behindBy": 3},
            },
            aliases["main"]: {
                "target": {"oid": "2" * 40},
                aliases[("main", SHA_C)][1]: {"status": "ODD", "behindBy": 1},
            },
            aliases["develop"]: None,
            "p11": {"mergeCommit": {"oid": "3" * 40}},
            "p12": {"mergeCommit": None},
        }
    }
    answer = parse(data, aliases, compares, pulls)
    assert answer.compares == {
        ("staging", SHA_C): Compared("BEHIND", 3),
        ("main", SHA_C): None,
        ("develop", SHA_C): None,
    }
    assert answer.heads == {"staging": "1" * 40, "main": "2" * 40, "develop": None}
    assert answer.merges == {11: "3" * 40, 12: None}


class _Graph:
    def __init__(self, answer: GraphQLAnswer) -> None:
        self.answer = answer
        self.sent: list[tuple[str, Any]] = []

    async def graphql(self, query: str, variables: Any = None) -> GraphQLAnswer:
        self.sent.append((query, variables))
        return self.answer


def test_the_source_asks_its_repository_and_names_a_repository_github_does_not_show() -> None:
    graph = _Graph(GraphQLAnswer({"repository": {"p7": {"mergeCommit": {"oid": "4" * 40}}}}))
    source = AppSource(graph, "dfxswiss/agent")
    assert asyncio.run(source.ask([], [7])).merges == {7: "4" * 40}
    assert graph.sent[0][1] == {"owner": "dfxswiss", "name": "agent"}
    missing = (GraphQLIssue("NOT_FOUND", ("repository",)),)
    hidden = AppSource(_Graph(GraphQLAnswer({"repository": None}, missing)), "a/b")
    with pytest.raises(GitHubAppError) as found:
        asyncio.run(hidden.ask([], [7]))
    assert found.value.code == "not_found"
    refused = AppSource(_Graph(GraphQLAnswer({}, (GraphQLIssue("FORBIDDEN", ("repository",)),))), "a/b")
    with pytest.raises(GitHubAppError) as denied:
        asyncio.run(refused.ask([], [7]))
    assert denied.value.code == "forbidden"
