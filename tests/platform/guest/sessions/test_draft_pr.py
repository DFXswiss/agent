"""U-GST-draft-pr: the draft pull request before the code (``agent_guest.draftpr``, the api.sock ops
``draft_pr.observe`` and ``draft_pr.opened``, ``hook_addons/draft_pr.py``; contracts/changes/DRAFT-PR.md).

Task sessions wrote code for 30 to 60 minutes without a pull request because the rule waited for their first commit
(2026-12-02). These tests fail without the guest's watch: the first change of a repository without a pull request of
the task is told at once, a task that goes on for ``LIMIT_SECONDS`` is flagged once (journal ``session.pr_missing``),
and reading, research files and a known pull request say nothing.
"""

from __future__ import annotations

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
OTHER_TASK = "01a1ee56-5e00-7005-8f1b-340691d99f0a"
WORK = f"/srv/sessions/{SESSION}/work"
CODE = f"{WORK}/repos/example-org/example-repo/src/parser.py"


def known(manager: sessions.SessionManager, session_id: str = SESSION, task_id: str = TASK) -> None:
    """The session's recorded identity, as ``SessionManager.create`` writes it."""
    meta = manager._meta(session_id)
    meta["identity"] = {"task_id": task_id}
    manager._write_meta(session_id, meta)


def write(path: str = CODE) -> dict[str, str]:
    return {"session_id": SESSION, "kind": "write", "path": path}


def commit(
    repo: str = "Example-Org/Example-Repo", branch: str = "feature/x", session_id: str = SESSION
) -> dict[str, str]:
    return {"session_id": session_id, "kind": "commit", "repo": repo, "branch": branch}


def notice(api_client: ApiClient, args: dict[str, str]) -> Any:
    return api_client.call("draft_pr.observe", args)["notice"]


@pytest.fixture
def watched(manager: sessions.SessionManager, session: Session) -> Session:
    known(manager)
    return session


# -- texts and paths -------------------------------------------------------------------------------------------------


def test_the_texts_are_session_notices_and_name_the_steps(schemas: SchemaSet) -> None:
    first = draftpr.INSTRUCTION.format(repo="example-org/example-repo", minutes=10)
    flagged = draftpr.FLAGGED.format(repo="example-org/example-repo", minutes=10)
    for text in (first, flagged):
        assert schemas.errors("mcp/objects.json#/$defs/session_notice", text) == []
        assert schemas.errors("mcp/objects.json#/$defs/hook_context", text) == []
        for step in ("github.create_branch", "allow_empty true", "github.push", "draft true"):
            assert step in text
    assert "before you write more code" in first
    assert "10 minutes" in first
    assert '"no PR"' in first
    assert "is now marked" in flagged
    assert draftpr.LIMIT_SECONDS == 600.0


def test_only_a_file_in_a_checkout_directory_names_a_repository() -> None:
    assert draftpr.checkout_repo(WORK, CODE) == "example-org/example-repo"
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


# -- observe and opened ----------------------------------------------------------------------------------------------


def test_the_first_change_is_told_at_once_and_the_limit_flags_the_task_once(
    api_client: ApiClient, watched: Session, context: ControlContext, clock: FakeClock, schemas: SchemaSet
) -> None:
    first = notice(api_client, write())
    assert first == draftpr.INSTRUCTION.format(repo="example-org/example-repo", minutes=10)
    began = clock.now()
    clock.advance(draftpr.LIMIT_SECONDS - 1)
    assert notice(api_client, write()) is None  # nothing in between: not told on every edit
    assert notice(api_client, commit()) is None  # the same repository, another kind of change
    assert bodies(context, draftpr.JOURNAL_KIND) == []
    clock.advance(1)
    flagged = notice(api_client, commit())
    assert flagged == draftpr.FLAGGED.format(repo="example-org/example-repo", minutes=10)
    [body] = bodies(context, draftpr.JOURNAL_KIND)
    assert body == {"since": iso_ms(began), "at": iso_ms(clock.now())}
    assert schemas.errors("guest/journal/session.pr_missing.json", body) == []
    clock.advance(3600)
    assert notice(api_client, write()) is None
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1


