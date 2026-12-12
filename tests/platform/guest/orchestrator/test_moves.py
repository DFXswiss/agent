"""U-GST-orchestrator (ADR-320 section 4): a claimed orchestrator stays across a pause of its session (the control
process starts again while the session is suspended: the tool serves again once the session runs), and moves to
another VM: the runner reads its state (``export``) and puts it into the guest of the new VM (``import_state``), only
for a running main session, never over another running orchestrator, never with a path outside the state directory."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_guest import orchestrator
from agent_guest.control import ControlContext
from agent_guest.orchestrator import LinuxTool, Orchestrator, OrchestratorError, Record, ToolFailed
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.orchestrator.conftest import (
    HANDOVER,
    KEYS_INPUT,
    OTHER_ID,
    PAIRING_ID,
    FakeTool,
    Reloads,
    Ticks,
    add_session,
    set_state,
)

STATE = {"pairing_id": PAIRING_ID, "files": {"state.json": "e30", "keys/agent.key": "a2V5"}}


def code(error: pytest.ExceptionInfo[OrchestratorError]) -> str:
    return error.value.code


def claimed(orch: Orchestrator, context: ControlContext) -> None:
    set_state(context, "idle")
    orch.keys(SESSION_ID, KEYS_INPUT)
    orch.handover(SESSION_ID, HANDOVER)


# -- the pause --------------------------------------------------------------------------------------------------------


def test_a_paused_claimed_orchestrator_is_kept_and_serves_again_once_the_session_runs(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, *, reloads: Reloads, ticks: Ticks, session: Session
) -> None:
    claimed(orch, context)
    set_state(context, "suspended")
    tool.serving = False  # the VM was stopped: its unit is gone
    ticks.on_sleep = lambda: set_state(context, "idle")
    orch.check()
    record = orch.record()
    assert record is not None
    assert record.phase == "claimed"
    assert tool.serving
    assert reloads.calls == [SESSION_ID, SESSION_ID]


def test_the_wait_for_a_paused_session_ends_with_its_end_its_record_or_the_deadline(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    *,
    reloads: Reloads,
    ticks: Ticks,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claimed(orch, context)
    record = orch.record()
    assert record is not None
    set_state(context, "resuming")
    tool.serving = False
    # the session stops while paused: nothing serves
    ticks.on_sleep = lambda: set_state(context, "stopped")
    orch._serve_when_running(record)
    assert not tool.serving
    # another record: nothing serves
    set_state(context, "suspended")
    orch._serve_when_running(Record(SESSION_ID, "claimed", {"pairing_id": "other"}))
    assert not tool.serving
    # the deadline passes
    ticks.on_sleep = None
    monkeypatch.setattr(orchestrator, "RELOAD_MAX_SECONDS", 3.0)
    orch._serve_when_running(record)
    assert not tool.serving
    # the server does not start
    set_state(context, "working")
    tool.fail["serve"] = "serve_failed"
    orch._serve_when_running(record)
    assert not tool.serving
    assert reloads.calls == [SESSION_ID]


def test_a_paused_orchestrator_that_never_claimed_ends_at_the_start(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, session: Session
) -> None:
    set_state(context, "idle")
    orch.keys(SESSION_ID, KEYS_INPUT)
    set_state(context, "suspended")
    orch.check()
    assert orch.record() is None
    assert tool.stops == 1


# -- export and import ------------------------------------------------------------------------------------------------


def test_the_claimed_state_is_exported_for_the_runner(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, session: Session
) -> None:
    with pytest.raises(OrchestratorError) as error:
        orch.export(SESSION_ID)
    assert code(error) == "state_conflict"
    set_state(context, "idle")
    orch.keys(SESSION_ID, KEYS_INPUT)
    with pytest.raises(OrchestratorError) as error:
        orch.export(SESSION_ID)  # not claimed yet
    assert code(error) == "state_conflict"
    orch.handover(SESSION_ID, HANDOVER)
    with pytest.raises(OrchestratorError) as error:
        orch.export(OTHER_ID)
    assert code(error) == "state_conflict"
    assert orch.export(SESSION_ID) == {"pairing_id": PAIRING_ID, "files": {"state.json": "e30"}}
    tool.fail["export"] = "state_too_large"
    with pytest.raises(OrchestratorError) as error:
        orch.export(SESSION_ID)
    assert code(error) == "unavailable"


def test_the_state_is_imported_into_a_running_main_session_of_the_new_vm(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, reloads: Reloads, session: Session
) -> None:
    set_state(context, "idle")
    orch.import_state(SESSION_ID, STATE)
    record = orch.record()
    assert record is not None
    assert (record.session_id, record.phase, record.pairing_id) == (SESSION_ID, "claimed", PAIRING_ID)
    assert tool.files == STATE["files"]
    assert tool.serving
    assert reloads.calls == [SESSION_ID]
    # the same orchestrator again: unchanged
    tool.files = {}
    orch.import_state(SESSION_ID, STATE)
    assert tool.files == {}
    assert orch.mcp_socket(SESSION_ID) == str(context.config.orch_mcp_socket)


def test_the_moved_orchestrator_serves_its_tools_and_takes_telegram_again(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, reloads: Reloads, session: Session
) -> None:
    """ADR-320 section 4 (2026-12-12): on the new VM, before the hub-ordered restore, the session has no orchestrator -
    no MCP socket (only its read tools) and a Telegram text is refused; after the import the tool's MCP server serves,
    the session's agent is reloaded with it (the write tools are back) and a Telegram text becomes a prompt again."""
    task = "0193000a-0000-7000-8000-00000000000e"
    answer = {"event_id": "0193000a-0000-7000-8000-0000000000e1", "scope_seq": 3, "session_id": SESSION_ID}
    orch.task = {SESSION_ID: task}.get
    tool.answers["telegram-prompt --session"] = {"ok": True, **answer}
    set_state(context, "idle")
    with pytest.raises(OrchestratorError) as before:
        orch.mcp_socket(SESSION_ID)
    assert code(before) == "not_found"
    with pytest.raises(OrchestratorError) as refused:
        orch.telegram(SESSION_ID, "hello", "0193000a-0000-7000-8000-0000000000a1")
    assert code(refused) == "not_found"
    orch.import_state(SESSION_ID, STATE)
    assert tool.serving
    assert reloads.calls == [SESSION_ID]
    assert orch.mcp_socket(SESSION_ID) == str(context.config.orch_mcp_socket)
    assert orch.telegram(SESSION_ID, "hello", "0193000a-0000-7000-8000-0000000000a1") == answer
    assert tool.inputs[-1]["task_id"] == task


