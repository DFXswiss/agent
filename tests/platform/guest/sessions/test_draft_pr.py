"""U-GST-draft-pr: the draft pull request before the code (``agent_guest.draftpr``, the api.sock ops
``draft_pr.observe`` and ``draft_pr.event``, ``hook_addons/draft_pr.py``; contracts/changes/DRAFT-PR.md).

Task sessions wrote code for 30 to 60 minutes without a pull request because the rule waited for their first commit
(2026-12-02). These tests fail without the guest's watch: the first change of a repository without a known pull
request of the task is told at once and journaled once (``session.pr_missing``, the hub's "no PR" mark starts from
it), an accepted github.commit with a change is told in the next hook answer of a commit request, and reading,
research files, later changes and a known pull request say nothing.
"""

from __future__ import annotations

import contextlib
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import draftpr, sessions
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.clock import iso_ms
from agent_guest.control import ControlContext
from agent_guest.hook_addons import draft_pr as addon
from agent_guest.hooks import HookCall
from agent_guest.schema import SchemaSet
from agent_guest.state import Session
from tests.platform.guest.conftest import FakeClock, make_session
from tests.platform.guest.hooks.conftest import HookClient, bodies, tool_body
from tests.platform.guest.sessions.conftest import SESSION, TASK

OTHER = "01a1ee56-5e00-7003-8f1b-340691d99f09"
OTHER_TOKEN = "b3RoZXItc2Vzc2lvbi10b2tlbi1mb3ItdGVzdHMtOTk5"
OTHER_TASK = "01a1ee56-5e00-7005-8f1b-340691d99f0a"
WORK = f"/srv/sessions/{SESSION}/work"
CODE = f"{WORK}/repos/example-org/example-repo/src/parser.py"
REPO = "example-org/example-repo"
TOLD = draftpr.INSTRUCTION.format(repo=REPO)


def known(
    manager: sessions.SessionManager, session_id: str = SESSION, task_id: str = TASK, depth: int | None = None
) -> None:
    """The session's recorded identity, as ``SessionManager.create`` writes it (``depth`` only when given)."""
    meta = manager._meta(session_id)
    meta["identity"] = {"task_id": task_id} if depth is None else {"task_id": task_id, "depth": depth}
    manager._write_meta(session_id, meta)


def observe(api_client: ApiClient, path: str | None, session_id: str = SESSION) -> Any:
    return api_client.call("draft_pr.observe", {"session_id": session_id, "path": path})["notice"]


def event(api_client: ApiClient, kind: str, repo: str = "Example-Org/Example-Repo", session_id: str = SESSION) -> Any:
    return api_client.call("draft_pr.event", {"session_id": session_id, "kind": kind, "repo": repo})


@pytest.fixture
def watched(manager: sessions.SessionManager, session: Session) -> Session:
    known(manager)
    return session


# -- texts and paths -------------------------------------------------------------------------------------------------


def test_the_instruction_is_a_session_notice_and_names_the_steps(schemas: SchemaSet) -> None:
    for text in (TOLD, f"{TOLD}\n\n{TOLD}"):
        assert schemas.errors("mcp/objects.json#/$defs/session_notice", text) == []
        assert schemas.errors("mcp/objects.json#/$defs/hook_context", text) == []
    for part in ("github.commit", "allow_empty true", "github.push", "draft true", "before you write more code"):
        assert part in TOLD
    assert "answers duplicate" in TOLD
    assert f'{draftpr.FLAG_MINUTES} minutes after this first change the task is marked "no PR"' in TOLD
    # the duplicate answer silences this session only: the hub's mark counts the task's own pull requests
    assert "this session is not told again" in TOLD
    assert "a pull request of another task does not clear the mark" in TOLD


def test_the_instruction_creates_the_branch_at_its_initial_commit() -> None:
    """A branch created at the base commit ran `ci-cancel.yml` on that commit, and its six skipped checks showed on the
    release pull request whose head is the same commit (#1537, run 50164700882): the steps start with the signed
    initial commit to the new branch, whose push creates the branch, and name github.create_branch only as the fork
    exception."""
    steps = draftpr.STEPS
    assert steps.startswith("github.commit to the new branch")
    assert "github.push, which creates the branch at that commit" in steps
    assert "no github.create_branch from the base first, unless the account may only read the repository" in steps
    assert steps.index("github.commit") < steps.index("github.push") < steps.index("github.create_pull_request")
    assert "github.create_branch from the base, github.commit" not in TOLD


