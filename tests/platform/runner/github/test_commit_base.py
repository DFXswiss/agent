"""U-RUN-github: the base a `github.commit` stands on (`commit.on_base`, `gittree.stands_on`) through the operation
pipeline against the GitHub double and the real guest file code.

- A branch another session pushed to after this session's checkout: refused `non_fast_forward` with and without
  `paths`, naming both commits and the next step, before anything is written; after a new checkout it commits.
- The normal flows go on: a session at the tip after its own push and its own commit not pushed yet, the first commit of
  a new branch (the checkout's commit), a session restored at the tip and a commit after a merge commit of
  `github.merge_base`. A new branch whose tip is newer than the checkout is refused like a moved branch.
- After `github.rebase` the commit is refused, with and without `paths`, until a checkout of the new head, which the
  rebase's result names (ADR-2032: an intended new refusal, the workspace lacks what the rebase brought).
- Without a recorded state of the directory the commit goes on as before, with the log line `commit_base_unknown`.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from agent_runner.contexts import gittree
from agent_runner.github import commit, gitobj, rebase

from .conftest import REPO
from .run10_kit import R10, refused, run10, world
from .test_commit import files_of, forgotten, logged, repo
from .test_merge_base import advance
from .test_merge_base import world as pull_world
from .test_rebase_pipeline import FORK, READER, reader_world
from .test_rebase_pipeline import advance as upstream

DIR = "repos/octo-org/hello"
README = "README.md"


def root_of(r: R10, sid: str) -> Path:
    return r.guest.work(sid) / DIR


async def on(r: R10, sid: str, ref: str) -> Path:
    """A checkout of `ref`: the directory."""
    op = await r.run(sid, "github.checkout", {"repo": REPO, "ref": ref})
    assert op.state == "succeeded", op.answer
    return root_of(r, sid)


async def made(r: R10, sid: str, branch: str, *, paths: Sequence[str] | None = None, **more: Any) -> dict[str, Any]:
    """A `github.commit` on `branch` that succeeds: its result."""
    params = {"repo": REPO, "branch": branch, "message": "M.", **more, **({} if paths is None else {"paths": paths})}
    op = await r.run(sid, "github.commit", params)
    assert op.state == "succeeded", op.answer
    assert op.result is not None
    result: dict[str, Any] = op.result
    return result


async def pushed(r: R10, sid: str, branch: str, sha: str) -> None:
    op = await r.run(sid, "github.push", {"repo": REPO, "branch": branch, "commit_sha": sha})
    assert op.state == "succeeded", op.answer


async def moved(r: R10, sid: str, branch: str, *, paths: Sequence[str] | None = None) -> str:
    """A `github.commit` on `branch` refused before anything is written: its message."""
    start = len(r.journal())
    params = {"repo": REPO, "branch": branch, "message": "M.", **({} if paths is None else {"paths": paths})}
    op = await r.run(sid, "github.commit", params)
    assert refused(op) == "non_fast_forward"
    assert not any(line.startswith("POST") for line in r.journal()[start:])
    assert op.answer is not None
    message: str = op.answer["error"]["message"]
    return message


def test_a_commit_on_a_branch_another_session_pushed_to_is_refused_until_it_checks_out_again(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Two sessions check out `feature`; the first pushes. The second's commit would undo that push (its workspace
    lacks the change), with or without `paths`: refused, the branch unchanged; after the step the refusal names - a
    checkout of the head by its SHA - it commits on top."""
    github = start_github(world=world())
    feature = repo(github).refs["refs/heads/feature"]

    async def body(r: R10) -> None:
        first, second = await r.session(1), await r.session(2)
        (await on(r, first, "feature") / README).write_text("from the first\n")
        (await on(r, second, "feature") / "notes.txt").write_text("from the second\n")
        head = (await made(r, first, "feature"))["commit_sha"]
        await pushed(r, first, "feature", head)
        said = await moved(r, second, "feature")
        assert await moved(r, second, "feature", paths=["notes.txt"]) == said
        assert said == commit.MOVED.format(branch="feature", head=head, directory=DIR, base=feature)
        assert f"github.checkout with ref {head}" in said
        assert repo(github).refs["refs/heads/feature"] == head
        (await on(r, second, head) / "notes.txt").write_text("from the second\n")
        result = await made(r, second, "feature")
        assert result["parent_sha"] == head
        after = files_of(github, result["commit_sha"])
        assert after[README] == (gitobj.FILE_MODE, b"from the first\n")
        assert after["notes.txt"] == (gitobj.FILE_MODE, b"from the second\n")

    run10(store_dsn, github, tmp_path, body)