def test_an_import_only_where_it_fits(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    depths: dict[str, int | None],
    session: Session,
) -> None:
    refused: list[Any] = [{"../key": "a"}, {"/etc/key": "a"}, {"a//b": "a"}, {"a": 1}, []]
    for files in refused:
        with pytest.raises(OrchestratorError) as error:
            orch.import_state(SESSION_ID, {"pairing_id": PAIRING_ID, "files": files})
        assert code(error) == "request_invalid"
    with pytest.raises(OrchestratorError) as error:
        orch.import_state("01a1ee56-5e00-7003-8f1b-000000000000", STATE)
    assert code(error) == "not_found"
    set_state(context, "suspended")
    with pytest.raises(OrchestratorError) as error:
        orch.import_state(SESSION_ID, STATE)
    assert code(error) == "state_conflict"
    set_state(context, "idle")
    depths[SESSION_ID] = 1
    with pytest.raises(OrchestratorError) as error:
        orch.import_state(SESSION_ID, STATE)
    assert code(error) == "state_conflict"
    depths[SESSION_ID] = 0
    # another running orchestrator of this VM stays
    add_session(context, OTHER_ID, "idle")
    orch.import_state(OTHER_ID, STATE)
    with pytest.raises(OrchestratorError) as error:
        orch.import_state(SESSION_ID, STATE)
    assert code(error) == "state_conflict"
    # once its session no longer runs, the import replaces it
    set_state(context, "stopped", OTHER_ID)
    orch.import_state(SESSION_ID, STATE)
    record = orch.record()
    assert record is not None
    assert record.session_id == SESSION_ID
    # a keys phase of the same pairing is replaced by the imported claim
    orch._save(Record(SESSION_ID, "keys", {"pairing_id": PAIRING_ID}))
    orch.import_state(SESSION_ID, STATE)
    assert orch.record() == Record(SESSION_ID, "claimed", {"pairing_id": PAIRING_ID})


