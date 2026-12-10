"""U-GST-draft-pr (tool side): ``request_operation`` tells the control process about an accepted ``github.commit`` with
a change and an opened pull request of the session (``request_operation.draft_kind``, ``draft_event``, api.sock op
``draft_pr.event``; contracts/changes/DRAFT-PR.md). The signed empty initial commit, a push and a refused, denied or
failed answer tell nothing, so a session that follows the rule, or may not write (a review or read-only profile), is
never told to open a pull request."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import draftpr
from agent_guest.control import ControlContext
from agent_guest.mcp import ToolCall
from agent_guest.mcp_tools import request_operation
from agent_guest.state import Session
from tests.platform.guest.hooks.conftest import bodies
from tests.platform.guest.mcp.conftest import McpClient
from tests.platform.guest.mcp_tools.test_tools import CHILD_ID, Runner, ok, tool_json

TASK = "01a1ee56-5e00-7005-8f1b-340691d99f05"
REPO = "example-org/example-repo"
PULL = {"repo": "Example-Org/Example-Repo", "head": "feature/x", "base": "develop", "title": "T", "draft": True}
PULL_RESULT = {"number": 7, "url": "https://github.com/example-org/example-repo/pull/7", "id": 9007, "draft": True}
COMMIT = {"repo": "Example-Org/Example-Repo", "branch": "feature/x", "message": "M."}
EMPTY = {**COMMIT, "allow_empty": True}
SHA = "0123456789abcdef0123456789abcdef01234567"
COMMIT_RESULT = {"commit_sha": SHA, "parent_sha": SHA, "tree_sha": SHA, "files_changed": 2}
EMPTY_RESULT = {**COMMIT_RESULT, "files_changed": 0}
PUSH = {"repo": "Example-Org/Example-Repo", "branch": "feature/x", "commit_sha": SHA}
PUSH_RESULT = {"branch": "feature/x", "sha": SHA, "url": "https://github.com/example-org/example-repo/tree/feature/x"}
NOTHING: dict[str, Any] = {"repos": [], "prs": [], "journaled": [], "notices": {}}


def state(context: ControlContext) -> dict[str, Any]:
    with context.journal.transaction() as db:
        return draftpr._load(db, TASK)


@pytest.fixture
def watched(session: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    # the session's recorded identity (``SessionManager.task_id``, ``depth``: a main session) without a session manager
    # of its own
    manager = SimpleNamespace(task_id=lambda _session: TASK, depth=lambda _session: 0)
    monkeypatch.setattr(draftpr, "sessions", SimpleNamespace(manager=lambda _context: manager))
    return session


def answering(status: str, result: dict[str, Any]) -> Any:
    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        first = {"duplicate_of": CHILD_ID} if status == "duplicate" else {}
        return ok({"operation_id": body["operation_id"], "status": status, **first, "result": result})

    return answer


@pytest.mark.parametrize("status", ["succeeded", "duplicate"])
def test_an_opened_pull_request_is_known_to_the_task(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner, status: str
) -> None:
    fake_runner(answering(status, PULL_RESULT))
    value = tool_json(mcp.tool("request_operation", {"type": "github.create_pull_request", "params": PULL}))
    assert value["status"] == status
    assert state(context)["prs"] == [REPO]


@pytest.mark.parametrize("status", ["succeeded", "duplicate"])
def test_an_accepted_commit_with_a_change_is_a_change(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner, status: str
) -> None:
    fake_runner(answering(status, COMMIT_RESULT))
    assert tool_json(mcp.tool("request_operation", {"type": "github.commit", "params": COMMIT}))["status"] == status
    assert state(context)["repos"] == [REPO]
    assert state(context)["notices"] == {watched.id: draftpr.INSTRUCTION.format(repo=REPO)}
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1


def test_the_empty_initial_commit_and_its_push_are_no_change(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner
) -> None:
    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        result = PUSH_RESULT if body["type"] == "github.push" else EMPTY_RESULT
        return ok({"operation_id": body["operation_id"], "status": "succeeded", "result": result})

    fake_runner(answer)
    assert tool_json(mcp.tool("request_operation", {"type": "github.commit", "params": EMPTY}))["status"] == "succeeded"
    assert tool_json(mcp.tool("request_operation", {"type": "github.push", "params": PUSH}))["status"] == "succeeded"
    assert state(context) == NOTHING
    assert bodies(context, draftpr.JOURNAL_KIND) == []


PENDING = {"with a change": (COMMIT, [REPO]), "empty": (EMPTY, [])}


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(request_operation, "WAIT_SECONDS", 0.2)


@pytest.mark.usefixtures("watched", "quick")
@pytest.mark.parametrize("case", sorted(PENDING))
def test_a_commit_without_an_answer_in_time_is_a_change_unless_it_is_the_empty_one(
    mcp: McpClient, context: ControlContext, fake_runner: Runner, case: str
) -> None:
    params, told = PENDING[case]
    fake_runner(lambda kind, body, session_id: None)
    assert tool_json(mcp.tool("request_operation", {"type": "github.commit", "params": params}))["status"] == "pending"
    assert state(context)["repos"] == told


def test_refused_answers_and_other_types_tell_nothing(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner
) -> None:
    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        if body["type"] == "task.set_title":
            return ok({"operation_id": body["operation_id"], "status": "succeeded", "result": {}})
        if body["type"] == "github.commit":
            return ok({"operation_id": body["operation_id"], "status": "denied", "error": {"code": "rights_denied"}})
        refusal = {"code": "repo_read_only", "message": "No."}
        return ok({"operation_id": body["operation_id"], "status": "failed", "error": refusal})

    fake_runner(answer)
    for kind, params, status in (
        ("github.create_pull_request", PULL, "failed"),
        ("github.commit", COMMIT, "denied"),
        ("task.set_title", {"title": "Notes"}, "succeeded"),
    ):
        assert tool_json(mcp.tool("request_operation", {"type": kind, "params": params}))["status"] == status
    assert state(context) == NOTHING
    assert bodies(context, draftpr.JOURNAL_KIND) == []


def test_draft_kind_reads_only_a_checked_result() -> None:
    commit = {"type": "github.commit", "params": COMMIT}
    assert request_operation.draft_kind(commit, {"status": "succeeded", "result": COMMIT_RESULT}) == "commit"
    assert request_operation.draft_kind(commit, {"status": "succeeded"}) is None
    assert request_operation.draft_kind(commit, {"status": "rejected", "result": COMMIT_RESULT}) is None


def test_a_failing_note_never_breaks_the_answer(capsys: pytest.CaptureFixture[str]) -> None:
    class Broken:
        def call(self, *_args: object) -> Any:
            raise OSError("socket gone")

    call = ToolCall(tool="request_operation", session_id="s", arguments={}, control=Broken(), schemas=None)  # type: ignore[arg-type]
    done = {"status": "succeeded", "result": COMMIT_RESULT}
    request_operation.draft_event(call, {"type": "github.commit", "params": COMMIT}, done)
    assert "draft_pr.event failed: OSError" in capsys.readouterr().err
