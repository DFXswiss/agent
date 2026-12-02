"""U-GST-draft-pr (tool side): ``request_operation`` tells the control process about a pull request the task opened
(``request_operation.pull_opened``, api.sock op ``draft_pr.opened``; contracts/changes/DRAFT-PR.md)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import draftpr
from agent_guest.control import ControlContext
from agent_guest.mcp import ToolCall
from agent_guest.mcp_tools import request_operation
from agent_guest.state import Session
from tests.platform.guest.mcp.conftest import McpClient
from tests.platform.guest.mcp_tools.test_tools import CHILD_ID, Runner, ok, tool_json

TASK = "01a1ee56-5e00-7005-8f1b-340691d99f05"
PULL = {"repo": "Example-Org/Example-Repo", "head": "feature/x", "base": "develop", "title": "T", "draft": True}
RESULT = {"number": 7, "url": "https://github.com/example-org/example-repo/pull/7", "id": 9007, "draft": True}


def prs(context: ControlContext) -> list[list[str]]:
    with context.journal.transaction() as db:
        return list(draftpr._load(db, TASK)["prs"])


@pytest.fixture
def watched(session: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    # the session's recorded identity (``SessionManager.task_id``) without a session manager of its own
    manager = SimpleNamespace(task_id=lambda _session: TASK)
    monkeypatch.setattr(draftpr, "sessions", SimpleNamespace(manager=lambda _context: manager))
    return session


@pytest.mark.parametrize("status", ["succeeded", "duplicate"])
def test_an_opened_pull_request_is_known_to_the_task(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner, status: str
) -> None:
    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        first = {"duplicate_of": CHILD_ID} if status == "duplicate" else {}
        return ok({"operation_id": body["operation_id"], "status": status, **first, "result": RESULT})

    fake_runner(answer)
    value = tool_json(mcp.tool("request_operation", {"type": "github.create_pull_request", "params": PULL}))
    assert value["status"] == status
    assert prs(context) == [["example-org/example-repo", "feature/x"]]


def test_a_refused_pull_request_or_another_type_teaches_nothing(
    mcp: McpClient, watched: Session, context: ControlContext, fake_runner: Runner
) -> None:
    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        if body["type"] == "task.set_title":
            return ok({"operation_id": body["operation_id"], "status": "succeeded", "result": {}})
        refusal = {"code": "repo_read_only", "message": "No."}
        return ok({"operation_id": body["operation_id"], "status": "failed", "error": refusal})

    fake_runner(answer)
    value = tool_json(mcp.tool("request_operation", {"type": "github.create_pull_request", "params": PULL}))
    assert value["status"] == "failed"
    value = tool_json(mcp.tool("request_operation", {"type": "task.set_title", "params": {"title": "Notes"}}))
    assert value["status"] == "succeeded"
    assert prs(context) == []


def test_a_failing_note_never_breaks_the_answer(capsys: pytest.CaptureFixture[str]) -> None:
    class Broken:
        def call(self, *_args: object) -> Any:
            raise OSError("socket gone")

    call = ToolCall(tool="request_operation", session_id="s", arguments={}, control=Broken(), schemas=None)  # type: ignore[arg-type]
    request_operation.pull_opened(call, {"type": "github.create_pull_request", "params": PULL}, {"status": "succeeded"})
    assert "draft_pr.opened failed: OSError" in capsys.readouterr().err
