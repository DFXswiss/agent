"""U-GST-draft-pr (tool side): ``request_operation`` tells the control process about an accepted ``github.commit`` /
``github.push`` and an opened pull request of the session (``request_operation.draft_event``, api.sock op
``draft_pr.event``; contracts/changes/DRAFT-PR.md). A refused, denied or failed answer tells nothing, so a session that
may not write (a review or read-only profile) is never told to open a pull request."""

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
COMMIT = {"repo": "Example-Org/Example-Repo", "branch": "feature/x", "message": "M.", "allow_empty": True}
SHA = "0123456789abcdef0123456789abcdef01234567"
COMMIT_RESULT = {"commit_sha": SHA, "parent_sha": SHA, "tree_sha": SHA, "files_changed": 0}
PUSH = {"repo": "Example-Org/Example-Repo", "branch": "feature/x", "commit_sha": SHA}
PUSH_RESULT = {"branch": "feature/x", "sha": SHA, "url": "https://github.com/example-org/example-repo/tree/feature/x"}


def state(context: ControlContext) -> dict[str, Any]:
    with context.journal.transaction() as db:
        return draftpr._load(db, TASK)


@pytest.fixture
def watched(session: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    # the session's recorded identity (``SessionManager.task_id``) without a session manager of its own
    manager = SimpleNamespace(task_id=lambda _session: TASK)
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


ACCEPTED: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "github.commit": (COMMIT, COMMIT_RESULT),
    "github.push": (PUSH, PUSH_RESULT),
}


@pytest.mark.parametrize("kind", sorted(ACCEPTED))
def test_an_accepted_commit_or_push_is_a_change(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner, kind: str
) -> None:
    params, result = ACCEPTED[kind]
    fake_runner(answering("succeeded", result))
    assert tool_json(mcp.tool("request_operation", {"type": kind, "params": params}))["status"] == "succeeded"
    assert state(context)["repos"] == [REPO]
    assert state(context)["notices"] == {watched.id: draftpr.INSTRUCTION.format(repo=REPO)}
    assert len(bodies(context, draftpr.JOURNAL_KIND)) == 1


def test_a_commit_without_an_answer_in_time_is_a_change(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(request_operation, "WAIT_SECONDS", 0.2)
    fake_runner(lambda kind, body, session_id: None)
    assert tool_json(mcp.tool("request_operation", {"type": "github.commit", "params": COMMIT}))["status"] == "pending"
    assert state(context)["repos"] == [REPO]


def test_refused_answers_and_other_types_tell_nothing(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner
) -> None:
    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        if body["type"] == "task.set_title":
            return ok({"operation_id": body["operation_id"], "status": "succeeded", "result": {}})
        if body["type"] == "github.push":
            return ok({"operation_id": body["operation_id"], "status": "denied", "error": {"code": "rights_denied"}})
        refusal = {"code": "repo_read_only", "message": "No."}
        return ok({"operation_id": body["operation_id"], "status": "failed", "error": refusal})

    fake_runner(answer)
    for kind, params, status in (
        ("github.create_pull_request", PULL, "failed"),
        ("github.commit", COMMIT, "failed"),
        ("github.push", PUSH, "denied"),
        ("task.set_title", {"title": "Notes"}, "succeeded"),
    ):
        assert tool_json(mcp.tool("request_operation", {"type": kind, "params": params}))["status"] == status
    assert state(context) == {"repos": [], "prs": [], "notices": {}}
    assert bodies(context, draftpr.JOURNAL_KIND) == []


def test_a_failing_note_never_breaks_the_answer(capsys: pytest.CaptureFixture[str]) -> None:
    class Broken:
        def call(self, *_args: object) -> Any:
            raise OSError("socket gone")

    call = ToolCall(tool="request_operation", session_id="s", arguments={}, control=Broken(), schemas=None)  # type: ignore[arg-type]
    request_operation.draft_event(call, {"type": "github.commit", "params": COMMIT}, {"status": "succeeded"})
    assert "draft_pr.event failed: OSError" in capsys.readouterr().err