def test_a_session_at_the_tip_commits_after_its_own_commit_and_its_own_push(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    feature = repo(github).refs["refs/heads/feature"]

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await on(r, sid, "feature")
        (root / README).write_text("one\n")
        assert (await made(r, sid, "feature"))["parent_sha"] == feature  # not pushed
        (root / README).write_text("two\n")
        second = await made(r, sid, "feature")
        assert second["parent_sha"] == feature  # the branch did not move: its head is still the checkout's
        await pushed(r, sid, "feature", second["commit_sha"])
        (root / README).write_text("three\n")
        assert (await made(r, sid, "feature"))["parent_sha"] == second["commit_sha"]

    run10(store_dsn, github, tmp_path, body)


def test_a_new_branch_stands_on_the_checkout_and_one_newer_than_it_is_refused(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    main = repo(github).refs["refs/heads/main"]

    async def body(r: R10) -> None:
        sid = await r.session()
        await on(r, sid, "main")
        assert (await made(r, sid, "work", allow_empty=True))["parent_sha"] == main  # no branch: the checkout's commit
        same = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "same", "from": "main"})
        assert same.state == "succeeded", same.answer
        assert (await made(r, sid, "same", allow_empty=True))["parent_sha"] == main
        newer = advance(github, "main", {"later.txt": "later\n"})
        late = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "late", "from": "main"})
        assert late.state == "succeeded", late.answer
        said = await moved(r, sid, "late")
        assert said == commit.MOVED.format(branch="late", head=newer, directory=DIR, base=main)

    run10(store_dsn, github, tmp_path, body)