def test_reading_and_research_files_say_nothing(
    api_client: ApiClient, watched: Session, context: ControlContext
) -> None:
    assert notice(api_client, write(f"{WORK}/notes/findings.md")) is None
    assert notice(api_client, write("/tmp/scratch.py")) is None
    with context.journal.transaction() as db:
        assert db.execute("SELECT count(*) FROM guest_meta WHERE key LIKE 'draft_pr:%'").fetchone() == (0,)


def test_a_known_pull_request_of_the_task_silences_its_repository_and_branch(
    api_client: ApiClient, manager: sessions.SessionManager, watched: Session, context: ControlContext
) -> None:
    assert notice(api_client, write()) is not None
    opened = {"session_id": SESSION, "repo": "Example-Org/Example-Repo", "head": "feature/x"}
    assert api_client.call("draft_pr.opened", opened) == {}
    assert api_client.call("draft_pr.opened", opened) == {}  # a duplicate is known once
    assert notice(api_client, write()) is None
    assert notice(api_client, commit()) is None
    # a subagent of the same task on this VM shares what the guest knows
    context.state.save_session(make_session(OTHER, token="b3RoZXItc2Vzc2lvbi10b2tlbi1mb3ItdGVzdHMtOTk5"))
    known(manager, OTHER)
    assert notice(api_client, commit(session_id=OTHER)) is None
    # a commit to another branch of the repository has no pull request yet
    second = notice(api_client, commit(branch="feature/y"))
    assert second == draftpr.INSTRUCTION.format(repo="example-org/example-repo", minutes=10)
    with context.journal.transaction() as db:
        state = draftpr._load(db, TASK)
    assert state["prs"] == [["example-org/example-repo", "feature/x"]]
    # another task on the same VM knows nothing of it
    known(manager, OTHER, OTHER_TASK)
    assert notice(api_client, commit(session_id=OTHER)) is not None


def test_opening_forgets_the_pending_change_of_the_repository(
    api_client: ApiClient, watched: Session, context: ControlContext, clock: FakeClock
) -> None:
    assert notice(api_client, commit(branch="feature/x")) is not None
    api_client.call("draft_pr.opened", {"session_id": SESSION, "repo": "example-org/example-repo", "head": "feature/x"})
    clock.advance(draftpr.LIMIT_SECONDS)
    assert notice(api_client, commit(branch="feature/y")) is not None  # a new first change, not a flag
    assert bodies(context, draftpr.JOURNAL_KIND) == []


def test_a_session_whose_task_is_unknown_is_never_told(
    api_client: ApiClient, manager: sessions.SessionManager, session: Session
) -> None:
    assert notice(api_client, write()) is None
    assert api_client.call("draft_pr.opened", {"session_id": SESSION, "repo": "o/n", "head": "b"}) == {}
    with pytest.raises(ApiSockError) as caught:
        api_client.call("draft_pr.observe", {**write(), "session_id": OTHER})
    assert caught.value.code == "not_found"
    with pytest.raises(ApiSockError) as caught:
        api_client.call("draft_pr.opened", {"session_id": OTHER, "repo": "o/n", "head": "b"})
    assert caught.value.code == "not_found"


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("draft_pr.observe", {}),
        ("draft_pr.observe", {"session_id": SESSION, "kind": ["write"], "path": "a"}),
        ("draft_pr.observe", {"session_id": SESSION, "kind": "read", "path": "a"}),
        ("draft_pr.observe", {"session_id": SESSION, "kind": "write"}),
        ("draft_pr.observe", {"session_id": SESSION, "kind": "write", "path": "a", "repo": "o/n"}),
        ("draft_pr.observe", {"session_id": SESSION, "kind": "write", "path": ""}),
        ("draft_pr.observe", {"session_id": SESSION, "kind": "write", "path": "a" * 4097}),
        ("draft_pr.observe", {"session_id": SESSION, "kind": "commit", "repo": "o/n", "branch": 5}),
        ("draft_pr.opened", {"session_id": SESSION, "repo": "o/n"}),
        ("draft_pr.opened", {"session_id": 5, "repo": "o/n", "head": "b"}),
    ],
)
def test_the_ops_check_their_arguments(api_client: ApiClient, watched: Session, op: str, args: dict[str, Any]) -> None:
    with pytest.raises(ApiSockError) as caught:
        api_client.call(op, args)
    assert caught.value.code == "request_invalid"


