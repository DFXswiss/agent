"""U-GST-draft-pr (contracts/changes/PULL-REPOS.md): the start of a session names the repositories in which the hub
knows an open pull request of its task (`pull_repos`), and the guest knows them from
that start (`agent_guest.draftpr.seed`).

Task 01a2a250 moved to a new VM seven times on 2026-12-23: each new guest knew no pull request of the task, so the
session's first change was journaled `session.pr_missing` four times, and the session sent
`github.create_pull_request` again four times only to teach the guest. These tests fail without the seed: a start with
`pull_repos` makes the first change of such a repository silent, without a `session.pr_missing` record, for a new start
and for a resume alike, and a repository the start does not name is still told and journaled.
"""

from __future__ import annotations

from agent_guest import draftpr, sessions
from agent_guest.control import ControlContext
from tests.platform.guest.hooks.conftest import bodies
from tests.platform.guest.sessions.conftest import RESUME, SESSION, TASK, request

REPO = "example-org/example-repo"
OTHER_REPO = "example-org/other-repo"


def code(context: ControlContext, repo: str) -> str:
    """A file written in the checkout directory of `repo` in the session's workspace."""
    found = context.state.session(SESSION)
    assert found is not None
    return f"{found.workspace}/repos/{repo}/src/parser.py"


def test_a_start_with_pull_repos_makes_the_first_change_of_that_repository_silent(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    manager.create(request(pull_repos=[REPO]))
    assert draftpr.observe(context, SESSION, code(context, REPO)) is None
    assert bodies(context, draftpr.JOURNAL_KIND) == []
    assert (TASK, REPO) in draftpr.settled(context)
    # a repository the start does not name is still told and journaled once
    told = draftpr.observe(context, SESSION, code(context, OTHER_REPO))
    assert told == draftpr.INSTRUCTION.format(repo=OTHER_REPO)
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1


def test_the_instruction_claims_only_the_core_pull_requests_and_keeps_the_duplicate_way_for_every_other() -> None:
    """The start names only the open pull requests of the core repositories, and an older runner or hub names none:
    the instruction says no more than that, and offers the `duplicate` way for every pull request of the task the
    session does not know, whenever it was opened."""
    text = draftpr.INSTRUCTION.format(repo=REPO)
    assert "open pull requests of this task in the platform's core repositories" in text
    assert "when this session started are already known here" in text
    assert "this session does not know, whenever it was opened, request github.create_pull_request" in text
    assert "it answers duplicate with that pull request" in text
    assert "opened after that" not in text


def test_a_commit_of_a_named_repository_is_no_first_change(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    manager.create(request(pull_repos=[REPO]))
    draftpr.event(context, SESSION, draftpr.COMMIT, "Example-Org/Example-Repo")
    assert draftpr.observe(context, SESSION, None) is None
    assert bodies(context, draftpr.JOURNAL_KIND) == []


def test_a_start_without_pull_repos_still_tells_the_first_change(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """An older runner or hub sends no list: the guest keeps the former behaviour and writes no state at the start."""
    manager.create(request())
    with context.journal.transaction() as db:
        assert db.execute("SELECT count(*) FROM guest_meta WHERE key LIKE 'draft_pr:%'").fetchone() == (0,)
    assert draftpr.observe(context, SESSION, code(context, REPO)) == draftpr.INSTRUCTION.format(repo=REPO)
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1


def test_a_resume_with_pull_repos_adds_them_to_what_the_vm_knows(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """A resume (also on another VM, as a restored start) names the list again; the guest adds it to what it learned."""
    manager.create(request())
    draftpr.event(context, SESSION, draftpr.OPENED, OTHER_REPO)
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    resumed = request(resume_claude_session_id=RESUME, pull_repos=[REPO])
    resumed.pop("initial_prompt")
    manager.create(resumed)
    with context.journal.transaction() as db:
        assert sorted(draftpr._load(db, TASK)["prs"]) == [REPO, OTHER_REPO]
    assert draftpr.observe(context, SESSION, code(context, REPO)) is None
    assert bodies(context, draftpr.JOURNAL_KIND) == []


def test_the_seed_writes_only_on_change_and_outlives_the_control_process(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    manager.create(request(pull_repos=[REPO]))
    with context.journal.transaction() as db:
        before = db.total_changes
        draftpr.seed(db, TASK, [REPO.upper()])  # known already, in another spelling
        assert db.total_changes == before
    draftpr.settled(context).clear()  # a restarted control process starts with an empty cache
    assert draftpr.observe(context, SESSION, code(context, REPO)) is None
    assert bodies(context, draftpr.JOURNAL_KIND) == []
