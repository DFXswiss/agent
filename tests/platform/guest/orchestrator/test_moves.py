"""U-GST-orchestrator (ADR-320 section 4): a claimed orchestrator stays across a pause of its session (the control
process starts again while the session is suspended: the tool serves again once the session runs), and moves to
another VM: the runner reads its state (``export``) and puts it into the guest of the new VM (``import_state``), only
for a running main session, never over another running orchestrator, never with a path outside the state directory."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import hashlib
import os
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_guest import orchestrator
from agent_guest.control import ControlContext
from agent_guest.journal import JournalError
from agent_guest.orchestrator import LinuxTool, Orchestrator, OrchestratorError, Record, ToolFailed
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN
from tests.platform.guest.orchestrator.conftest import (
    HANDOVER,
    KEYS_INPUT,
    OTHER_ID,
    OTHER_TOKEN,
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


def test_a_wake_without_input_after_a_move_takes_the_import_reload_and_telegram(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    *,
    reloads: Reloads,
    resumed: set[str],
    session: Session,
) -> None:
    """The case of 2026-12-19: the woken session resumed on the new VM and waits in its terminal (``prompt_delivering``;
    the runner reports it ``idle``). Before, the import was ``state_conflict`` (restore_failed, the claim stayed
    missing), so no Telegram text could become the prompt that would have made it run."""
    task = "0193000a-0000-7000-8000-00000000000e"
    answer = {"event_id": "0193000a-0000-7000-8000-0000000000e1", "scope_seq": 3, "session_id": SESSION_ID}
    orch.task = {SESSION_ID: task}.get
    tool.answers["telegram-prompt --session"] = {"ok": True, **answer}
    set_state(context, "prompt_delivering")
    resumed.add(SESSION_ID)
    orch.import_state(SESSION_ID, STATE)
    assert orch.record() == Record(SESSION_ID, "claimed", {"pairing_id": PAIRING_ID})
    assert tool.serving
    assert reloads.calls == [SESSION_ID]  # at once: no turn will end to make it idle
    assert orch.mcp_socket(SESSION_ID) == str(context.config.orch_mcp_socket)
    orch.import_state(SESSION_ID, STATE)  # the same orchestrator again: unchanged
    assert reloads.calls == [SESSION_ID]
    assert orch.telegram(SESSION_ID, "hello", "0193000a-0000-7000-8000-0000000000a1") == answer
    assert tool.calls.count(("telegram-prompt", "--session")) == 1


def test_a_woken_main_session_waiting_resumed_can_be_paired_and_claimed(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    *,
    reloads: Reloads,
    depths: dict[str, int | None],
    resumed: set[str],
    session: Session,
) -> None:
    """A pairing that expired or was not claimed during the pause is drawn again for the woken session (the runner
    reports it ``idle``): keys and handover are taken, and the claimed agent is reloaded at once."""
    set_state(context, "prompt_delivering")
    with pytest.raises(OrchestratorError) as error:
        orch.keys(SESSION_ID, KEYS_INPUT)  # a true start waiting for its first prompt
    assert code(error) == "state_conflict"
    resumed.add(SESSION_ID)
    depths[SESSION_ID] = 1
    with pytest.raises(OrchestratorError) as error:
        orch.keys(SESSION_ID, KEYS_INPUT)  # a subagent
    assert code(error) == "state_conflict"
    depths[SESSION_ID] = 0
    orch.keys(SESSION_ID, KEYS_INPUT)
    resumed.discard(SESSION_ID)
    with pytest.raises(OrchestratorError) as error:
        orch.handover(SESSION_ID, HANDOVER)  # no longer waiting resumed: no claim
    assert code(error) == "state_conflict"
    resumed.add(SESSION_ID)
    orch.handover(SESSION_ID, HANDOVER)
    record = orch.record()
    assert record is not None
    assert record.phase == "claimed"
    assert tool.serving
    assert reloads.calls == [SESSION_ID]


def test_a_session_waiting_in_its_terminal_without_a_resume_takes_nothing(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, session: Session
) -> None:
    """A start or a resume with a prompt of its own is no running session: no import, no Telegram text; the start
    states and a subagent stay refused as before."""
    for starting in ("prompt_delivering", "agent_starting", "sandbox_ready"):
        set_state(context, starting)
        with pytest.raises(OrchestratorError) as error:
            orch.import_state(SESSION_ID, STATE)
        assert code(error) == "state_conflict", starting
    assert orch.record() is None
    assert tool.files == {"state.json": "e30"}


def test_a_moved_session_waiting_for_its_first_prompt_takes_the_import_but_no_pairing(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    *,
    reloads: Reloads,
    depths: dict[str, int | None],
    fresh: set[str],
    session: Session,
) -> None:
    """After a move without a checkpoint the new conversation waits for the first prompt, which the runner holds until
    the import: the import is taken, and from then on the session counts as running (MCP server, Telegram, a restart of
    the control process). Keys are drawn only for a session that ran, and a subagent takes nothing."""
    set_state(context, "prompt_delivering")
    fresh.add(SESSION_ID)
    with pytest.raises(OrchestratorError) as error:
        orch.keys(SESSION_ID, KEYS_INPUT)
    assert code(error) == "state_conflict"
    depths[SESSION_ID] = 1
    with pytest.raises(OrchestratorError) as error:
        orch.import_state(SESSION_ID, STATE)
    assert code(error) == "state_conflict"
    depths[SESSION_ID] = 0
    orch.import_state(SESSION_ID, STATE)
    record = orch.record()
    assert record == Record(SESSION_ID, "claimed", {"pairing_id": PAIRING_ID})
    assert tool.serving
    assert reloads.calls == [SESSION_ID]
    assert orch.mcp_socket(SESSION_ID) == str(context.config.orch_mcp_socket)
    orch.check()
    assert orch.record() == record


def listed_with(context: ControlContext, token: str = SESSION_TOKEN) -> str:
    """The hash of ``token``, which is the session's token now."""
    current = context.state.session(SESSION_ID)
    assert current is not None
    digest = hashlib.sha256(token.encode()).hexdigest()
    context.state.save_session(dataclasses.replace(current, token_sha256=digest))
    return digest