def test_the_minutes_of_the_instruction_are_the_hubs() -> None:
    from agent_hub.sessions.rows import NO_PR_AFTER  # noqa: PLC0415 - the hub package is only needed here

    assert NO_PR_AFTER.total_seconds() == draftpr.FLAG_MINUTES * 60


def test_only_a_file_in_a_checkout_directory_names_a_repository() -> None:
    assert draftpr.checkout_repo(WORK, CODE) == REPO
    assert draftpr.checkout_repo(WORK, "repos/Example-Org/Repo.js/a/b.ts") == "example-org/repo.js"
    assert draftpr.checkout_repo(WORK + "/", "./repos/o/n/README.md") == "o/n"
    for outside in (
        "notes.md",  # research notes in the workspace
        "repos/o/n",  # the directory itself is no written file
        "repos/o/README.md",
        "bundles/o/n/git.bundle",
        "/etc/passwd",
        f"{WORK}/../other/repos/o/n/a.py",
        "repos/o/../../x/y/z.py",
        "repos/o!/n/a.py",
    ):
        assert draftpr.checkout_repo(WORK, outside) is None, outside


# -- observe and event -----------------------------------------------------------------------------------------------


def test_the_first_write_is_told_and_journaled_once(
    api_client: ApiClient, watched: Session, context: ControlContext, clock: FakeClock, schemas: SchemaSet
) -> None:
    assert observe(api_client, CODE) == TOLD
    [body] = bodies(context, draftpr.JOURNAL_KIND)
    assert body == {"since": iso_ms(clock.now()), "at": iso_ms(clock.now())}
    assert schemas.errors("guest/journal/session.pr_missing.json", body) == []
    clock.advance(3600)
    assert observe(api_client, CODE) is None  # not told on every edit, and no second record
    event(api_client, draftpr.COMMIT)
    assert observe(api_client, None) is None  # a commit of a repository told already
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1


def test_an_accepted_commit_is_told_in_the_next_hook_answer_once(
    api_client: ApiClient, watched: Session, context: ControlContext
) -> None:
    assert event(api_client, draftpr.COMMIT) == {}
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1
    assert observe(api_client, None) == TOLD
    assert observe(api_client, None) is None
    # a write answers only its own instruction; the commit's notice waits for the hook of a github.commit request
    event(api_client, draftpr.COMMIT, repo="o/first")
    assert observe(api_client, f"{WORK}/repos/o/second/a.py") == draftpr.INSTRUCTION.format(repo="o/second")
    assert observe(api_client, None) == draftpr.INSTRUCTION.format(repo="o/first")


def test_reading_and_research_files_say_nothing(
    api_client: ApiClient, watched: Session, context: ControlContext
) -> None:
    assert observe(api_client, f"{WORK}/notes/findings.md") is None
    assert observe(api_client, "/tmp/scratch.py") is None
    assert observe(api_client, None) is None
    assert bodies(context, draftpr.JOURNAL_KIND) == []
    with context.journal.transaction() as db:  # nothing was written for the task
        assert db.execute("SELECT count(*) FROM guest_meta WHERE key LIKE 'draft_pr:%'").fetchone() == (0,)