def test_a_failing_import_leaves_no_orchestrator(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, session: Session
) -> None:
    set_state(context, "idle")
    for failing in ("import", "serve"):
        tool.fail = {failing: "tool_failed"}
        with pytest.raises(OrchestratorError) as error:
            orch.import_state(SESSION_ID, STATE)
        assert code(error) == "unavailable"
        assert orch.record() is None
        assert not tool.serving


# -- the state directory of the account -------------------------------------------------------------------------------


def test_linux_tool_exports_and_imports_its_state_directory(tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "keys").mkdir(parents=True)
    (state / "keys" / "agent.key").write_bytes(b"key")
    (state / "state.json").write_bytes(b"{}")
    (state / "link").symlink_to(tmp_path / "state" / "state.json")
    owned: list[tuple[str, tuple[int, int]]] = []
    tool = LinuxTool(
        "/a",
        "/b",
        state_dir=str(state),
        run_command=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""),
        owner=lambda name: (4242, 4243),
        chown=lambda path, ids: owned.append((str(path.relative_to(state)), ids)),
    )
    exported = tool.export_state()
    assert exported == {"keys/agent.key": "a2V5", "state.json": "e30"}
    tool.import_state({"keys/agent.key": "bmV3", "state.json": "e30"})
    assert (state / "keys" / "agent.key").read_bytes() == b"new"
    assert not (state / "link").exists()
    assert oct((state / "keys" / "agent.key").stat().st_mode & 0o777) == "0o600"
    assert oct((state / "keys").stat().st_mode & 0o777) == "0o700"
    assert owned == [("keys", (4242, 4243)), ("keys/agent.key", (4242, 4243)), ("state.json", (4242, 4243))]
    assert orchestrator.state_files(tmp_path / "missing") == {}


def test_the_state_directory_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for n in range(3):
        (tmp_path / f"f{n}").write_bytes(b"x" * 10)
    monkeypatch.setattr(orchestrator, "STATE_MAX_FILES", 2)
    with pytest.raises(ToolFailed) as error:
        orchestrator.state_files(tmp_path)
    assert error.value.code == "state_too_large"
    monkeypatch.setattr(orchestrator, "STATE_MAX_FILES", 64)
    monkeypatch.setattr(orchestrator, "STATE_MAX_BYTES", 15)
    with pytest.raises(ToolFailed):
        orchestrator.state_files(tmp_path)


@pytest.mark.parametrize(
    ("name", "safe"),
    [("a", True), ("a/b.c", True), ("", False), ("/a", False), ("a/../b", False), ("./a", False), ("a//b", False)],
)
def test_safe_relative(name: str, safe: bool) -> None:
    assert orchestrator.safe_relative(name) is safe


def test_the_default_account_ids_and_owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import pwd  # noqa: PLC0415

    monkeypatch.setattr(pwd, "getpwnam", lambda name: pwd.struct_passwd((name, "x", 7, 8, "", "/", "/bin/false")))
    assert orchestrator.account_ids("agent-orch") == (7, 8)
    calls: list[Any] = []
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: calls.append((path, uid, gid)))
    tool = LinuxTool("/a", "/b", state_dir=str(tmp_path))
    assert tool.owner("agent-orch") == (7, 8)
    tool.chown(tmp_path, (7, 8))
    assert calls == [(tmp_path, 7, 8)]
    assert orchestrator.b64u_decode(orchestrator.b64u_encode(b"\x00\xff")) == b"\x00\xff"