def errors(context: ControlContext) -> list[dict[str, object]]:
    records, _ = context.journal.read(after=0, limit=1000)
    return [record["body"] for record in records if record["kind"] == "guest.error"]


def test_a_prompt_waits_until_the_reloaded_agent_listed_the_imported_tools(
    orch: Orchestrator, context: ControlContext, reloads: Reloads, *, fresh: set[str], session: Session
) -> None:
    """The import answers before the agent runs again with the second server, so the wait starts with the import and
    ends only with a listing of the new run: one of the run before the reload (its token) ends nothing."""
    set_state(context, "prompt_delivering")
    fresh.add(SESSION_ID)
    assert not orch.awaits_tools(SESSION_ID)
    pending: list[Callable[[], None]] = []
    orch.spawn = pending.append
    orch.import_state(SESSION_ID, STATE)
    assert orch.awaits_tools(SESSION_ID)  # before the reload began
    before = listed_with(context)
    pending.pop()()
    assert reloads.calls == [SESSION_ID]
    after = listed_with(context, OTHER_TOKEN)
    orch.tools_listed(SESSION_ID, before)
    orch.tools_listed(OTHER_ID, after)  # an unknown session changes nothing
    assert orch.awaits_tools(SESSION_ID)
    orch.tools_listed(SESSION_ID, after)
    assert not orch.awaits_tools(SESSION_ID)
    assert errors(context) == []