# -- the hook addon --------------------------------------------------------------------------------------------------


def body(tool: str, tool_input: Any) -> dict[str, Any]:
    return tool_body("PostToolUse", tool, tool_input)


def test_the_addon_reads_file_tools_and_commit_requests_only() -> None:
    assert addon.ADDON.events == frozenset({"PostToolUse"})
    for tool in ("Write", "Edit", "MultiEdit"):
        assert addon.change(body(tool, {"file_path": CODE})) == {"kind": "write", "path": CODE}
    assert addon.change(body("NotebookEdit", {"notebook_path": "a.ipynb"})) == {"kind": "write", "path": "a.ipynb"}
    request = {"type": "github.push", "params": {"repo": "o/n", "branch": "b", "commit_sha": "0" * 40}}
    assert addon.change(body(addon.REQUEST_TOOL, request)) == {"kind": "commit", "repo": "o/n", "branch": "b"}
    for tool, tool_input in (
        ("Read", {"file_path": CODE}),
        ("Grep", {"pattern": "x"}),
        ("Write", "not an object"),
        ("Write", {"file_path": ""}),
        ("Write", {"file_path": "a\x00b"}),
        ("Write", {"file_path": "a" * 4097}),
        ("Edit", {"path": CODE}),
        (addon.REQUEST_TOOL, {"type": "github.checkout", "params": {"repo": "o/n", "ref": "main"}}),
        (addon.REQUEST_TOOL, {"type": "github.commit", "params": "x"}),
        (addon.REQUEST_TOOL, {"type": "github.commit", "params": {"repo": "o/n"}}),
        (addon.REQUEST_TOOL, {"type": "github.commit", "params": {"repo": 5, "branch": "b"}}),
        ("mcp__platform__get_task", {"type": "github.commit", "params": {"repo": "o/n", "branch": "b"}}),
    ):
        assert addon.change(body(tool, tool_input)) is None, (tool, tool_input)


def test_the_addon_handles_only_decorated_calls_with_a_body() -> None:
    class Unused:
        def call(self, *_args: object) -> None:
            raise AssertionError("no op")

    unused = SimpleNamespace(control=Unused())
    written = body("Write", {"file_path": CODE})
    undecorated = HookCall(event="PostToolUse", session_id="s", body=written, decision="none", decorate=False)
    unreadable = HookCall(event="PostToolUse", session_id="s", body=None, decision="none", decorate=True)
    reading = HookCall(
        event="PostToolUse", session_id="s", body=body("Read", {"file_path": CODE}), decision="none", decorate=True
    )
    for call in (undecorated, unreadable, reading):
        assert addon.handle(unused, call) is None  # type: ignore[arg-type]

    class Odd:
        def call(self, *_args: object) -> dict[str, Any]:
            return {"notice": 5}

    decorated = HookCall(event="PostToolUse", session_id="s", body=written, decision="none", decorate=True)
    assert addon.handle(SimpleNamespace(control=Odd()), decorated) is None  # type: ignore[arg-type]


def context_of(answer: dict[str, Any]) -> str | None:
    found = answer.get("hookSpecificOutput", {}).get("additionalContext")
    return found if isinstance(found, str) else None


def test_a_write_in_a_checkout_answers_the_instruction_in_the_hook(
    watched: Session, api_port: int, context: ControlContext, schemas: SchemaSet
) -> None:
    # MultiEdit: the file capture of Write/Edit (hook_addons/file_changes.py) needs a real workspace
    hooks = HookClient(api_port)
    research = hooks.post("PostToolUse", body("MultiEdit", {"file_path": f"{WORK}/notes.md", "edits": []})).json()
    assert context_of(research) is None
    answer = hooks.post("PostToolUse", body("MultiEdit", {"file_path": CODE, "edits": []})).json()
    assert context_of(answer) == draftpr.INSTRUCTION.format(repo="example-org/example-repo", minutes=10)
    assert schemas.errors("mcp/hooks/PostToolUse.response.json", answer) == []
    assert context_of(hooks.post("PostToolUse", body("MultiEdit", {"file_path": CODE, "edits": []})).json()) is None
    assert bodies(context, "guest.error") == []
