"""U-RUN-github (#2596): `github.merge_base`, the merge commit of `github.commit` with `merge: true` and its
`github.push` act with one identity that writes the branch of the pull request, through the operation pipeline against
the GitHub double.

The world of the defect: the head of pull request #1 is the branch `feature` of the repository itself; the task owner's
own account signs but may only read the repository, so its writes go to its fork (HOT-33), which holds an older branch
`feature` as well; the organization's GitHub App may write the repository. Before the repair the preparation read the
head in the repository, the commit read the stale branch of the fork, and every commit was `merge_outdated`."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import commit, identity, merge_base, merge_prep
from agent_runner.operations import records, results
from agent_runner.orgs.db import session as store_session
from agent_runner.queries import device_api

from ..credentials.identity_kit import choose, deliver, identity_body
from ..credentials.kit import ALICE
from ..operations.kit import TASK, WG
from .conftest import REPO, GitHub
from .run10_kit import R10, refused, run10, user_signing_key
from .test_app_pipeline import BOT, Kit, app_world
from .test_fork import FORK, READER, advance, ok, reader_world, refs, writes

APP_FILE = "src/app.py"
BRANCH = "refs/heads/feature"
PREPARE = {"repo": REPO, "number": 1}
MERGE = {"repo": REPO, "branch": "feature", "message": "Merge main into feature.", "merge": True}


def forked_world(**forks: bool) -> dict[str, Any]:
    """`reader_world` with the organization's GitHub App, which may write the repository."""
    data, found = reader_world(**forks), app_world()
    data["apps"] = found["apps"]
    data["installations"].append(found["installations"][-1])
    return data


def moved_on(github: GitHub) -> tuple[str, str]:
    """`feature` of the repository moves past the fork's, and `main` conflicts with it; the head and the base tip."""
    head = advance(github, REPO, "feature", {"later.txt": "later\n"})
    tip = advance(github, REPO, "main", {APP_FILE: "x = 3\n"})
    assert refs(github, FORK).get(BRANCH) != head
    return head, tip


def root_of(r: R10, sid: str) -> Path:
    return r.guest.work(sid) / "repos" / "octo-org" / "hello"


def message(op: Any) -> str:
    assert op.answer is not None
    text: str = op.answer["error"]["message"]
    return text


def acted(op: Any) -> str:
    assert op.checked is not None
    found: str = op.checked["data"]["github_identity"]
    return found


async def started(r: R10) -> tuple[Kit, str, str]:
    """A main session whose workgroup may use the App: the kit, the App's record and the session."""
    kit = Kit(r)
    company = await kit.company()
    sid = await kit.started()
    await choose(kit.env.pool, enabled=[(company, WG)], session_id=sid, task_id=TASK)
    return kit, company, sid


async def merged(r: R10, github: GitHub, sid: str, head: str, tip: str) -> str:
    """The pair and the push of `sid`, none of them naming an identity: the merge commit on the pull request's
    branch."""
    prepared = await r.run(sid, "github.merge_base", PREPARE)
    result = ok(prepared, "github.merge_base")
    assert (result["head_sha"], result["base_sha"]) == (head, tip)
    assert result["conflicts"] == [{"path": APP_FILE, "kind": "content"}]
    (root_of(r, sid) / APP_FILE).write_text("x = 4\n")
    made = await r.run(sid, "github.commit", MERGE)
    result = ok(made, "github.commit")
    assert (result["parent_sha"], result["merge_parent"], "fork" in result) == (head, tip, False)
    sha: str = result["commit_sha"]
    pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": sha})
    result = ok(pushed, "github.push")
    assert "fork" not in result
    assert result["commits"][0] == {"sha": sha, "verification": {"verified": True, "reason": "valid"}}
    assert refs(github, REPO)[BRANCH] == sha
    assert acted(prepared) == acted(made) == acted(pushed)
    return sha