def test_tools_that_are_never_listed_end_the_wait_visibly(
    orch: Orchestrator,
    context: ControlContext,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fresh: set[str],
    ticks: Ticks,
    session: Session,
) -> None:
    """A prompt waits at most the control process's limit for a listing from the reload on, also when the reload never
    succeeds; the end is journaled once."""
    set_state(context, "prompt_delivering")
    fresh.add(SESSION_ID)
    orch.import_state(SESSION_ID, STATE)
    ticks.now += context.config.tools_seconds - 1
    assert orch.awaits_tools(SESSION_ID)
    ticks.now += 1
    assert not orch.awaits_tools(SESSION_ID)
    assert not orch.awaits_tools(SESSION_ID)
    assert errors(context) == [{"code": "tools_unavailable"}]
    # a reload that keeps failing: bound from its first try between turns
    orch._save(None)
    monkeypatch.setattr(orchestrator, "RELOAD_MAX_SECONDS", 60.0)
    orch.reload = lambda _session_id: False
    orch.import_state(SESSION_ID, STATE)
    assert not orch.awaits_tools(SESSION_ID)
    assert errors(context) == [{"code": "tools_unavailable"}] * 2


def test_the_wait_for_the_tools_ends_with_the_orchestrator_and_with_its_session(
    orch: Orchestrator, context: ControlContext, ticks: Ticks, *, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a working session: unbounded while its turn runs, a session that ends meanwhile waits for nothing
    set_state(context, "working")

    def ends() -> None:
        assert orch.awaits_tools(SESSION_ID)
        set_state(context, "stopped")

    ticks.on_sleep = ends
    orch.import_state(SESSION_ID, STATE)
    assert not orch.awaits_tools(SESSION_ID)
    assert errors(context) == []
    # the orchestrator ends: nothing to wait for any more
    ticks.on_sleep = None
    set_state(context, "idle")
    orch._save(None)
    orch.import_state(SESSION_ID, STATE)
    assert orch.awaits_tools(SESSION_ID)
    orch.end_pairing(SESSION_ID, PAIRING_ID)
    assert not orch.awaits_tools(SESSION_ID)
    # a journal that is closed never keeps a prompt from being typed
    orch.import_state(SESSION_ID, STATE)
    ticks.now += context.config.tools_seconds

    def closed(*_args: object) -> None:
        raise JournalError("closed")

    monkeypatch.setattr(context.journal, "append", closed)
    assert not orch.awaits_tools(SESSION_ID)


def test_the_wait_for_the_tools_ends_with_a_reload_that_never_found_a_moment(
    orch: Orchestrator, context: ControlContext, reloads: Reloads, *, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that outlasts the whole wait for a reload: no reload follows, so no later prompt waits for its listing.
    A newer import keeps its own wait."""
    monkeypatch.setattr(orchestrator, "RELOAD_MAX_SECONDS", 3 * orchestrator.RELOAD_POLL_SECONDS)
    set_state(context, "working")
    orch.import_state(SESSION_ID, STATE)
    assert reloads.calls == []
    assert SESSION_ID not in orch._unlisted
    assert not orch.awaits_tools(SESSION_ID)
    assert errors(context) == []
    former = orch.record()
    assert former is not None
    orch._save(None)
    orch.spawn = lambda _target: None
    orch.import_state(SESSION_ID, STATE)
    monkeypatch.setattr(orchestrator, "RELOAD_MAX_SECONDS", 0.0)
    orch._reload_when_idle(dataclasses.replace(former, phase="failed"))  # the wait of an orchestrator replaced since
    assert orch.awaits_tools(SESSION_ID)


def test_a_waiting_resumed_subagent_and_inactive_sessions_stay_refused(
    orch: Orchestrator, context: ControlContext, depths: dict[str, int | None], resumed: set[str], session: Session
) -> None:
    set_state(context, "prompt_delivering")
    resumed.add(SESSION_ID)
    depths[SESSION_ID] = 1
    with pytest.raises(OrchestratorError) as error:
        orch.import_state(SESSION_ID, STATE)
    assert code(error) == "state_conflict"
    depths[SESSION_ID] = 0
    for inactive in ("stopped", "failed"):
        set_state(context, inactive)
        with pytest.raises(OrchestratorError) as error:
            orch.import_state(SESSION_ID, STATE)
        assert code(error) == "not_found"


def test_a_busy_turn_is_never_reloaded_and_another_waiting_orchestrator_is_kept(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    *,
    reloads: Reloads,
    resumed: set[str],
    ticks: Ticks,
    session: Session,
) -> None:
    # a working session takes the import and is reloaded only once its turn ended
    set_state(context, "working")
    ticks.on_sleep = lambda: set_state(context, "idle")
    orch.import_state(SESSION_ID, STATE)
    assert ticks.slept == [orchestrator.RELOAD_POLL_SECONDS]
    assert reloads.calls == [SESSION_ID]
    # the orchestrator of a session that waits resumed in its terminal is running: neither an import nor new keys of
    # another session replace it
    ticks.on_sleep = None
    set_state(context, "prompt_delivering")
    resumed.add(SESSION_ID)
    add_session(context, OTHER_ID, "idle")
    with pytest.raises(OrchestratorError) as error:
        orch.import_state(OTHER_ID, STATE)
    assert code(error) == "state_conflict"
    with pytest.raises(OrchestratorError) as error:
        orch.keys(OTHER_ID, KEYS_INPUT)
    assert code(error) == "state_conflict"
    record = orch.record()
    assert record is not None
    assert record.session_id == SESSION_ID
    # a restart of the control process keeps it as well
    orch.check()
    assert orch.record() == record
    # once it no longer waits resumed (a true start in that state is impossible for a claimed session: no mark), it ends
    resumed.discard(SESSION_ID)
    orch.check()
    assert orch.record() is None


def test_a_paused_orchestrator_serves_again_after_a_wake_without_input_in_the_same_vm(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    *,
    reloads: Reloads,
    ticks: Ticks,
    resumed: set[str],
    session: Session,
) -> None:
    """The VM was stopped and started again with its disk (a pause): the woken session's agent starts again and waits
    resumed in its terminal. Before, the wait for it ended at ``sandbox_ready`` and nothing served the tool again."""
    claimed(orch, context)
    set_state(context, "suspended")
    tool.serving = False
    steps = iter(["sandbox_ready", "agent_starting", "prompt_delivering"])

    def step() -> None:
        found = next(steps, None)
        if found is not None:
            set_state(context, found)
            if found == "prompt_delivering":
                resumed.add(SESSION_ID)

    ticks.on_sleep = step
    orch.check()
    assert tool.serving
    assert reloads.calls == [SESSION_ID, SESSION_ID]
    assert orch.record() is not None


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


def test_an_import_whose_record_is_not_saved_keeps_no_prompt_waiting(
    orch: Orchestrator, context: ControlContext, reloads: Reloads, *, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a record no reload follows and nothing else would end the wait for the tools; the next import works
    as the first one."""
    set_state(context, "idle")

    def closed(_record: Record | None) -> None:
        raise JournalError("closed")

    with monkeypatch.context() as patch:
        patch.setattr(orch, "_save", closed)
        with pytest.raises(JournalError):
            orch.import_state(SESSION_ID, STATE)
    assert orch.record() is None
    assert reloads.calls == []
    assert not orch.awaits_tools(SESSION_ID)
    orch.import_state(SESSION_ID, STATE)
    assert reloads.calls == [SESSION_ID]
    assert orch.awaits_tools(SESSION_ID)


def imported(orch: Orchestrator) -> list[Callable[[], None]]:
    """The state imported with a worker that did not run yet: what ``spawn`` was given."""
    pending: list[Callable[[], None]] = []
    orch.spawn = pending.append
    orch.import_state(SESSION_ID, STATE)
    return pending


@pytest.mark.parametrize("state", ["idle", "working"])
def test_a_reload_worker_that_never_runs_keeps_no_prompt_beyond_the_limit(
    orch: Orchestrator, context: ControlContext, ticks: Ticks, *, session: Session, state: str
) -> None:
    """The wait has its end from the import on, before any worker looked at the session."""
    set_state(context, state)
    imported(orch)
    ticks.now += context.config.tools_seconds - 1
    assert orch.awaits_tools(SESSION_ID)
    ticks.now += 1
    assert not orch.awaits_tools(SESSION_ID)
    assert errors(context) == [{"code": "tools_unavailable"}]


def no_thread(_target: Callable[[], None]) -> None:
    raise RuntimeError("can't start new thread")


def test_a_reload_that_cannot_start_fails_the_import_and_the_next_import_works(
    orch: Orchestrator, context: ControlContext, tool: FakeTool, *, reloads: Reloads, session: Session
) -> None:
    """The claim is taken back, so the runner measures it as missing and the hub orders the restore again."""
    set_state(context, "idle")
    working, orch.spawn = orch.spawn, no_thread
    with pytest.raises(OrchestratorError) as error:
        orch.import_state(SESSION_ID, STATE)
    assert code(error) == "unavailable"
    assert orch.record() is None
    assert not tool.serving
    assert not orch.awaits_tools(SESSION_ID)
    assert orch._reloads == {}
    with pytest.raises(OrchestratorError) as error:
        orch.export(SESSION_ID)
    assert code(error) == "state_conflict"
    orch.spawn = working
    orch.import_state(SESSION_ID, STATE)
    assert reloads.calls == [SESSION_ID]
    assert tool.serving
    assert orch.awaits_tools(SESSION_ID)


def test_a_claim_that_cannot_be_taken_back_is_reloaded_by_the_same_import_again(
    orch: Orchestrator,
    context: ControlContext,
    tool: FakeTool,
    *,
    reloads: Reloads,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No worker and a journal that takes the claim but not its removal: no prompt waits, the tool serves on, and the
    same import again only starts the reload."""
    set_state(context, "idle")
    working, orch.spawn = orch.spawn, no_thread
    real = orch._save

    def kept(record: Record | None) -> None:
        if record is None:
            raise JournalError("closed")
        real(record)

    with monkeypatch.context() as patch:
        patch.setattr(orch, "_save", kept)
        with pytest.raises(JournalError):
            orch.import_state(SESSION_ID, STATE)
    assert orch.record() == Record(SESSION_ID, "claimed", {"pairing_id": PAIRING_ID})
    assert tool.serving
    assert not orch.awaits_tools(SESSION_ID)
    orch.spawn = working
    tool.files = {"state.json": "bmV3"}  # what the tool wrote since: not replaced by the runner's older copy
    orch.import_state(SESSION_ID, STATE)
    assert tool.files == {"state.json": "bmV3"}
    assert reloads.calls == [SESSION_ID]
    assert orch.awaits_tools(SESSION_ID)
    orch.import_state(SESSION_ID, STATE)  # reloaded: unchanged from now on
    assert reloads.calls == [SESSION_ID]


def test_a_worker_whose_journal_read_fails_reloads_once_it_can_be_read_again(
    orch: Orchestrator,
    context: ControlContext,
    ticks: Ticks,
    *,
    reloads: Reloads,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The case of Review 2: the first read of the worker raises. A failing look moves no wait, so a prompt goes out
    after the limit at the latest, and the reload still comes."""
    set_state(context, "idle")
    [worker] = imported(orch)
    real, limit = orch.record, context.config.tools_seconds
    held: list[bool] = []

    def unreadable() -> Record | None:
        raise JournalError("unavailable")

    def look() -> None:
        held.append(orch.awaits_tools(SESSION_ID))
        if len(held) == limit + 1:
            monkeypatch.setattr(orch, "record", real)

    ticks.on_sleep = look
    monkeypatch.setattr(orch, "record", unreadable)
    worker()
    assert held == [True] * (limit - 1) + [False] * 2
    assert errors(context) == [{"code": "tools_unavailable"}]
    assert reloads.calls == [SESSION_ID]
    assert capsys.readouterr().err.count("the orchestrator's reload failed JournalError") == 1
    assert orch._reloads == {}


def test_a_reload_that_keeps_raising_moves_no_wait_and_is_tried_again(
    orch: Orchestrator, context: ControlContext, ticks: Ticks, *, session: Session
) -> None:
    set_state(context, "idle")
    calls: list[float] = []
    ends: list[float] = []

    def raising(_session_id: str) -> bool:
        calls.append(ticks.now)
        if len(calls) <= context.config.tools_seconds + 1:
            raise OSError("no unit")
        return True

    def look() -> None:
        if not ends and not orch.awaits_tools(SESSION_ID):
            ends.append(ticks.now)

    orch.reload = raising
    ticks.on_sleep = look
    orch.import_state(SESSION_ID, STATE)
    assert ends == [context.config.tools_seconds]
    assert len(calls) == context.config.tools_seconds + 2
    assert orch._reloading == set()
    assert errors(context) == [{"code": "tools_unavailable"}]


def test_a_long_turn_keeps_the_wait_while_its_worker_lives_and_no_longer(
    orch: Orchestrator, context: ControlContext, ticks: Ticks, *, reloads: Reloads, session: Session
) -> None:
    """A turn far longer than the limit: at its end a prompt still waits for the reload. The worker that dies during
    the turn leaves a wait that ends, and the same import again starts another one."""
    set_state(context, "working")
    turn = 4 * context.config.tools_seconds

    def step() -> None:
        assert orch.awaits_tools(SESSION_ID)
        if ticks.now >= turn:
            set_state(context, "idle")

    ticks.on_sleep = step
    orch.import_state(SESSION_ID, STATE)
    assert reloads.calls == [SESSION_ID]
    assert orch.awaits_tools(SESSION_ID)
    # the worker dies during the turn
    orch.end_pairing(SESSION_ID, PAIRING_ID)
    set_state(context, "working")
    [worker] = imported(orch)

    def dies() -> None:
        raise SystemExit

    ticks.on_sleep = dies
    with pytest.raises(SystemExit):
        worker()
    set_state(context, "idle")
    assert orch.awaits_tools(SESSION_ID)
    ticks.now += context.config.tools_seconds + orchestrator.RELOAD_POLL_SECONDS
    assert not orch.awaits_tools(SESSION_ID)
    [again] = imported(orch)
    assert orch.awaits_tools(SESSION_ID)
    assert imported(orch) == []  # a worker is on its way
    again()
    assert reloads.calls == [SESSION_ID] * 2


def test_an_import_after_a_reload_that_never_found_a_moment_starts_it_again(
    orch: Orchestrator, context: ControlContext, reloads: Reloads, *, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(orchestrator, "RELOAD_MAX_SECONDS", 3 * orchestrator.RELOAD_POLL_SECONDS)
        set_state(context, "working")
        orch.import_state(SESSION_ID, STATE)
    assert reloads.calls == []
    set_state(context, "idle")
    orch.import_state(SESSION_ID, STATE)
    assert reloads.calls == [SESSION_ID]


# -- the state directory of the account -------------------------------------------------------------------------------


def _opened(descriptor: int) -> str:
    """The path of an opened descriptor (the kernel's name of it)."""
    return os.readlink(f"/proc/self/fd/{descriptor}")


def _fresh_tool(state: Path, owned: list[tuple[str, tuple[int, int]]]) -> LinuxTool:
    """A tool on ``state`` whose hand-overs to the account are recorded by the path relative to ``state``'s parent."""
    return LinuxTool(
        "/a",
        "/b",
        state_dir=str(state),
        run_command=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""),
        owner=lambda name: (4242, 4243),
        chown=lambda descriptor, ids: owned.append((str(Path(_opened(descriptor)).relative_to(state.parent)), ids)),
    )


def test_linux_tool_exports_and_imports_its_state_directory(tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "keys").mkdir(parents=True)
    (state / "keys" / "agent.key").write_bytes(b"key")
    (state / "state.json").write_bytes(b"{}")
    (state / "link").symlink_to(tmp_path / "state" / "state.json")
    owned: list[tuple[str, tuple[int, int]]] = []
    tool = _fresh_tool(state, owned)
    exported = tool.export_state()
    assert exported == {"keys/agent.key": "a2V5", "state.json": "e30"}
    tool.import_state({"keys/agent.key": "bmV3", "state.json": "e30"})
    assert (state / "keys" / "agent.key").read_bytes() == b"new"
    assert not (state / "link").exists()
    assert oct((state / "keys" / "agent.key").stat().st_mode & 0o777) == "0o600"
    assert oct((state / "keys").stat().st_mode & 0o777) == "0o700"
    assert owned == [
        ("state", (4242, 4243)),
        ("state/keys", (4242, 4243)),
        ("state/keys/agent.key", (4242, 4243)),
        ("state/state.json", (4242, 4243)),
    ]
    assert orchestrator.state_files(tmp_path / "missing") == {}


def test_a_fresh_vm_without_the_state_directory_takes_root_level_files(tmp_path: Path) -> None:
    """A fresh guest has the account's directory ``/var/lib/agent-orch`` (tmpfiles.d) but no ``state`` below it (its
    tool never paired there): the import creates it as the account's ``0700`` directory. Before, the first root-level
    file failed (no such directory) and every hub-ordered restore ended ``restore_failed``."""
    home = tmp_path / "agent-orch"
    home.mkdir(mode=0o700)
    state = home / "state"
    owned: list[tuple[str, tuple[int, int]]] = []
    _fresh_tool(state, owned).import_state({"state.json": "e30", "agent.key": "a2V5", "pins/hub.json": "e30"})
    assert stat.S_ISDIR(state.lstat().st_mode)
    assert oct(state.stat().st_mode & 0o777) == "0o700"
    assert (state / "state.json").read_bytes() == b"{}"
    assert (state / "agent.key").read_bytes() == b"key"
    for path in (state / "state.json", state / "agent.key", state / "pins" / "hub.json"):
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert oct((state / "pins").stat().st_mode & 0o777) == "0o700"
    assert owned == [
        ("state", (4242, 4243)),
        ("state/agent.key", (4242, 4243)),
        ("state/pins", (4242, 4243)),
        ("state/pins/hub.json", (4242, 4243)),
        ("state/state.json", (4242, 4243)),
    ]


def test_a_fresh_import_never_creates_the_accounts_home(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _fresh_tool(tmp_path / "missing" / "state", []).import_state({"state.json": "e30"})
    assert not (tmp_path / "missing").exists()


def test_the_state_directory_is_never_followed_through_a_link(tmp_path: Path) -> None:
    """A link where the state directory belongs is removed, never emptied or written through: what it points at
    stays as it is, and the import makes a real directory of the account."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_bytes(b"keep")
    home = tmp_path / "agent-orch"
    home.mkdir()
    state = home / "state"
    state.symlink_to(elsewhere, target_is_directory=True)
    _fresh_tool(state, []).import_state({"state.json": "e30"})
    assert not state.is_symlink()
    assert stat.S_ISDIR(state.lstat().st_mode)
    assert (elsewhere / "keep.txt").read_bytes() == b"keep"
    assert sorted(path.name for path in elsewhere.iterdir()) == ["keep.txt"]
    # a link that dangles is removed the same way
    state_two = home / "state-two"
    state_two.symlink_to(tmp_path / "nowhere")
    _fresh_tool(state_two, []).stop()
    assert not state_two.is_symlink()
    assert not state_two.exists()


def test_a_regular_file_where_the_state_directory_belongs_is_replaced(tmp_path: Path) -> None:
    blocked = tmp_path / "state"
    blocked.write_bytes(b"x")
    _fresh_tool(blocked, []).import_state({"state.json": "e30"})
    assert stat.S_ISDIR(blocked.lstat().st_mode)
    assert (blocked / "state.json").read_bytes() == b"{}"


@pytest.fixture
def elsewhere(tmp_path: Path) -> Path:
    """A directory outside the state with a file of root's that no import may touch."""
    found = tmp_path / "elsewhere"
    found.mkdir()
    (found / "agent.key").write_bytes(b"root's")
    return found


def test_a_link_planted_where_a_folder_belongs_fails_the_import(
    tmp_path: Path, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account owns the state directory and may plant a link after the emptying: nothing is followed."""
    real_mkdir = os.mkdir

    def planted_mkdir(name: Any, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
        if name == "keys":
            os.symlink(elsewhere, name, dir_fd=dir_fd)
            raise FileExistsError(name)
        real_mkdir(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", planted_mkdir)
    with pytest.raises(ToolFailed) as error:
        _fresh_tool(tmp_path / "state", []).import_state({"keys/agent.key": "a2V5"})
    assert error.value.code == "state_invalid"
    assert (elsewhere / "agent.key").read_bytes() == b"root's"


def test_a_state_directory_swapped_after_it_was_opened_keeps_the_writes_inside(
    tmp_path: Path, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swapped = tmp_path / "swapped"
    real_fchmod = os.fchmod

    def swapping_fchmod(descriptor: int, mode: int) -> None:
        real_fchmod(descriptor, mode)
        if swapped.is_dir() and not swapped.is_symlink():
            swapped.rename(tmp_path / "moved")
            swapped.symlink_to(elsewhere, target_is_directory=True)

    monkeypatch.setattr(os, "fchmod", swapping_fchmod)
    _fresh_tool(swapped, []).import_state({"agent.key": "a2V5"})
    assert (elsewhere / "agent.key").read_bytes() == b"root's"
    assert (tmp_path / "moved" / "agent.key").read_bytes() == b"key"


def test_a_link_where_a_file_belongs_is_never_written_through(
    tmp_path: Path, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = os.open

    def planting_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == "agent.key" and dir_fd is not None:
            with contextlib.suppress(FileExistsError):
                os.symlink(elsewhere / "agent.key", path, dir_fd=dir_fd)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", planting_open)
    with pytest.raises(ToolFailed) as refused:
        _fresh_tool(tmp_path / "linked", []).import_state({"agent.key": "a2V5"})
    assert refused.value.code == "state_invalid"  # O_NOFOLLOW refused the link
    assert (elsewhere / "agent.key").read_bytes() == b"root's"


def test_any_other_failure_to_open_a_state_file_is_raised_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = os.open

    def denied_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == "agent.key":
            raise PermissionError(errno.EACCES, "denied")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", denied_open)
    with pytest.raises(PermissionError):
        _fresh_tool(tmp_path / "denied", []).import_state({"agent.key": "a2V5"})


def test_a_hard_link_to_a_file_elsewhere_is_never_truncated(
    tmp_path: Path, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hard = tmp_path / "hard"
    hard.mkdir()
    os.link(elsewhere / "agent.key", hard / "agent.key")
    tool = _fresh_tool(hard, [])
    monkeypatch.setattr(tool, "stop", lambda: None)  # planted after the emptying
    with pytest.raises(ToolFailed) as error:
        tool.import_state({"agent.key": "a2V5"})
    assert error.value.code == "state_invalid"
    assert (elsewhere / "agent.key").read_bytes() == b"root's"


def test_a_failing_hand_over_or_another_kind_of_file_fails_the_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a hand-over that fails closes the opened directory and fails the import
    failing = LinuxTool(
        "/a",
        "/b",
        state_dir=str(tmp_path / "failing"),
        run_command=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""),
        owner=lambda name: (4242, 4243),
        chown=lambda descriptor, ids: (_ for _ in ()).throw(PermissionError("chown")),
    )
    opened = len(os.listdir("/proc/self/fd"))
    with pytest.raises(PermissionError):
        failing.import_state({"agent.key": "a2V5"})
    assert len(os.listdir("/proc/self/fd")) == opened

    # another kind that opens (a pipe with a reader) is never written
    real_fstat = os.fstat
    monkeypatch.setattr(os, "fstat", lambda fd: os.stat_result((stat.S_IFIFO | 0o600, *real_fstat(fd)[1:])))
    with pytest.raises(ToolFailed) as error:
        _fresh_tool(tmp_path / "piped", []).import_state({"state.json": "e30"})
    assert error.value.code == "state_invalid"
    assert (tmp_path / "piped" / "state.json").read_bytes() == b""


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
    monkeypatch.setattr(os, "fchown", lambda descriptor, uid, gid: calls.append((descriptor, uid, gid)))
    tool = LinuxTool("/a", "/b", state_dir=str(tmp_path))
    assert tool.owner("agent-orch") == (7, 8)
    tool.chown(5, (7, 8))
    assert calls == [(5, 7, 8)]  # an opened descriptor, never a path
    assert orchestrator.b64u_decode(orchestrator.b64u_encode(b"\x00\xff")) == b"\x00\xff"