def test_without_a_recorded_state_the_commit_goes_on_with_a_log_line(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    topic = repo(github).refs["refs/heads/topic"]

    async def body(r: R10) -> None:
        sid = await r.session()
        await on(r, sid, "main")
        await forgotten(r, sid)
        holds = logged(r, monkeypatch)
        (root_of(r, sid) / README).write_text("changed\n")
        assert (await made(r, sid, "topic"))["parent_sha"] == topic
        assert holds("runner.github commit_base_unknown operation_id=", f"head={topic}")

    run10(store_dsn, github, tmp_path, body)


def test_a_session_restored_at_the_tip_commits_and_one_restored_behind_it_is_refused(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """A continuation on another device: the workspace comes back with the references of the checkpoint
    (`gittree.adopt_references`), not with the rows of the earlier device."""
    github = start_github(world=world())
    feature = repo(github).refs["refs/heads/feature"]

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await on(r, sid, "feature")
        await forgotten(r, sid)
        async with r.ok.env.pool.connection() as conn:
            await gittree.adopt_references(conn, sid, [(DIR, REPO, "feature", feature, None)])
        (root / README).write_text("restored\n")
        head = (await made(r, sid, "feature"))["commit_sha"]
        await pushed(r, sid, "feature", head)
        other = advance(github, "feature", {"other.txt": "pushed elsewhere\n"})
        (root / README).write_text("restored again\n")
        said = await moved(r, sid, "feature")
        assert said == commit.MOVED.format(branch="feature", head=other, directory=DIR, base=head)

    run10(store_dsn, github, tmp_path, body)


def test_a_commit_after_a_merge_commit_of_merge_base_stands_on_it(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=pull_world())
    base = advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await on(r, sid, "feature")
        prepared = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert prepared.state == "succeeded", prepared.answer
        merge = await made(r, sid, "feature", merge=True)
        assert merge["merge_parent"] == base
        await pushed(r, sid, "feature", merge["commit_sha"])
        (root / README).write_text("after the merge\n")
        later = await made(r, sid, "feature")
        assert later["parent_sha"] == merge["commit_sha"]
        assert files_of(github, later["commit_sha"])["docs/new.md"] == (gitobj.FILE_MODE, b"new\n")

    run10(store_dsn, github, tmp_path, body)


def test_a_commit_after_a_rebase_is_refused_until_the_new_head_is_checked_out(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """`github.rebase` moves the fork branch without touching the workspace, and its result names the checkout of the
    new head as the next step. The workspace lacks what the rebase brought from the upstream, so the next commit would
    remove it: refused with and without `paths`, the branch unchanged. After the checkout of the new head by its SHA
    the commit passes on top of it, and the upstream's change stays in its tree."""
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await r.session()
        branched = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})
        assert branched.state == "succeeded", branched.answer
        root = await on(r, sid, "main")
        (root / README).write_text("changed in the fork\n")
        mine = (await made(r, sid, "work"))["commit_sha"]
        await pushed(r, sid, "work", mine)
        upstream(github, {"upstream.txt": "one\n"})
        rebased = await r.run(sid, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main"})
        assert rebased.state == "succeeded", rebased.answer
        assert rebased.result is not None
        head = rebased.result["new_sha"]
        assert rebased.result["note"] == rebase.CHECKOUT_NEXT.format(head=head)
        assert f"github.checkout with ref {head}" in rebased.result["note"]
        (root / "notes.txt").write_text("after the rebase\n")
        said = await moved(r, sid, "work")
        assert await moved(r, sid, "work", paths=["notes.txt"]) == said
        assert said == commit.MOVED.format(branch="work", head=head, directory=DIR, base=mine)
        fork = github.double.world.repo("octo-user", "hello-mine")
        assert fork is not None
        assert fork.refs["refs/heads/work"] == head
        (await on(r, sid, head) / "notes.txt").write_text("after the rebase\n")
        later = await made(r, sid, "work")
        assert later["parent_sha"] == head
        assert fork.objects.commit(later["commit_sha"]).parents == (head,)
        files = fork.objects.files(fork.objects.commit(later["commit_sha"]).tree)
        assert fork.objects.blob(files["upstream.txt"].sha) == b"one\n"
        assert fork.objects.blob(files[README].sha) == b"changed in the fork\n"
        assert fork.objects.blob(files["notes.txt"].sha) == b"after the rebase\n"

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK), token=READER)


def test_the_step_of_the_refusal_reaches_a_fork_branch_through_the_repository(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """On the fork route the branch is in the fork, which a checkout of the repository cannot name by the branch; the
    head the refusal names is a commit of the fork network, which the repository answers by its SHA (the double shares
    the fork's objects with it, as GitHub's network does). Checked out so, the next commit to the fork branch passes."""
    github = start_github(world=reader_world())
    main = repo(github).refs["refs/heads/main"]

    async def body(r: R10) -> None:
        first, second = await r.session(1), await r.session(2)
        branched = await r.run(first, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})
        assert branched.state == "succeeded", branched.answer
        (await on(r, first, "main") / README).write_text("from the first\n")
        (await on(r, second, "main") / "notes.txt").write_text("from the second\n")
        head = (await made(r, first, "work"))["commit_sha"]
        await pushed(r, first, "work", head)
        said = await moved(r, second, "work")
        assert said == commit.MOVED.format(branch="work", head=head, directory=DIR, base=main)
        (await on(r, second, head) / "notes.txt").write_text("from the second\n")
        result = await made(r, second, "work")
        assert result["parent_sha"] == head
        fork = github.double.world.repo("octo-user", "hello-mine")
        assert fork is not None
        files = fork.objects.files(fork.objects.commit(result["commit_sha"]).tree)
        assert fork.objects.blob(files[README].sha) == b"from the first\n"
        assert fork.objects.blob(files["notes.txt"].sha) == b"from the second\n"

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK), token=READER)
