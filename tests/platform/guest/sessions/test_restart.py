"""U-GST-sessions/control: a restarted control process attaches again to its sessions, and an OOM kill is reported as
`oom` (05-runner.md sections 5.1, 6.1, 6.3, 7; 03-api.md section 11; AUD-01 A-05 and B-16, decisions/KOR-02.md).

A restart is simulated by dropping the session manager (its watcher threads end, units and tmux sessions stay) and
building a new one on the same journal; the Linux suite runs the same against real units and tmux.
"""

from __future__ import annotations

import dataclasses
import json
import stat
import subprocess
import time
import types
from pathlib import Path
from typing import Any

import pytest

from agent_guest import control, delivery, registry, sessions, tmux
from agent_guest.control import ControlContext, ControlService
from agent_guest.control_routes import capture as capture_routes
from agent_guest.control_routes import prompts as prompt_routes
from agent_guest.control_routes import sessions as session_routes
from tests.platform.guest.sessions.conftest import (
    LIMITS,
    PARENT,
    PROMPT_ID,
    SESSION,
    FakeSystem,
    TmuxRunner,
    request,
)

LONG_PROMPT = 100 * 1024 + 1
"""Longer than any command line would take (every initial prompt waits for the TUI anyway, HOT-09)."""

UNIT = f"agent-session-{SESSION}"


def records(context: ControlContext) -> list[dict[str, Any]]:
    found, _ = context.journal.read(after=0, limit=1000)
    return [record["body"] for record in found if record["kind"] == "session.state"]


def states(context: ControlContext) -> list[str]:
    return [body["state"] for body in records(context)]


def failure(context: ControlContext) -> str | None:
    """The reason of the session's ``failed`` record (an undelivered initial prompt is refused after it, HOT-09)."""
    found = [record for record in records(context) if record["state"] == "failed"]
    return str(found[-1]["reason"]) if found else None