@pytest.mark.parametrize("case", ["same session", "moved to another device", "subagent"])
def test_the_pair_works_for_a_branch_of_the_repository_the_own_account_may_only_read(
    store_dsn: str, start_github: Any, tmp_path: Path, case: str
) -> None:
    """Right after a successful `github.merge_base` the merge commit and its push succeed: in the same session; in the
    session after it moved to another device, where neither the workspace nor the preparation of the old one is; and in
    a subagent, whose preparation is its own and no other session's."""
    github = start_github(world=forked_world())
    head, tip = moved_on(github)
    stale = refs(github, FORK)[BRANCH]

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        missing: list[Any] = []  # the merge commits asked for where nothing is prepared
        if case == "moved to another device":
            ok(await r.run(sid, "github.merge_base", PREPARE), "github.merge_base")
            async with kit.env.pool.connection() as conn:
                for table in ("merge_prep", "workspace_state", "git_tree"):
                    await conn.execute(f"DELETE FROM runner.{table} WHERE session_id = %s", (sid,))
            shutil.rmtree(root_of(r, sid))
            missing.append(await r.run(sid, "github.commit", MERGE))
        if case == "subagent":
            ok(await r.run(sid, "github.merge_base", PREPARE), "github.merge_base")
            main, sid = sid, await r.ok.session(2, depth=1)
            await deliver(kit.env.pool, ALICE, 2, task_id=TASK, session_id=sid)
            await choose(kit.env.pool, enabled=[(company, WG)], session_id=sid, task_id=TASK)
            missing.append(await r.run(sid, "github.commit", MERGE))
        await merged(r, github, sid, head, tip)
        for op in missing:
            assert refused(op) == "merge_outdated"
            assert "nothing is prepared here" in message(op)
        assert acted(await r.run(sid, "github.merge_base", PREPARE)) == company
        assert refs(github, FORK)[BRANCH] == stale
        assert not [path for path in writes(github) if FORK in path]
        if case == "subagent":  # the main session's own preparation is outdated now: the branch really moved
            (root_of(r, main) / APP_FILE).write_text("x = 5\n")
            op = await r.run(main, "github.commit", MERGE)
            assert refused(op) == "merge_outdated"
            assert message(op).startswith("The branch is not at the head this merge was prepared with")

    run10(store_dsn, github, tmp_path, body, token=READER)