def test_a_settled_repository_and_a_path_outside_a_checkout_need_no_transaction(
    api_client: ApiClient, watched: Session, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert observe(api_client, CODE) == TOLD
    assert (TASK, REPO) in draftpr.settled(context)

    def refused() -> Any:
        raise AssertionError("no transaction on the hook path")

    monkeypatch.setattr(context.journal, "transaction", refused)
    assert observe(api_client, CODE) is None
    assert observe(api_client, f"{WORK}/notes.md") is None


def test_a_record_that_fails_settles_nothing(
    watched: Session, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The transaction rolls back, so the pair stays unsettled and the next change is told and journaled."""

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(context.journal, "insert", broken)
    with pytest.raises(sqlite3.OperationalError):
        draftpr.observe(context, SESSION, CODE)
    with pytest.raises(sqlite3.OperationalError):
        draftpr.event(context, SESSION, draftpr.COMMIT, REPO)
    assert draftpr.settled(context) == set()
    monkeypatch.undo()
    assert draftpr.observe(context, SESSION, CODE) == TOLD
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1
    assert (TASK, REPO) in draftpr.settled(context)


def test_a_known_pull_request_of_the_task_silences_its_repository_on_every_branch(
    api_client: ApiClient, manager: sessions.SessionManager, watched: Session, context: ControlContext
) -> None:
    assert event(api_client, draftpr.OPENED) == {}
    assert event(api_client, draftpr.OPENED, repo=REPO) == {}  # known once, in any spelling
    assert observe(api_client, CODE) is None
    event(api_client, draftpr.COMMIT)
    assert observe(api_client, None) is None
    assert bodies(context, draftpr.JOURNAL_KIND) == []
    with context.journal.transaction() as db:
        assert draftpr._load(db, TASK)["prs"] == [REPO]
    # another session of the same task on this VM shares what the guest knows
    context.state.save_session(make_session(OTHER, token=OTHER_TOKEN))
    known(manager, OTHER)
    assert observe(api_client, CODE.replace(SESSION, OTHER), session_id=OTHER) is None
    # another task on the same VM knows nothing of it
    known(manager, OTHER, OTHER_TASK)
    assert observe(api_client, CODE.replace(SESSION, OTHER), session_id=OTHER) == TOLD


def test_a_session_whose_task_is_unknown_is_never_told(
    api_client: ApiClient, manager: sessions.SessionManager, session: Session, context: ControlContext
) -> None:
    assert observe(api_client, CODE) is None
    assert event(api_client, draftpr.COMMIT) == {}
    assert bodies(context, draftpr.JOURNAL_KIND) == []
    for op, args in (
        ("draft_pr.observe", {"session_id": OTHER, "path": CODE}),
        ("draft_pr.event", {"session_id": OTHER, "kind": "opened", "repo": "o/n"}),
    ):
        with pytest.raises(ApiSockError) as caught:
            api_client.call(op, args)
        assert caught.value.code == "not_found"


def test_a_subagent_is_never_told_but_its_first_change_is_journaled(
    api_client: ApiClient, manager: sessions.SessionManager, session: Session, context: ControlContext
) -> None:
    """693 ``duplicate`` answers in 2026-12-02..09: a subagent on another VM was told to open its task's pull request
    again. Its main session names the pull request; the hub's "no PR" mark still starts from the first change."""
    known(manager, depth=1)
    assert draftpr.subagent(context, SESSION)
    assert observe(api_client, CODE) is None
    event(api_client, draftpr.COMMIT, repo="o/committed")
    assert observe(api_client, None) is None  # no notice was left for the commit's hook answer
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 2
    # settled for the subagent only, never for the task
    assert draftpr.settled(context) == {(SESSION, REPO), (SESSION, "o/committed")}
    # the main session of a task (depth 0) and a session whose depth is unknown are told
    known(manager, depth=0)
    assert not draftpr.subagent(context, SESSION)
    assert observe(api_client, f"{WORK}/repos/o/main/a.py") == draftpr.INSTRUCTION.format(repo="o/main")
    known(manager)
    assert not draftpr.subagent(context, SESSION)


def test_the_depth_is_read_before_the_journal_lock(
    api_client: ApiClient,
    manager: sessions.SessionManager,
    session: Session,
    context: ControlContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The session's meta file is read outside ``journal.transaction`` (guest-wide lock, ``BEGIN IMMEDIATE``)."""
    known(manager, depth=1)
    inside: list[bool] = []
    held = [False]
    transaction, depth = context.journal.transaction, sessions.SessionManager.depth

    @contextlib.contextmanager
    def watched_transaction() -> Any:
        held[0] = True
        try:
            with transaction() as db:
                yield db
        finally:
            held[0] = False

    def watched_depth(self: sessions.SessionManager, session_id: str) -> int | None:
        inside.append(held[0])
        return depth(self, session_id)

    monkeypatch.setattr(context.journal, "transaction", watched_transaction)
    monkeypatch.setattr(sessions.SessionManager, "depth", watched_depth)
    assert observe(api_client, CODE) is None
    event(api_client, draftpr.COMMIT, repo="o/committed")
    event(api_client, draftpr.OPENED, repo="o/opened")  # an opened pull request needs no depth
    assert inside == [False, False]


def test_a_main_session_is_told_after_its_subagent_changed_the_repository_first(
    api_client: ApiClient,
    manager: sessions.SessionManager,
    session: Session,
    context: ControlContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The subagent's change is journaled for the task but settles the repository only for the subagent: the main
    session of the same task on this VM is still told on its own first change, and the record stays one."""
    known(manager, depth=1)
    context.state.save_session(make_session(OTHER, token=OTHER_TOKEN))
    known(manager, OTHER, depth=0)
    assert observe(api_client, CODE) is None
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1
    with context.journal.transaction() as db:
        assert draftpr._load(db, TASK) == {"repos": [], "prs": [], "journaled": [REPO], "notices": {}}
    original = context.journal.transaction

    def refused() -> Any:
        raise AssertionError("no transaction on the hook path")

    monkeypatch.setattr(context.journal, "transaction", refused)
    assert observe(api_client, CODE) is None  # the subagent's later writes need no transaction
    monkeypatch.setattr(context.journal, "transaction", original)
    main = CODE.replace(SESSION, OTHER)
    assert observe(api_client, main, session_id=OTHER) == TOLD
    assert observe(api_client, main, session_id=OTHER) is None
    # a commit of the main session in a repository only its subagent journaled leaves the notice, no second record
    event(api_client, draftpr.COMMIT, repo="o/sub", session_id=SESSION)
    event(api_client, draftpr.COMMIT, repo="o/sub", session_id=OTHER)
    assert observe(api_client, None, session_id=OTHER) == draftpr.INSTRUCTION.format(repo="o/sub")
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 2
    assert {(TASK, REPO), (TASK, "o/sub")} <= draftpr.settled(context)


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("draft_pr.observe", {}),
        ("draft_pr.observe", {"session_id": SESSION}),
        ("draft_pr.observe", {"session_id": SESSION, "path": ""}),
        ("draft_pr.observe", {"session_id": SESSION, "path": 5}),
        ("draft_pr.observe", {"session_id": SESSION, "path": "a" * 4097}),
        ("draft_pr.observe", {"session_id": 5, "path": None}),
        ("draft_pr.observe", {"session_id": SESSION, "path": None, "kind": "write"}),
        ("draft_pr.event", {"session_id": SESSION, "kind": "commit"}),
        ("draft_pr.event", {"session_id": SESSION, "kind": "read", "repo": "o/n"}),
        ("draft_pr.event", {"session_id": SESSION, "kind": ["commit"], "repo": "o/n"}),
        ("draft_pr.event", {"session_id": SESSION, "kind": "commit", "repo": ""}),
        ("draft_pr.event", {"session_id": 5, "kind": "commit", "repo": "o/n"}),
    ],
)
def test_the_ops_check_their_arguments(api_client: ApiClient, watched: Session, op: str, args: dict[str, Any]) -> None:
    with pytest.raises(ApiSockError) as caught:
        api_client.call(op, args)
    assert caught.value.code == "request_invalid"


# -- the hook addon --------------------------------------------------------------------------------------------------


def body(tool: str, tool_input: Any) -> dict[str, Any]:
    return tool_body("PostToolUse", tool, tool_input)


def test_the_addon_reads_file_tools_and_asks_after_commit_requests_only() -> None:
    assert addon.ADDON.events == frozenset({"PostToolUse"})
    for tool in ("Write", "Edit", "MultiEdit"):
        assert addon.written(body(tool, {"file_path": CODE})) == CODE
    assert addon.written(body("NotebookEdit", {"notebook_path": "a.ipynb"})) == "a.ipynb"
    assert addon.written(body(addon.REQUEST_TOOL, {"type": "github.commit", "params": {}})) is None
    synced = {"direction": "from_vm", "path": "repos/o/n/"}
    assert addon.written(body(addon.SYNC_TOOL, synced)) == f"repos/o/n/{addon.SYNCED}"
    assert draftpr.checkout_repo(WORK, f"repos/o/n/{addon.SYNCED}") == "o/n"  # a whole checkout brought back
    assert draftpr.checkout_repo(WORK, f"repos/{addon.SYNCED}") is None  # above a checkout: no repository
    for tool, tool_input in (
        (addon.SYNC_TOOL, {"direction": "to_vm", "path": "repos/o/n"}),
        (addon.SYNC_TOOL, {"direction": "from_vm"}),
        (addon.SYNC_TOOL, {"direction": "from_vm", "path": "a" * 4095}),
        (addon.REQUEST_TOOL, {"type": "github.push", "params": {}}),
        (addon.REQUEST_TOOL, {"type": "github.checkout", "params": {}}),
        (addon.REQUEST_TOOL, "not an object"),
        ("Read", {"file_path": CODE}),
        ("Grep", {"pattern": "x"}),
        ("Write", "not an object"),
        ("Write", {"file_path": ""}),
        ("Write", {"file_path": 5}),
        ("Write", {"file_path": "a\x00b"}),
        ("Write", {"file_path": "a" * 4097}),
        ("Edit", {"path": CODE}),
        ("mcp__platform__get_task", {"task_id": TASK}),
    ):
        assert addon.written(body(tool, tool_input)) is addon.NOTHING, (tool, tool_input)


def test_the_addon_handles_only_decorated_calls_with_a_body() -> None:
    class Unused:
        def call(self, *_args: object) -> None:
            raise AssertionError("no op")

    unused = SimpleNamespace(control=Unused())
    written = body("Write", {"file_path": CODE})
    reading = body("Read", {"file_path": CODE})
    for call in (
        HookCall(event="PostToolUse", session_id="s", body=written, decision="none", decorate=False),
        HookCall(event="PostToolUse", session_id="s", body=None, decision="none", decorate=True),
        HookCall(event="PostToolUse", session_id="s", body=reading, decision="none", decorate=True),
    ):
        assert addon.handle(unused, call) is None  # type: ignore[arg-type]

    class Odd:
        def call(self, *_args: object) -> dict[str, Any]:
            return {"notice": 5}

    decorated = HookCall(event="PostToolUse", session_id="s", body=written, decision="none", decorate=True)
    assert addon.handle(SimpleNamespace(control=Odd()), decorated) is None  # type: ignore[arg-type]


def context_of(answer: dict[str, Any]) -> str | None:
    found = answer.get("hookSpecificOutput", {}).get("additionalContext")
    return found if isinstance(found, str) else None


def test_the_hook_answers_carry_the_instruction(
    api_client: ApiClient, watched: Session, api_port: int, context: ControlContext, schemas: SchemaSet
) -> None:
    # MultiEdit: the file capture of Write/Edit (hook_addons/file_changes.py) needs a real workspace
    hooks = HookClient(api_port)
    research = hooks.post("PostToolUse", body("MultiEdit", {"file_path": f"{WORK}/notes.md", "edits": []})).json()
    assert context_of(research) is None
    answer = hooks.post("PostToolUse", body("MultiEdit", {"file_path": CODE, "edits": []})).json()
    assert context_of(answer) == TOLD
    assert schemas.errors("mcp/hooks/PostToolUse.response.json", answer) == []
    assert context_of(hooks.post("PostToolUse", body("MultiEdit", {"file_path": CODE, "edits": []})).json()) is None
    # code brought back from the work VM into another checkout is a first change of that repository
    synced = hooks.post("PostToolUse", body(addon.SYNC_TOOL, {"direction": "from_vm", "path": "repos/o/w"})).json()
    assert context_of(synced) == draftpr.INSTRUCTION.format(repo="o/w")
    # the notice a commit of another repository left comes with the answer of that request_operation call
    event(api_client, draftpr.COMMIT, repo="o/n")
    request = body(addon.REQUEST_TOOL, {"type": "github.commit", "params": {"repo": "o/n", "branch": "b"}})
    assert context_of(hooks.post("PostToolUse", request).json()) == draftpr.INSTRUCTION.format(repo="o/n")
    assert bodies(context, "guest.error") == []
