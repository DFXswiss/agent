"""U-RUN-github (HOT-33 addendum of 2026-12-31): a task's branch lies in the repository itself whenever an account of
the task may write it (`agent_runner.github.branch_home`), through the operation pipeline against the GitHub double.

The world: the task owner's own account signs but may only read the repository; the organization's GitHub App, enabled
for the workgroup, may write it. Nobody names an identity. Branch, commit, push and pull request go to the repository
with the App, whether or not the own account has a fork or could make one. Without the App the way through the fork is
as before and says what will not run (`fork.notice`). A branch the task already has in its fork stays there."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import fork, identity
from agent_runner.subagents import guest_features

from ..credentials.identity_kit import choose, identity_body
from ..credentials.kit import ALICE
from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, refused, run10, user_signing_key
from .test_app_pipeline import BOT
from .test_fork import FORK, README, SUMMARY, advance, checked_out, ok, reader_world, refs, writes
from .test_fork import READER as TOKEN
from .test_merge_identity import acted, forked_world, message, started

WORK = "refs/heads/work"
CREATE = {"repo": REPO, "branch": "work", "from": "main"}
PULL = {"repo": REPO, "head": "work", "base": "main", "title": "Change", "body": SUMMARY}


async def committed(r: R10, sid: str, text: str) -> Any:
    root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
    if not root.exists():
        await checked_out(r, sid)
    (root / README).write_text(text)
    return await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."})


async def pushed(r: R10, sid: str, sha: str) -> Any:
    return await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": sha})


@pytest.mark.parametrize("case", ["a fork exists", "a fork could be made", "no fork possible"])
def test_every_step_goes_to_the_repository_with_the_app(
    store_dsn: str, start_github: Any, tmp_path: Path, case: str
) -> None:
    world = forked_world(fork_exists=case == "a fork exists", allow=case != "no fork possible")
    github = start_github(world=world)
    forks = refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid = await started(r)
        made = await r.run(sid, "github.create_branch", CREATE)
        assert ok(made, "github.create_branch") == {"branch": "work", "sha": refs(github, REPO)["refs/heads/main"]}
        commit = await committed(r, sid, "changed\n")
        sha = ok(commit, "github.commit")["commit_sha"]
        push = await pushed(r, sid, sha)
        assert refs(github, REPO)[WORK] == sha
        pull = await r.run(sid, "github.create_pull_request", PULL)
        for op, op_type in ((commit, "github.commit"), (push, "github.push"), (pull, "github.create_pull_request")):
            assert not {"fork", "fork_notice"} & ok(op, op_type).keys()
        assert {acted(op) for op in (made, commit, push, pull)} == {company}
        assert refs(github, FORK) == forks
        assert not [path for path in writes(github) if FORK in path or "forks" in path]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_without_an_account_that_may_write_the_fork_is_used_and_says_what_will_not_run(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, _company, sid = await started(r)
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        made = ok(await r.run(sid, "github.create_branch", CREATE), "github.create_branch")
        assert {name: made[name] for name in ("fork", "fork_notice")} == fork.notice(REPO, FORK)
        assert "starts no light checks" in made["fork_notice"]
        assert "What helps:" in made["fork_notice"]
        sha = ok(await committed(r, sid, "changed\n"), "github.commit")["commit_sha"]
        assert ok(await pushed(r, sid, sha), "github.push")["fork"] == FORK
        assert WORK not in refs(github, REPO)
        pull = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        assert pull["fork_notice"] == made["fork_notice"]

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_an_account_chosen_for_the_task_is_not_replaced_and_the_refusal_names_the_writer(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        reader = kit.hub.add(identity_body(token=TOKEN, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.create_branch", CREATE)
        assert refused(op) == "repo_read_only"
        assert "the platform starts no light checks for a pull request from a fork" in message(op)
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))
        assert writes(github) == []
        named = await r.run(sid, "github.create_branch", {**CREATE, "github_identity": company})
        assert "fork" not in ok(named, "github.create_branch")
        assert WORK in refs(github, REPO)

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


@pytest.mark.parametrize("both", [False, True], ids=["only in the fork", "in both, the fork's tip is the task's"])
def test_a_branch_the_task_has_in_its_fork_stays_there(
    store_dsn: str, start_github: Any, tmp_path: Path, both: bool
) -> None:
    """The App is enabled only after the task made its branch in the fork: its commits and its pull request go on
    there, so nothing of the task is split over two branches. A new branch goes to the repository."""
    github = start_github(world=forked_world())

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        ok(await r.run(sid, "github.create_branch", CREATE), "github.create_branch")
        first = ok(await committed(r, sid, "first\n"), "github.commit")["commit_sha"]
        await choose(kit.env.pool, enabled=[(company, WG)], session_id=sid, task_id=TASK)
        # the commit of the fork is pushed there, whatever the repository holds
        assert ok(await pushed(r, sid, first), "github.push")["fork"] == FORK
        if both:
            there = github.double.world.repo("octo-org", "hello")
            assert there is not None
            there.refs[WORK] = there.refs["refs/heads/main"]
        second = ok(await committed(r, sid, "second\n"), "github.commit")
        assert (second["parent_sha"], second["fork"]) == (first, FORK)
        assert ok(await pushed(r, sid, second["commit_sha"]), "github.push")["fork"] == FORK
        pull = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        assert pull["fork"] == FORK
        other = await r.run(sid, "github.create_branch", {**CREATE, "branch": "other"})
        assert "fork" not in ok(other, "github.create_branch")
        assert acted(other) == company

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_branch_the_fork_only_copied_is_the_repositorys(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """A fork holds copies of the repository's branches: a tip the task did not make there decides nothing."""
    github = start_github(world=forked_world())
    advance(github, REPO, "topic", {"later.txt": "later\n"})
    assert "refs/heads/topic" in refs(github, FORK)

    async def body(r: R10) -> None:
        _kit, company, sid = await started(r)
        op = await r.run(sid, "github.create_pull_request", {**PULL, "head": "topic"})
        assert "fork" not in ok(op, "github.create_pull_request")
        assert acted(op) == company

    run10(store_dsn, github, tmp_path, body, token=TOKEN)


def test_a_guest_before_the_change_gets_the_results_without_the_notice() -> None:
    result = {"branch": "work", "sha": "a" * 40, **fork.notice(REPO, FORK)}
    answer = {"operation_id": "x", "status": "succeeded", "result": result}
    older = guest_features.without_fork_notice(answer)
    assert older == {**answer, "result": {"branch": "work", "sha": "a" * 40, "fork": FORK}}
    assert guest_features.without_fork_notice({"status": "pending"}) == {"status": "pending"}


def test_the_notice_fits_its_bound_for_the_longest_names() -> None:
    longest = "o" * 39 + "/" + "r" * 100
    text = fork.notice(longest, longest)["fork_notice"]
    assert text.isascii()
    assert len(text) <= 1024
    assert text.endswith("do not wait for the checks.")


def test_the_worlds_differ_only_by_the_app() -> None:
    """`forked_world` is the world of `test_fork.py` with the App: what differs in the answers follows from it alone."""
    plain, with_app = reader_world(), forked_world()
    assert plain["repositories"] == with_app["repositories"]
    assert plain["users"] == with_app["users"]