def test_a_moved_branch_and_a_missing_preparation_are_refused_with_their_own_messages(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=forked_world())
    head, _tip = moved_on(github)

    async def body(r: R10) -> None:
        _kit, _company, sid = await started(r)
        op = await r.run(sid, "github.commit", MERGE)
        assert refused(op) == "merge_outdated"
        assert message(op) == commit._not_prepared(None, "feature")
        ok(await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"}), "github.checkout")
        ok(await r.run(sid, "github.merge_base", PREPARE), "github.merge_base")
        (root_of(r, sid) / APP_FILE).write_text("x = 4\n")
        now = advance(github, REPO, "feature", {"other.txt": "other\n"})
        op = await r.run(sid, "github.commit", MERGE)
        assert refused(op) == "merge_outdated"
        moved = commit.MERGE_MOVED.format(branch="feature", prepared=head, source=REPO, state=f"is at {now}")
        assert message(op) == moved
        there = github.double.world.repo("octo-org", "hello")
        assert there is not None
        del there.refs[BRANCH]
        op = await r.run(sid, "github.commit", MERGE)
        assert refused(op) == "merge_outdated"
        assert f"in {REPO}, where this commit goes, the branch does not exist now" in message(op)

    run10(store_dsn, github, tmp_path, body, token=READER)


def test_an_account_chosen_for_the_task_is_never_replaced_and_the_refusal_names_the_writer(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The task's own choice may only read the repository: `github.merge_base` is `repo_read_only` before the
    workspace changes and names the record that may write it; the preparation made with that record is committed and
    pushed with it, without naming it again. A commit and a push that name the reader are refused the same way."""
    github = start_github(world=forked_world())
    head, _tip = moved_on(github)

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        reader = kit.hub.add(identity_body(token=READER, signing_key=user_signing_key()), owner=ALICE)
        await choose(kit.env.pool, enabled=[(company, WG)], task_choice=reader, session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.merge_base", PREPARE)
        assert refused(op) == "repo_read_only"
        assert message(op).startswith(f"The GitHub account octo-user may only read {REPO} (its rights there: triage")
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))
        assert not root_of(r, sid).exists()

        ok(await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"}), "github.checkout")
        prepared = await r.run(sid, "github.merge_base", {**PREPARE, "github_identity": company})
        ok(prepared, "github.merge_base")
        (root_of(r, sid) / APP_FILE).write_text("x = 4\n")
        named = {**MERGE, "github_identity": reader}
        op = await r.run(sid, "github.commit", named)
        assert refused(op) == "repo_read_only"
        assert f"the head branch of pull request #1 is in {REPO} itself" in message(op)
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))

        made = await r.run(sid, "github.commit", MERGE)
        sha = ok(made, "github.commit")["commit_sha"]
        assert (acted(made), made.result["parent_sha"]) == (company, head)  # type: ignore[index]
        op = await r.run(sid, "github.commit", MERGE)
        assert refused(op) == "merge_outdated"
        assert f"committed already as {sha}" in message(op)
        assert "push that commit with github.push" in message(op)
        push = {"repo": REPO, "branch": "feature", "commit_sha": sha}
        op = await r.run(sid, "github.push", {**push, "github_identity": reader})
        assert refused(op) == "repo_read_only"
        assert f"the merge commit {sha} was made in {REPO} itself" in message(op)
        assert message(op).endswith(identity.USE_WRITER.format(identity=company, login=BOT))
        pushed = await r.run(sid, "github.push", push)
        ok(pushed, "github.push")
        assert (acted(pushed), refs(github, REPO)[BRANCH]) == (company, sha)
        op = await r.run(sid, "github.commit", MERGE)  # pushed already: the next step is a new preparation
        assert refused(op) == "merge_outdated"
        assert f"committed already as {sha}. Next step: call github.merge_base" in message(op)

    run10(store_dsn, github, tmp_path, body, token=READER)


def test_without_an_account_that_may_write_the_repository_nothing_is_prepared(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=forked_world())
    moved_on(github)

    async def body(r: R10) -> None:
        kit, _company, sid = await started(r)
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.merge_base", PREPARE)
        assert refused(op) == "repo_read_only"
        assert "never reach the pull request" in message(op)
        assert message(op).endswith(identity.NO_WRITER)
        assert not root_of(r, sid).exists()
        assert writes(github) == []

    run10(store_dsn, github, tmp_path, body, token=READER)


@pytest.mark.parametrize("case", ["preparation gone", "another session", "another device", "no fork possible"])
def test_the_push_of_a_merge_commit_reaches_the_pull_request_without_its_preparation(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The session lost the preparation after the commit (a checkout, a move to another device), or another session of
    the task pushes: the merge commit made in the repository goes to the pull request's branch there, never to the own
    account's fork. On another device the commit's result is the attested one of the device that made it. A repository
    that allows no fork, of which the own account has none, does not refuse the push either."""
    forks = case != "no fork possible"
    github = start_github(world=forked_world(fork_exists=forks, allow=forks))
    moved_on(github)
    stale = refs(github, FORK).get(BRANCH)

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        ok(await r.run(sid, "github.merge_base", PREPARE), "github.merge_base")
        (root_of(r, sid) / APP_FILE).write_text("x = 4\n")
        made = await r.run(sid, "github.commit", MERGE)
        result = ok(made, "github.commit")
        sha = result["commit_sha"]
        if case == "another session":
            sid = await r.ok.session(2, depth=1)
            await deliver(kit.env.pool, ALICE, 2, task_id=TASK, session_id=sid)
            await choose(kit.env.pool, enabled=[(company, WG)], session_id=sid, task_id=TASK)
        else:
            async with kit.env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.merge_prep WHERE session_id = %s", (sid,))
        if case == "another device":  # this device has no row of the commit, only the attested result

            async def unknown(*_args: Any) -> None:
                return None

            async def registered(*_args: Any) -> list[Any]:
                return []

            async def attested(*_args: Any, **_kwargs: Any) -> list[tuple[str, dict[str, Any]]]:
                return [("github.commit", {**result, "commit_sha": "a" * 40}), ("github.commit", dict(result))]

            monkeypatch.setattr(records, "commit_result", unknown)
            monkeypatch.setattr(device_api, "succeeded_operations", registered)
            monkeypatch.setattr(results, "_attested_results", attested)
        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": sha})
        assert "fork" not in ok(pushed, "github.push")
        assert acted(pushed) == company
        assert (refs(github, REPO)[BRANCH], refs(github, FORK).get(BRANCH)) == (sha, stale)

    run10(store_dsn, github, tmp_path, body, token=READER)


def test_a_writer_that_lost_its_right_meanwhile_is_refused(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The identity taken in place of the reader may not write either when the check runs again (its right ended since
    it was read): `repo_read_only` with what a person can grant, no third attempt."""
    github = start_github(world=forked_world())
    moved_on(github)
    asked: list[str] = []

    async def reads_only(*_args: Any) -> None:
        asked.append(identity.current().identity_id)
        raise identity.WriterNeeded("It may only read.")

    async def body(r: R10) -> None:
        _kit, company, sid = await started(r)
        monkeypatch.setattr(merge_base, "writes_here", reads_only)
        op = await r.run(sid, "github.merge_base", PREPARE)
        assert refused(op) == "repo_read_only"
        assert message(op) == "It may only read." + identity.NO_WRITER
        assert len(asked) == 2
        assert asked[1] == company != asked[0]
        assert not root_of(r, sid).exists()

    run10(store_dsn, github, tmp_path, body, token=READER)


def test_a_preparation_whose_identity_the_hub_refuses_now_is_not_committed_in_the_fork(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The record of the preparation's identity is no longer cached and the hub refuses it: the order goes on with the
    own account, which may only read the repository, and no other account may write it."""
    github = start_github(world=forked_world())
    moved_on(github)

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        assert acted(await r.run(sid, "github.merge_base", PREPARE)) == company
        async with kit.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.github_identity_cache WHERE id = %s", (company,))
        kit.hub.refusals[company] = (403, {"error": "forbidden"})
        op = await r.run(sid, "github.commit", MERGE)
        assert refused(op) == "repo_read_only"
        assert message(op).endswith(identity.NO_WRITER)
        assert not [path for path in writes(github) if "/repos/" in path]  # only the App's token requests

    run10(store_dsn, github, tmp_path, body, token=READER)


@pytest.mark.parametrize("fork_exists", [True, False])
def test_an_identity_no_longer_enabled_does_not_commit_the_merge_it_prepared(
    store_dsn: str, start_github: Any, tmp_path: Path, fork_exists: bool
) -> None:
    """The preparation's identity acts only while the task owner may use it: taken back from the workgroup, the order
    of the resolution goes on with the own account, which may only read the repository. The merge commit goes neither
    to its fork nor to one created for it."""
    github = start_github(world=forked_world(fork_exists=fork_exists))
    moved_on(github)

    async def body(r: R10) -> None:
        kit, company, sid = await started(r)
        assert acted(await r.run(sid, "github.merge_base", PREPARE)) == company
        async with store_session(kit.env.pool) as conn:
            found = [
                await merge_prep.acted(conn, sid, REPO, branch=branch, commit_sha=sha)
                for branch, sha in (("feature", None), ("topic", None), ("feature", "a" * 40))
            ]
        assert found == [company, None, None]
        await choose(kit.env.pool, enabled=[], session_id=sid, task_id=TASK)
        op = await r.run(sid, "github.commit", MERGE)
        assert refused(op) == "repo_read_only"
        assert message(op).endswith(identity.NO_WRITER)
        assert not [path for path in writes(github) if "/repos/" in path]  # only the App's token requests

    run10(store_dsn, github, tmp_path, body, token=READER)