def wait_for(predicate: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def restarted(manager: sessions.SessionManager, **changes: Any) -> sessions.SessionManager:
    """The manager of a restarted control process: same journal, files and tmux, nothing in memory."""
    manager.close()
    again = sessions.SessionManager(
        context=manager.context,
        system=changes.get("system", manager.system),
        tmux=manager.tmux,
        driver=manager.driver,
        paths=manager.paths,
        interpreter=manager.interpreter,
        exec_paths=manager.exec_paths,
        monotonic=changes.get("monotonic", manager.monotonic),
        watch_interval=0.01,
        tmux_check=0.05,
    )
    sessions.install(manager.context, again)
    return again


def meta(paths: sessions.Paths) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(Path(paths.meta_dir, f"{SESSION}.json").read_text())
    return value


# -- OOM (B-16) -----------------------------------------------------------------------------------------------------


def test_an_agent_killed_by_the_oom_killer_fails_with_oom(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    manager.create(request())
    manager.start(SESSION)
    fake_system.oom.add(UNIT)
    clock[0] += 60
    Path(manager._running[SESSION].status_file).write_text("137\n")
    wait_for(lambda: "failed" in states(context))
    assert failure(context) == "oom"
    assert fake_system.oom_checked == [(UNIT, context.journal.clock.now())]  # systemd's entries since the run began
    wait_for(lambda: UNIT in fake_system.stopped)


def test_an_agent_killed_for_a_shortage_of_the_whole_vm_fails_as_exited(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The session stayed below its own limit: the kill is the platform's, so the hub starts it again (`agent_exited`
    is one of its recovery causes, `oom` is not)."""
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    manager.create(request())
    manager.start(SESSION)
    fake_system.oom.add(UNIT)
    fake_system.vm_short.add(UNIT)
    clock[0] += 60
    Path(manager._running[SESSION].status_file).write_text("137\n")
    wait_for(lambda: "failed" in states(context))
    assert failure(context) == "agent_exited"
    assert f"session {SESSION} ended by the VM's out-of-memory killer" in capsys.readouterr().err


def test_a_shortage_of_the_vm_right_after_the_start_is_no_start_failure(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    """Within `START_WINDOW_SECONDS` too: `agent_start_failed` would mark a restored checkpoint as the cause."""
    manager.create(request())
    manager.start(SESSION)
    fake_system.oom.add(UNIT)
    fake_system.vm_short.add(UNIT)
    Path(manager._running[SESSION].status_file).write_text("137\n")
    wait_for(lambda: "failed" in states(context))
    assert failure(context) == "agent_exited"


def test_a_launcher_failure_stays_sandbox_failed_even_after_an_oom_kill(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    manager.create(request())
    manager.start(SESSION)
    fake_system.oom.add(UNIT)
    Path(manager._running[SESSION].status_file).write_text("126\n")
    wait_for(lambda: "failed" in states(context))
    assert failure(context) == "sandbox_failed"


# -- how the agent ended (task 01a29fc0, 2026-12-22) --------------------------------------------------------------


def failed_record(context: ControlContext) -> dict[str, Any]:
    return [record for record in records(context) if record["state"] == "failed"][-1]


def test_an_agent_ended_by_the_units_runtime_limit_says_so_in_its_failure(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    """Four main sessions of 2026-12-22 failed `agent_exited` after 8 h with nothing to tell why: the failure now
    carries the exit status, the run's length and systemd's own account of the unit's end."""
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    manager.create(request())
    manager.start(SESSION)
    fake_system.ends[UNIT] = {"runtime_limit": True, "main_exit": "killed 15/TERM", "unit_result": "timeout"}
    clock[0] += 28800
    Path(manager._running[SESSION].status_file).write_text("143\n")
    wait_for(lambda: "failed" in states(context))
    found = failed_record(context)
    assert found["reason"] == "agent_exited"
    assert found["details"] == {
        "exit_status": 143,
        "run_seconds": 28800,
        "runtime_limit": True,
        "main_exit": "killed 15/TERM",
        "unit_result": "timeout",
    }
    assert fake_system.end_checked == [(UNIT, context.journal.clock.now())]  # systemd's entries since the run began


def test_a_pane_that_vanished_without_a_status_is_recorded_as_such(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem, tmux_runner: TmuxRunner
) -> None:
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    manager.create(request())
    manager.start(SESSION)
    tmux_runner.codes.update({"list-sessions": 1, "has-session": 1})  # tmux knows the pane no more
    clock[0] += 60  # after the pane's end: the next look finds it gone
    wait_for(lambda: "failed" in states(context))
    assert failed_record(context)["details"] == {"exit_status": -1, "run_seconds": 60}


def test_a_stopped_agent_asks_systemd_nothing(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    manager.create(request())
    manager.start(SESSION)
    status_file = manager._running[SESSION].status_file
    fake_system.ends[UNIT] = {"runtime_limit": True}
    manager.stop(SESSION)
    Path(status_file).write_text("143\n")  # the stopped run ends: the watcher sees it and reports nothing
    wait_for(lambda: SESSION not in manager._running)
    assert "failed" not in states(context)
    assert fake_system.end_checked == []


# -- the unit's runtime limit of a resting main session (task 01a29fc0) -------------------------------------------

AT_LIMIT: dict[str, str | bool] = {"runtime_limit": True, "main_exit": "killed 15/TERM", "unit_result": "timeout"}
ORDERED = {**LIMITS, "rest_at_limit": True}
"""The limits of a main session's start with the hub's order `rest_at_limit` (`agent_runner.sessions.lifetime`)."""


def in_state(context: ControlContext, state: str) -> None:
    """The guest's record of the session moves to `state` (as its hooks move it between turns)."""
    found = context.state.session(SESSION)
    assert found is not None
    with context.journal.transaction() as db:
        context.state.save_session(dataclasses.replace(found, state=state), db)


def ended_at_limit(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    *,
    state: str,
    ends: dict[str, str | bool] | None = None,
    **changes: Any,
) -> None:
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    manager.create(request(**changes))
    manager.start(SESSION)
    in_state(context, state)
    fake_system.ends[UNIT] = dict(AT_LIMIT if ends is None else ends)
    clock[0] += 28800
    Path(manager._running[SESSION].status_file).write_text("143\n")
    wait_for(lambda: SESSION not in manager._running and UNIT in fake_system.stopped)


def test_a_resting_main_session_rests_suspended_at_its_units_runtime_limit(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    tmux_runner: TmuxRunner,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The four sessions of 2026-12-22 waited `idle` for their subagents when `RuntimeMaxSec=8h` ended their units:
    nothing of them was lost, so on the hub's order the session rests `suspended` as after the idle suspend - no
    failure that stops its subagents and deletes its task's work VM - and its next wake resumes it in a new unit."""
    ended_at_limit(manager, context, fake_system, state="idle", limits=ORDERED)
    assert states(context)[-1] == "suspended"
    assert failure(context) is None
    resting = context.state.session(SESSION)
    assert resting is not None
    assert resting.state == "suspended"
    assert "kill-session" in tmux_runner.subcommands()  # what is left of the pane goes
    assert "rests at its unit's runtime limit" in capsys.readouterr().err


def test_a_turn_the_runtime_limit_ends_still_fails(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    """Within a turn the agent's work ended: `agent_exited`, whose turn the hub repeats."""
    ended_at_limit(manager, context, fake_system, state="working", limits=ORDERED)
    assert failure(context) == "agent_exited"
    assert failed_record(context)["details"]["runtime_limit"] is True


def test_without_the_hubs_order_a_resting_session_still_fails(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    """The guest decides nothing itself (CONTRIBUTING, ADR-820): a start without `rest_at_limit` - a subagent, an older
    runner - fails `agent_exited` as before."""
    ended_at_limit(manager, context, fake_system, state="idle")
    assert failure(context) == "agent_exited"


def test_the_order_is_refused_for_a_subagent(manager: sessions.SessionManager) -> None:
    with pytest.raises(sessions.SessionError) as refused:
        manager.create(request(depth=1, parent_session_id=PARENT, limits=ORDERED))
    assert refused.value.code == "request_invalid"


def test_a_resting_agent_that_ended_otherwise_still_fails(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    ended_at_limit(manager, context, fake_system, state="idle", ends={"main_exit": "exited 1/FAILURE"}, limits=ORDERED)
    assert failure(context) == "agent_exited"


def test_only_systemds_runtime_limit_with_the_order_rests() -> None:
    assert sessions.rests_at_limit({"runtime_limit": True}, True)
    assert not sessions.rests_at_limit({"runtime_limit": True}, False)
    assert not sessions.rests_at_limit({"runtime_limit": "true"}, True)
    assert not sessions.rests_at_limit({"unit_result": "timeout"}, True)
    assert sessions.rest_ordered(ORDERED)
    assert not sessions.rest_ordered(LIMITS)


def test_linux_system_reads_only_systemds_lines_of_the_unit() -> None:
    lines = "".join(
        f"{line}\n"
        for line in (
            f"{UNIT}.service: Service reached runtime time limit. Stopping.",
            f"{UNIT}.service: Main process exited, code=killed, status=15/TERM",
            f"{UNIT}.service: Failed with result 'timeout'.",
            f"{UNIT}0.service: Failed with result 'oom-kill'.",  # another unit
            f"other {UNIT}.service: Failed with result 'signal'.",  # not at the start of the line
            f"{UNIT}.service: Failed with result 'Timeout; rm -rf'.",  # not systemd's form
            f"{UNIT}.service: Consumed 1h 2min CPU time.",
        )
    )
    reader = Journalctl(lines)
    assert sessions.LinuxSystem(run=reader).unit_end(UNIT, 1700000000.5) == {
        "runtime_limit": True,
        "main_exit": "killed 15/TERM",
        "unit_result": "timeout",
    }
    assert reader.calls == [
        [
            "journalctl",
            "_PID=1",
            f"UNIT={UNIT}.service",
            "--output",
            "cat",
            "--no-pager",
            "--quiet",
            "--since=@1700000000",
        ]
    ]
    exited = f"{UNIT}.service: Main process exited, code=exited, status=1/FAILURE\n"
    assert sessions.LinuxSystem(run=Journalctl(exited)).unit_end(UNIT) == {"main_exit": "exited 1/FAILURE"}
    # a status systemd has no name for is written `n/a` (`unit_log_process_exit`), a real-time signal with `+`
    unnamed = f"{UNIT}.service: Main process exited, code=exited, status=143/n/a\n"
    assert sessions.LinuxSystem(run=Journalctl(unnamed)).unit_end(UNIT) == {"main_exit": "exited 143/n/a"}
    realtime = f"{UNIT}.service: Main process exited, code=killed, status=37/RTMIN+3\n"
    assert sessions.LinuxSystem(run=Journalctl(realtime)).unit_end(UNIT) == {"main_exit": "killed 37/RTMIN+3"}
    for name in ("238/STATE_DIRECTORY", "227/NO_NEW_PRIVILEGES", "243/CONFIGURATION_DIRECTORY"):  # sandbox steps
        step = f"{UNIT}.service: Main process exited, code=exited, status={name}\n"
        assert sessions.LinuxSystem(run=Journalctl(step)).unit_end(UNIT) == {"main_exit": f"exited {name}"}
    assert sessions.LinuxSystem(run=Journalctl(lines, code=1)).unit_end(UNIT) == {}
    assert sessions.LinuxSystem(run=Journalctl(error=OSError("no journalctl"))).unit_end(UNIT) == {}
    timeout = subprocess.TimeoutExpired(["journalctl"], 10)
    assert sessions.LinuxSystem(run=Journalctl(error=timeout)).unit_end(UNIT) == {}


class Journalctl:
    def __init__(self, stdout: str = "", code: int = 0, error: BaseException | None = None) -> None:
        self.stdout, self.code, self.error = stdout, code, error
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        assert kwargs["env"] == sessions.SYSTEM_ENV
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(argv, self.code, self.stdout, "")


def test_linux_system_reads_oom_kills_from_the_cgroup_or_the_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "CGROUP_ROOT", str(tmp_path))
    events = tmp_path / "system.slice" / f"{UNIT}.service" / "memory.events"
    events.parent.mkdir(parents=True)
    events.write_text("low 0\nhigh 0\nmax 3\noom 1\noom_kill 1\n")
    quiet = Journalctl()
    assert sessions.LinuxSystem(run=quiet).oom_killed(UNIT)
    assert quiet.calls == []
    events.write_text("oom_kill 0\nbroken\noom_kill x\n")
    assert not sessions.LinuxSystem(run=quiet).oom_killed(UNIT)
    assert quiet.calls[-1] == [
        "journalctl",
        "_PID=1",
        f"UNIT={UNIT}.service",
        "--output",
        "cat",
        "--no-pager",
        "--quiet",
    ]
    assert not sessions.LinuxSystem(run=quiet).oom_killed(UNIT, 1700000000.5)
    assert quiet.calls[-1][-1] == "--since=@1700000000"
    events.unlink()  # the unit was collected: its result is in the journal
    result = f"{UNIT}.service: Failed with result 'oom-kill'.\n"
    assert sessions.LinuxSystem(run=Journalctl(result)).oom_killed(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(result, code=1)).oom_killed(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(error=OSError("no journalctl"))).oom_killed(UNIT)
    timeout = subprocess.TimeoutExpired(["journalctl"], 10)
    assert not sessions.LinuxSystem(run=Journalctl(error=timeout)).oom_killed(UNIT)
    events.parent.joinpath("memory.events").write_bytes(b"\xff")
    assert not sessions.LinuxSystem(run=Journalctl()).oom_killed(UNIT)


def test_linux_system_tells_a_shortage_of_the_vm_from_the_units_own_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "CGROUP_ROOT", str(tmp_path))
    events = tmp_path / "system.slice" / f"{UNIT}.service" / "memory.events"
    events.parent.mkdir(parents=True)
    quiet = Journalctl()
    events.write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 1\noom_group_kill 0\n")
    assert sessions.LinuxSystem(run=quiet).vm_out_of_memory(UNIT)  # killed without reaching its own limit
    events.write_text("max 3\noom 1\noom_kill 1\nbroken\n")
    assert not sessions.LinuxSystem(run=quiet).vm_out_of_memory(UNIT)  # its own MemoryMax
    assert quiet.calls == []
    events.unlink()  # the unit was collected: the kernel's message of the kill decides
    assert not sessions.LinuxSystem(run=quiet).vm_out_of_memory(UNIT, 1700000000.5)
    assert quiet.calls[-1] == [
        "journalctl",
        "_TRANSPORT=kernel",
        "--grep",
        "oom-kill:",
        "--output",
        "cat",
        "--no-pager",
        "--quiet",
        "--since=@1700000000",
    ]
    vm = (
        "oom-kill:constraint=CONSTRAINT_NONE,nodemask=(null),cpuset=/,mems_allowed=0,global_oom,"
        f"task_memcg=/system.slice/{UNIT}.service,task=claude,pid=4242,uid=20001\n"
    )
    own = (
        "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=/,mems_allowed=0,"
        f"oom_memcg=/system.slice/{UNIT}.service,task_memcg=/system.slice/{UNIT}.service,task=claude,pid=4242,uid=20001\n"
    )
    other = vm.replace(UNIT, f"{UNIT}0")
    forged = own.replace("task=claude", "task=,global_oom,")  # a process may name itself; the name comes last
    assert sessions.LinuxSystem(run=Journalctl(vm)).vm_out_of_memory(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(own)).vm_out_of_memory(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(forged)).vm_out_of_memory(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(vm + own)).vm_out_of_memory(UNIT)  # the newest kill decides
    assert sessions.LinuxSystem(run=Journalctl(own + other + vm)).vm_out_of_memory(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(other)).vm_out_of_memory(UNIT)  # another session's kill
    assert not sessions.LinuxSystem(run=Journalctl(vm.replace("oom-kill:", "note:"))).vm_out_of_memory(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(vm, code=1)).vm_out_of_memory(UNIT)
    assert not sessions.LinuxSystem(run=Journalctl(error=OSError("no journalctl"))).vm_out_of_memory(UNIT)
    timeout = subprocess.TimeoutExpired(["journalctl"], 10)
    assert not sessions.LinuxSystem(run=Journalctl(error=timeout)).vm_out_of_memory(UNIT)
    events.write_bytes(b"\xff")
    assert sessions.LinuxSystem(run=Journalctl(vm)).vm_out_of_memory(UNIT)


# -- re-attachment (A-05) -------------------------------------------------------------------------------------------


def test_the_run_is_remembered_without_the_prompt(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    text = "y" * LONG_PROMPT
    manager.create(request(initial_prompt={"prompt_id": PROMPT_ID, "text": text}))
    manager.start(SESSION)
    run = meta(session_paths)["run"]
    assert run["status_file"] == manager._running[SESSION].status_file
    assert run["deferred_prompt_id"] == PROMPT_ID
    assert isinstance(run["started_at"], float)
    assert "yyyy" not in json.dumps(meta(session_paths))


def test_a_restarted_manager_watches_the_running_agent_again(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    clock = [100.0]
    manager.monotonic = lambda: clock[0]
    text = "y" * LONG_PROMPT
    manager.create(request(initial_prompt={"prompt_id": PROMPT_ID, "text": text}))
    manager.start(SESSION)
    status_file = manager._running[SESSION].status_file
    again = restarted(manager)
    context.journal.clock.advance(60)  # type: ignore[attr-defined]  # the control process was down for a minute
    assert SESSION not in again._deferred  # nothing in memory yet
    assert again.reattach() == {SESSION: "watched"}
    assert again._running[SESSION].status_file == status_file
    assert again._deferred[SESSION] == (PROMPT_ID, text)  # restored from its root-only file
    assert again.reattach() == {}  # watched already
    Path(status_file).write_text("0\n")
    wait_for(lambda: "failed" in states(context))
    assert failure(context) == "agent_exited"  # the run started 60 s before its end


@pytest.mark.parametrize("state", ["prompt_delivering", "working", "idle"])
def test_a_running_session_keeps_its_state_and_its_agent_after_a_restart(
    manager: sessions.SessionManager,
    context: ControlContext,
    fake_system: FakeSystem,
    tmux_runner: TmuxRunner,
    state: str,
) -> None:
    """The first program; `test_codex_session_kinds` has the same for the second one."""
    manager.create(request())
    manager.start(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, state)
    launches = tmux_runner.subcommands().count("new-session")
    again = restarted(manager)
    assert again.reattach() == {SESSION: "watched"}
    assert states(context)[-1] == state
    # the same unit with its runtime limit and the same agent with its prompt: nothing runs longer, again or not at all
    assert fake_system.stopped == []
    assert tmux_runner.subcommands().count("new-session") == launches == 1
    assert "send-keys" not in tmux_runner.subcommands()


def test_without_the_run_the_end_is_seen_when_the_tmux_session_is_gone(
    manager: sessions.SessionManager,
    context: ControlContext,
    session_paths: sessions.Paths,
    tmux_runner: TmuxRunner,
) -> None:
    manager.create(request())
    manager.start(SESSION)
    again = restarted(manager)
    for run in ({}, {"status_file": "/etc/passwd", "started_at": "soon"}, {"status_file": 5, "started_at": 1e12}):
        value = meta(session_paths)
        value["run"] = run
        Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
        again.reattach()
        assert again._running[SESSION].status_file == ""
        again._running.pop(SESSION)
    value = meta(session_paths)
    value["run"] = "broken"
    Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
    again.reattach()
    tmux_runner.codes["has-session"] = 1
    wait_for(lambda: "failed" in states(context))
    assert failure(context) == "agent_start_failed"  # no start time known: counted from now


def test_after_a_vm_restart_an_idle_session_without_its_pane_is_reported_exited(
    manager: sessions.SessionManager, context: ControlContext, tmux_runner: TmuxRunner
) -> None:
    """The report the runner passes on unchanged and the hub judges (2026-12-14, task 01a27503; ADR-076, addendum of
    2026-12-14): the VM of an idle session stopped and started again, so no tmux pane is left; the restarted control
    process still holds the session `idle` (nobody could tell it of the runner's suspend while the VM was down),
    watches it again and reports `failed` / `agent_exited` (one of `agent_runner.sessions.journal.GUEST_FAILURES`)."""
    manager.create(request())
    manager.start(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "idle")  # its turn ended; the agent waits in its pane
    again = restarted(manager)
    context.journal.clock.advance(60)  # type: ignore[attr-defined]  # the VM was down for a minute
    tmux_runner.codes["has-session"] = 1  # a boot leaves no tmux session
    assert again.reattach() == {SESSION: "watched"}
    wait_for(lambda: "failed" in states(context))
    found = states(context)
    assert found[found.index("failed") - 1] == "idle"
    assert failure(context) == "agent_exited"


def test_a_lost_pending_start_fails_and_an_interrupted_stop_is_finished(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    manager.create(request())
    again = restarted(manager)
    assert again.reattach() == {SESSION: "failed"}
    assert records(context)[-1] == {"state": "failed", "reason": "agent_start_failed", "at": records(context)[-1]["at"]}
    assert again.reattach() == {}  # ended sessions are left alone


def test_an_interrupted_stop_is_finished(manager: sessions.SessionManager, context: ControlContext) -> None:
    manager.create(request())
    manager.start(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    manager._transition(session, "stopping")  # the process died during the stop
    again = restarted(manager)
    assert again.reattach() == {SESSION: "stopped"}
    assert states(context)[-2:] == ["stopping", "stopped"]


def interrupted_suspend(manager: sessions.SessionManager, fake_system: FakeSystem) -> None:
    """What a control process leaves that died in ``systemctl stop`` of a suspend (no ``finally`` of it runs): the
    session ``idle``, its unit stopping, the suspend recorded in the meta file."""
    manager.create(request())
    manager.start(SESSION)
    session = manager.context.state.session(SESSION)
    assert session is not None
    manager.context.state.save_session(dataclasses.replace(session, state="idle"))
    original = manager._transition

    def died(session: Any, state: str) -> None:
        raise SystemExit("agent-guest-control killed")

    def stop_unit(name: str) -> None:
        fake_system.stopped.append(name)
        manager._transition = died  # type: ignore[method-assign]  # nothing after this point is written

    fake_system.stop_unit = stop_unit  # type: ignore[method-assign]
    with pytest.raises(SystemExit):
        manager.stop(SESSION, "suspended")
    manager._transition = original  # type: ignore[method-assign]
    fake_system.stop_unit = types.MethodType(FakeSystem.stop_unit, fake_system)  # type: ignore[method-assign]


def test_an_interrupted_suspend_ends_suspended(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem, session_paths: sessions.Paths
) -> None:
    """NA-03 (AUD-02): the session must end ``suspended`` - not watched again and failed ``agent_exited`` - so the next
    follow-up prompt can resume it."""
    interrupted_suspend(manager, fake_system)
    assert meta(session_paths)["suspending"] is True
    again = restarted(manager)
    stops = fake_system.stopped.count(UNIT)
    assert again.reattach() == {SESSION: "suspended"}
    assert states(context)[-1] == "suspended"
    assert "failed" not in states(context)
    assert "suspending" not in meta(session_paths)
    assert fake_system.stopped.count(UNIT) > stops  # the stop was repeated
    assert again.reattach() == {}
    # The session can be resumed like any suspended one.
    again.create(request(resume_claude_session_id="5f0c6a3e-2b1d-4c8e-9a7f-1e2d3c4b5a69"))
    assert states(context)[-1] == "sandbox_ready"


def test_a_finished_suspend_leaves_no_mark(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    manager.create(request())
    manager.start(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(dataclasses.replace(session, state="idle"))
    manager.stop(SESSION, "suspended")
    assert states(context)[-1] == "suspended"
    assert "suspending" not in meta(session_paths)
    # A mark without a running session (a crash after the state was written) is ignored.
    value = meta(session_paths)
    value["suspending"] = True
    Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
    again = restarted(manager)
    assert again.reattach() == {}
    # A resume writes the meta file anew: the stale mark cannot suspend the resumed session after a later restart.
    again.create(request(resume_claude_session_id="5f0c6a3e-2b1d-4c8e-9a7f-1e2d3c4b5a69"))
    again.start(SESSION)
    assert "suspending" not in meta(session_paths)
    assert restarted(again).reattach() == {SESSION: "watched"}


def test_a_suspend_that_cannot_be_recorded_is_logged(
    manager: sessions.SessionManager,
    context: ControlContext,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager.create(request())
    manager.start(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(dataclasses.replace(session, state="idle"))

    write = manager._write_meta

    def refuse(session_id: str, value: dict[str, Any]) -> None:
        if value.get("suspending"):
            raise OSError("disk full")  # the suspend mark; everything else is written
        write(session_id, value)

    monkeypatch.setattr(manager, "_write_meta", refuse)
    manager.stop(SESSION, "suspended")
    assert states(context)[-1] == "suspended"
    assert "suspend of a session not recorded" in capsys.readouterr().err


def test_sessions_the_new_manager_already_handles_are_skipped(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    manager.create(request())
    assert manager.reattach() == {}  # its pending start is known
    manager.start(SESSION)
    assert manager.reattach() == {}  # its agent is watched


def test_a_run_that_cannot_be_recorded_is_logged(
    manager: sessions.SessionManager, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    manager.create(request())

    def refuse(session_id: str, value: dict[str, Any]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(manager, "_write_meta", refuse)
    assert manager.start(SESSION)
    assert "run of a session not recorded" in capsys.readouterr().err


# -- start-up hooks -------------------------------------------------------------------------------------------------


def test_startup_hooks_are_discovered_and_failures_logged(
    monkeypatch: pytest.MonkeyPatch, context: ControlContext, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []
    good = types.ModuleType("agent_guest.control_routes.zz_good")
    good.STARTUP = lambda ctx: calls.append("good")  # type: ignore[attr-defined]
    bad = types.ModuleType("agent_guest.control_routes.zz_bad")

    def fail(ctx: ControlContext) -> None:
        raise RuntimeError("boom")

    bad.STARTUP = fail  # type: ignore[attr-defined]
    plain = types.ModuleType("agent_guest.control_routes.zz_plain")
    monkeypatch.setattr(registry, "modules", lambda package: [bad, plain, good])
    hooks = control.startup_hooks()
    assert [name for name, _ in hooks] == ["agent_guest.control_routes.zz_bad", "agent_guest.control_routes.zz_good"]
    control.run_startup(context, hooks)
    assert calls == ["good"]
    assert "startup hook agent_guest.control_routes.zz_bad failed" in capsys.readouterr().err
    broken = types.ModuleType("agent_guest.control_routes.zz_broken")
    broken.STARTUP = "not callable"  # type: ignore[attr-defined]
    monkeypatch.setattr(registry, "modules", lambda package: [broken])
    with pytest.raises(registry.RegistryError, match="registry_invalid"):
        control.startup_hooks()


def test_the_control_service_runs_the_hooks_when_it_starts(
    monkeypatch: pytest.MonkeyPatch, control: ControlService
) -> None:
    seen: list[ControlContext] = []
    module = types.ModuleType("agent_guest.control_routes.zz_seen")
    module.STARTUP = seen.append  # type: ignore[attr-defined]
    module.ROUTES = []  # type: ignore[attr-defined]
    original = registry.modules
    monkeypatch.setattr(registry, "modules", lambda package: [*original(package), module])
    service = ControlService(control.config, control.clock)
    control.stop()
    try:
        started = service.start()
        assert seen == [started]
    finally:
        service.stop()


def test_the_registered_hooks_attach_sessions_again(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_routes.startup(context)  # nothing to do without sessions
    capture_routes.startup(context)
    prompt_routes.startup(context)
    manager.create(request())
    manager.start(SESSION)
    again = restarted(manager)
    attached: list[str] = []
    ready: list[str] = []

    class Capture:
        def attach_running(self) -> None:
            attached.append("all")

    class Delivery:
        def agent_starting(self, session_id: str) -> None:
            ready.append(session_id)

    monkeypatch.setattr(capture_routes, "capture", lambda ctx: Capture())
    monkeypatch.setattr(delivery, "manager", lambda ctx: Delivery())
    for module in (capture_routes, prompt_routes, session_routes):
        module.startup(context)
    assert (attached, ready) == (["all"], [SESSION])
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(dataclasses.replace(session, state="idle"))
    prompt_routes.startup(context)  # only `agent_starting` sessions wait for their TUI
    assert ready == [SESSION]
    assert SESSION in again._running
    assert {capture_routes.STARTUP, prompt_routes.STARTUP, session_routes.STARTUP} == {
        capture_routes.startup,
        prompt_routes.startup,
        session_routes.startup,
    }
    assert tmux.session_name(SESSION) == f"s-{SESSION}"


def test_a_deferred_prompt_survives_a_restart_until_it_is_handed_out(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    text = "y" * LONG_PROMPT
    manager.create(request(initial_prompt={"prompt_id": PROMPT_ID, "text": text}))
    manager.start(SESSION)
    prompt_file = Path(session_paths.session_dir(SESSION), sessions.DEFERRED_FILE)
    assert stat.S_IMODE(prompt_file.stat().st_mode) == 0o600
    found = delivery.manager(context)
    again = restarted(manager)
    assert SESSION not in again._deferred  # nobody holds it ...
    again.reattach()
    assert again._deferred[SESSION] == (PROMPT_ID, text)  # ... until the restarted manager restored it
    assert again.deferred_prompt(SESSION) == (PROMPT_ID, text)
    assert not prompt_file.exists()  # handed out: the file is gone
    again = restarted(again)
    again._running.clear()
    again.reattach()
    assert SESSION not in again._deferred
    found.close()


def test_a_damaged_or_foreign_prompt_file_is_not_restored(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    text = "y" * LONG_PROMPT
    manager.create(request(initial_prompt={"prompt_id": PROMPT_ID, "text": text}))
    manager.start(SESSION)
    prompt_file = Path(session_paths.session_dir(SESSION), sessions.DEFERRED_FILE)
    for content in ("[]", "{broken", json.dumps({"prompt_id": "other", "text": "x"}), json.dumps({"prompt_id": 1})):
        prompt_file.write_text(content)
        again = restarted(manager)
        again.reattach()
        assert SESSION not in again._deferred
        manager = again


def test_stop_and_cleanup_remove_the_prompt_file(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    text = "y" * LONG_PROMPT
    manager.create(request(initial_prompt={"prompt_id": PROMPT_ID, "text": text}))
    manager.start(SESSION)
    prompt_file = Path(session_paths.session_dir(SESSION), sessions.DEFERRED_FILE)
    manager.stop(SESSION)
    assert not prompt_file.exists()
    prompt_file.write_text("{}")
    value = meta(session_paths)
    value["stopped_at"] = 0
    Path(session_paths.meta_dir, f"{SESSION}.json").write_text(json.dumps(value))
    assert manager.cleanup() == [SESSION]
    assert not prompt_file.exists()
