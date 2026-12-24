"""U-GST-control: ``interrupt``/``suspend`` over the control socket, the end of a turn (Stop hook -> ``idle``) and the
subagent-stop extension point (GST-06).

Real control process, API server and prompt registry; the session manager has a fake operating system and records
tmux calls; the pane is recorded by a small fake.
"""

from __future__ import annotations

import json
import types
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contexts, delivery, moved_target, registry, sessions, tmux
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.control import ControlContext
from agent_guest.control_routes import control, prompts, turns
from agent_guest.driver import ClaudeCodeDriver
from agent_guest.hook_addons import compaction, idle
from agent_guest.hooks import HookCall
from agent_guest.prompts import PromptRegistry
from agent_guest.server import ApiContext
from agent_guest.state import StateError
from agent_hub.movedtarget import rule as hub_rule
from tests.platform.guest.conftest import SESSION_ID, ControlClient, FakeClock, make_session
from tests.platform.guest.hooks.conftest import HookClient, hook_body
from tests.platform.guest.sessions.conftest import FakeSystem, TmuxRunner

CONTROL = f"/v1/sessions/{SESSION_ID}/control"
CLAUDE_ID = "5f0c6a3e-2b1d-4c8e-9a7f-1e2d3c4b5a69"
OTHER_CLAUDE_ID = "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
PROMPT_ID = "01a26250-0000-7000-8000-000000000001"


@dataclass
class KeyPane:
    keys: list[tuple[str, ...]] = field(default_factory=list)
    error: BaseException | None = None

    def send_keys(self, name: str, *keys: str, literal: bool = False) -> None:
        if self.error is not None:
            raise self.error
        self.keys.append(keys)

    def capture(self, name: str) -> str:
        raise AssertionError("not used")

    def paste(self, name: str, text: str) -> None:
        raise AssertionError("not used")


@pytest.fixture
def pane(context: ControlContext) -> KeyPane:
    created = KeyPane()
    delivery.install(context, delivery.Delivery(context, created, sleep=lambda seconds: None))
    return created


@pytest.fixture
def system() -> FakeSystem:
    return FakeSystem()


@pytest.fixture
def tmux_calls() -> TmuxRunner:
    return TmuxRunner()


@pytest.fixture
def manager(
    context: ControlContext, tmp_path: Path, system: FakeSystem, tmux_calls: TmuxRunner
) -> Iterator[sessions.SessionManager]:
    created = sessions.SessionManager(
        context=context,
        system=system,
        tmux=tmux.Tmux(run=tmux_calls, scope=False),
        driver=ClaudeCodeDriver("2.1.330"),
        paths=sessions.Paths(meta_dir=str(tmp_path / "meta")),
    )
    sessions.install(context, created)
    try:
        yield created
    finally:
        created.close()


def put(context: ControlContext, state: str, claude_session_id: str | None = None) -> None:
    context.state.save_session(replace(make_session(state=state), claude_session_id=claude_session_id))


def current(context: ControlContext) -> str:
    session = context.state.session(SESSION_ID)
    assert session is not None
    return session.state


def states(context: ControlContext) -> list[dict[str, Any]]:
    records, _ = context.journal.read(after=0, limit=1000)
    return [
        {key: value for key, value in record["body"].items() if key != "at"}
        for record in records
        if record["kind"] == "session.state"
    ]


def post(client: ControlClient, action: str) -> tuple[int, Any]:
    reply = client.request("POST", CONTROL, {"action": action})
    return reply.status, reply.json()


# ------------------------------------------------------------------------------------------------ end_turn

RULE = delivery.RULE * 5
IDLE_SCREEN = "\n".join(["answer", RULE, f"{delivery.PROMPT_MARK} ", RULE, "  ? for shortcuts"])
BUSY_SCREEN = "\n".join(["* Writing... (12s, Esc to interrupt)", RULE, f"{delivery.PROMPT_MARK} ", RULE])


@dataclass
class ScreenPane(KeyPane):
    screen: str = IDLE_SCREEN
    captures: int = 0

    def capture(self, name: str) -> str:
        self.captures += 1
        if self.error is not None:
            raise self.error
        return self.screen


@pytest.fixture
def screen(context: ControlContext) -> ScreenPane:
    created = ScreenPane()
    delivery.install(context, delivery.Delivery(context, created, sleep=lambda seconds: None))
    return created


HINT_SCREEN = IDLE_SCREEN.replace(f"{delivery.PROMPT_MARK} ", f'{delivery.PROMPT_MARK} Try "refactor parser.py"')


@pytest.mark.parametrize("shown", [IDLE_SCREEN, HINT_SCREEN], ids=["empty-box", "hint-in-box"])
def test_end_turn_ends_a_turn_that_waits_for_input_without_a_key(
    context: ControlContext,
    control_client: ControlClient,
    screen: ScreenPane,
    monkeypatch: pytest.MonkeyPatch,
    shown: str,
) -> None:
    """2026-12-03: a resumed session stood `working` for hours, its agent idle at the input. The runner asks; the
    guest ends the turn only when the session waits for input, and types nothing. A hint the TUI shows in an empty
    box (as in `test_delivery.py`) does not hold the end back."""
    waits: list[float] = []

    def quiet(session: Any, seconds: float) -> bool:
        waits.append(seconds)
        return True

    monkeypatch.setattr(contexts, "waits_for_input", quiet)
    screen.screen = shown
    put(context, "working", CLAUDE_ID)
    assert post(control_client, "end_turn") == (200, {})
    assert current(context) == "idle"
    assert states(context)[-1] == {"state": "idle", "claude_session_id": CLAUDE_ID}
    assert (screen.keys, waits) == ([], [control.END_TURN_QUIET_SECONDS])
    # not working (any more): nothing to end
    assert post(control_client, "end_turn") == (409, {"error": "state_conflict"})


@pytest.mark.parametrize("case", ["written", "busy", "no-input-box", "pane-gone", "ended-meanwhile"])
def test_end_turn_leaves_a_turn_that_still_runs(
    context: ControlContext,
    control_client: ControlClient,
    screen: ScreenPane,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    put(context, "working", CLAUDE_ID)

    def waits(session: Any, seconds: float) -> bool:
        if case == "ended-meanwhile":
            put(context, "idle", CLAUDE_ID)  # the Stop hook came while the runner asked
        return case != "written"

    monkeypatch.setattr(contexts, "waits_for_input", waits)
    screen.screen = {"busy": BUSY_SCREEN, "no-input-box": "answer only"}.get(case, IDLE_SCREEN)
    if case == "pane-gone":
        screen.error = tmux.TmuxError("gone")
    expected = "idle" if case == "ended-meanwhile" else "working"
    assert post(control_client, "end_turn") == (409, {"error": "state_conflict"})
    assert (current(context), screen.keys) == (expected, [])


def test_end_turn_of_a_session_that_is_gone(context: ControlContext, screen: ScreenPane) -> None:
    put(context, "working", CLAUDE_ID)
    calls: list[str] = []
    session = context.state.session(SESSION_ID)

    def vanished(session_id: str) -> Any:
        calls.append(session_id)
        return session if len(calls) == 1 else None

    original = context.state.session
    context.state.session = vanished  # type: ignore[method-assign]
    try:
        with pytest.raises(StateError, match="state_conflict"):
            control.end_turn(context, SESSION_ID)
    finally:
        context.state.session = original  # type: ignore[method-assign]


# ------------------------------------------------------------------------------------------------ interrupt


def test_interrupt_sends_escape_and_ends_a_working_turn(
    context: ControlContext, control_client: ControlClient, pane: KeyPane, clock: FakeClock
) -> None:
    put(context, "working", CLAUDE_ID)
    assert post(control_client, "interrupt") == (200, {})
    assert pane.keys == [("Escape",)]
    assert current(context) == "idle"
    assert states(context) == [{"state": "idle", "claude_session_id": CLAUDE_ID}]
    # A second interrupt right away would open the rewind dialog: answered without a key.
    clock.advance(1.9)
    assert post(control_client, "interrupt") == (200, {})
    assert pane.keys == [("Escape",)]
    clock.advance(0.1)
    assert post(control_client, "interrupt") == (200, {})
    assert pane.keys == [("Escape",), ("Escape",)]
    # Already idle: no second state record.
    assert len(states(context)) == 1


@pytest.mark.parametrize("state", ["agent_starting", "prompt_delivering", "idle"])
def test_interrupt_in_other_live_states_changes_no_state(
    context: ControlContext, control_client: ControlClient, pane: KeyPane, state: str
) -> None:
    put(context, state)
    assert post(control_client, "interrupt") == (200, {})
    assert pane.keys == [("Escape",)]
    assert current(context) == state
    assert states(context) == []


@pytest.mark.parametrize("state", ["sandbox_ready", "suspended", "stopping", "stopped", "failed"])
def test_interrupt_needs_a_running_agent(
    context: ControlContext, control_client: ControlClient, pane: KeyPane, state: str
) -> None:
    put(context, state)
    assert post(control_client, "interrupt") == (409, {"error": "state_conflict"})
    assert pane.keys == []


def test_interrupt_without_a_pane_is_a_state_conflict(
    context: ControlContext, control_client: ControlClient, pane: KeyPane
) -> None:
    put(context, "working")
    pane.error = tmux.TmuxError("no such session")
    assert post(control_client, "interrupt") == (409, {"error": "state_conflict"})
    assert current(context) == "working"


def test_interrupt_of_an_unknown_session(context: ControlContext, control_client: ControlClient) -> None:
    assert post(control_client, "interrupt") == (404, {"error": "not_found"})
    with pytest.raises(StateError, match="not_found"):
        control.interrupt(context, SESSION_ID)


# ------------------------------------------------------------------------------------------------ suspend


@pytest.mark.usefixtures("manager")
def test_suspend_stops_the_unit_and_keeps_the_session(
    context: ControlContext,
    control_client: ControlClient,
    pane: KeyPane,
    system: FakeSystem,
    tmux_calls: TmuxRunner,
) -> None:
    put(context, "idle", CLAUDE_ID)
    assert post(control_client, "suspend") == (200, {})
    assert current(context) == "suspended"
    assert system.stopped == [f"agent-session-{SESSION_ID}"] * 2
    assert tmux_calls.subcommands() == ["kill-session"]
    assert states(context) == [{"state": "suspended"}]
    assert pane.keys == []
    # Repeating it answers {} and changes nothing.
    assert post(control_client, "suspend") == (200, {})
    assert len(states(context)) == 1


@pytest.mark.usefixtures("manager")
def test_suspend_also_from_a_session_waiting_in_its_terminal(
    context: ControlContext, control_client: ControlClient, pane: KeyPane, system: FakeSystem
) -> None:
    """KONZEPT E-56: a session started or woken without a prompt waits in `prompt_delivering`; the runner suspends it
    after the idle time like an idle one."""
    put(context, "prompt_delivering")
    assert post(control_client, "suspend") == (200, {})
    assert current(context) == "suspended"
    assert system.stopped == [f"agent-session-{SESSION_ID}"] * 2
    assert pane.keys == []


@pytest.mark.parametrize("state", ["sandbox_ready", "agent_starting", "working", "stopped"])
def test_suspend_only_from_idle(
    context: ControlContext, control_client: ControlClient, pane: KeyPane, manager: sessions.SessionManager, state: str
) -> None:
    put(context, state)
    assert post(control_client, "suspend") == (409, {"error": "state_conflict"})
    assert current(context) == state


def test_suspend_rechecks_the_state_under_the_pane_lock(
    context: ControlContext, pane: KeyPane, manager: sessions.SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(context, "idle")
    engine = delivery.manager(context)
    lock = engine.pane_lock(SESSION_ID)

    class Racing:
        def __enter__(self) -> None:
            lock.acquire()
            put(context, "working")  # a delivery took the session first

        def __exit__(self, *exc: object) -> None:
            lock.release()

    monkeypatch.setattr(engine, "pane_lock", lambda session_id: Racing())
    with pytest.raises(StateError, match="state_conflict"):
        control.suspend(context, SESSION_ID)
    assert current(context) == "working"


# ------------------------------------------------------------------------------------------------ turn end


def test_turn_ended_makes_a_working_session_idle(
    context: ControlContext, api_client: ApiClient, manager: sessions.SessionManager
) -> None:
    put(context, "working")
    answer = api_client.call(
        "session.turn_ended", {"session_id": SESSION_ID, "claude_session_id": CLAUDE_ID, "failed": False}
    )
    assert answer == {"state": "idle"}
    assert states(context) == [{"state": "idle", "claude_session_id": CLAUDE_ID}]
    session = context.state.session(SESSION_ID)
    assert session is not None
    assert session.claude_session_id == CLAUDE_ID
    # A second Stop (or one after an interrupt) changes nothing.
    answer = api_client.call(
        "session.turn_ended", {"session_id": SESSION_ID, "claude_session_id": OTHER_CLAUDE_ID, "failed": False}
    )
    assert answer == {"state": "idle"}
    assert len(states(context)) == 1


def test_turn_ended_without_a_claude_id_keeps_the_known_one(
    context: ControlContext, api_client: ApiClient, manager: sessions.SessionManager
) -> None:
    put(context, "working", CLAUDE_ID)
    assert api_client.call(
        "session.turn_ended", {"session_id": SESSION_ID, "claude_session_id": None, "failed": False}
    ) == {"state": "idle"}
    assert states(context) == [{"state": "idle", "claude_session_id": CLAUDE_ID}]
    put(context, "working")
    control.mark_idle(context, SESSION_ID, None)
    assert states(context)[-1] == {"state": "idle"}


@pytest.mark.parametrize(
    "args",
    [
        {"session_id": SESSION_ID},
        {"session_id": SESSION_ID, "claude_session_id": None},
        {"session_id": 1, "claude_session_id": None, "failed": False},
        {"session_id": SESSION_ID, "claude_session_id": "not-a-uuid", "failed": False},
        {"session_id": SESSION_ID, "claude_session_id": 7, "failed": False},
        {"session_id": SESSION_ID, "claude_session_id": None, "failed": "no"},
        {"session_id": SESSION_ID, "claude_session_id": None, "failed": False, "extra": 1},
        # FIX-02: an error class only with a failed turn, and only one of the list
        {"session_id": SESSION_ID, "claude_session_id": None, "failed": False, "stop_error": "rate_limit"},
        {"session_id": SESSION_ID, "claude_session_id": None, "failed": True, "stop_error": "weird"},
        {"session_id": SESSION_ID, "claude_session_id": None, "failed": True, "stop_error": 7},
        # ADR-1316 D-5: a final text only with a turn that did not fail, and only as text
        {"session_id": SESSION_ID, "claude_session_id": None, "failed": True, "final_text": "done"},
        {"session_id": SESSION_ID, "claude_session_id": None, "failed": False, "final_text": 7},
    ],
)
def test_turn_ended_refuses_invalid_arguments(context: ControlContext, api_client: ApiClient, args: Any) -> None:
    put(context, "working")
    with pytest.raises(ApiSockError, match="request_invalid"):
        api_client.call("session.turn_ended", args)
    assert current(context) == "working"


def test_turn_ended_of_an_unknown_session(api_client: ApiClient) -> None:
    with pytest.raises(ApiSockError, match="not_found"):
        api_client.call("session.turn_ended", {"session_id": SESSION_ID, "claude_session_id": None, "failed": False})


FAILED_TURN = {
    "session_id": SESSION_ID,
    "claude_session_id": CLAUDE_ID,
    "failed": True,
    "stop_error": "invalid_request",
}


def test_a_failed_turn_ends_idle_and_closes_the_window_the_guest_decides_nothing(
    context: ControlContext, api_client: ApiClient, manager: sessions.SessionManager
) -> None:
    """ADR-064 section 1a, KONZEPT E-71: a too-long turn's `StopFailure` only makes the session `idle` (with its error
    class) and closes a window; the guest never ends the session for it - the hub decides from the facts."""
    put(context, "working")
    api_client.call("turn.compaction", {"session_id": SESSION_ID, "open": True})
    assert api_client.call("session.turn_ended", FAILED_TURN) == {"state": "idle"}
    assert states(context) == [{"state": "idle", "claude_session_id": CLAUDE_ID, "stop_error": "invalid_request"}]
    assert api_client.call("turn.check", {"session_id": SESSION_ID}) == {"confirmed": False, "compaction": False}


def write_meta(manager: sessions.SessionManager, depth: object) -> None:
    identity = {"task_id": "t", "parent_session_id": None, "depth": depth}
    manager._write_meta(SESSION_ID, {"identity": identity, "stopped_at": None})


def fake_module(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    module = types.ModuleType("agent_guest.control_routes.zz_subagents")
    module.SUBAGENT_STOP = value  # type: ignore[attr-defined]
    original = registry.modules
    monkeypatch.setattr(registry, "modules", lambda package: [*original(package), module])


def test_a_subagent_stop_runs_the_completion_hooks(
    context: ControlContext,
    manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[str] = []

    def broken(ctx: ControlContext, session_id: str) -> None:
        raise RuntimeError("bug")

    def record(ctx: ControlContext, session_id: str) -> None:
        seen.append(session_id)

    fake_module(monkeypatch, [broken, record])
    put(context, "working")
    write_meta(manager, 1)
    assert control.turn_ended(context, {"session_id": SESSION_ID, "claude_session_id": None, "failed": False}) == {
        "state": "idle"
    }
    assert seen == [SESSION_ID]
    assert "subagent stop handler failed" in capsys.readouterr().err
    # Only the transition runs them (a repeated Stop does not).
    control.turn_ended(context, {"session_id": SESSION_ID, "claude_session_id": None, "failed": False})
    assert seen == [SESSION_ID]


def test_a_failed_subagent_turn_is_no_completion(
    context: ControlContext, manager: sessions.SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    fake_module(monkeypatch, [lambda ctx, session_id: seen.append(session_id)])
    put(context, "working")
    write_meta(manager, 1)
    answer = control.turn_ended(context, {"session_id": SESSION_ID, "claude_session_id": None, "failed": True})
    assert answer == {"state": "idle"}
    assert seen == []


@pytest.mark.parametrize("depth", [0, None, "1", True])
def test_main_sessions_run_no_completion_hooks(
    context: ControlContext, manager: sessions.SessionManager, monkeypatch: pytest.MonkeyPatch, depth: object
) -> None:
    seen: list[str] = []
    fake_module(monkeypatch, (lambda ctx, session_id: seen.append(session_id),))
    put(context, "working")
    write_meta(manager, depth)
    control.turn_ended(context, {"session_id": SESSION_ID, "claude_session_id": None, "failed": False})
    assert seen == []
    # Without metadata the session counts as a main session as well.
    put(context, "working")
    Path(manager._meta_file(SESSION_ID)).unlink()
    control.turn_ended(context, {"session_id": SESSION_ID, "claude_session_id": None, "failed": False})
    assert seen == []


@pytest.mark.parametrize("value", [{"x": print}, ["not callable"], "text"])
def test_invalid_subagent_stop_registrations_are_refused(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    fake_module(monkeypatch, value)
    with pytest.raises(registry.RegistryError, match="SUBAGENT_STOP"):
        control.subagent_stop_handlers()


def test_no_module_registers_a_subagent_stop_yet() -> None:
    assert control.subagent_stop_handlers() == []


# ------------------------------------------------------------------------------------------------ Stop hook addon


@pytest.fixture
def hooks(api_port: int) -> HookClient:
    return HookClient(api_port)


def test_the_stop_hook_ends_the_turn(
    context: ControlContext, hooks: HookClient, manager: sessions.SessionManager, schemas: Any
) -> None:
    put(context, "working")
    assert hooks.post("Stop", hook_body("Stop", session_id=CLAUDE_ID)).json() == {}
    assert current(context) == "idle"
    records, _ = context.journal.read(after=0, limit=100)
    assert [record["kind"] for record in records] == ["session.hook", "session.state"]
    for record in records:
        assert not schemas.errors(f"guest/journal/{record['kind']}.json", record["body"])
    assert records[1]["body"]["claude_session_id"] == CLAUDE_ID


def test_stop_failure_ends_the_turn_too(
    context: ControlContext, hooks: HookClient, manager: sessions.SessionManager, schemas: Any
) -> None:
    put(context, "working")
    body = hook_body("StopFailure", session_id="not-a-uuid", error="rate_limit")
    assert hooks.post("StopFailure", body).status == 200
    assert current(context) == "idle"
    # FIX-02: the error class goes with the idle state, so the runner can continue the turn
    assert states(context) == [{"state": "idle", "stop_error": "rate_limit"}]
    records, _ = context.journal.read(after=0, limit=100)
    state = [record for record in records if record["kind"] == "session.state"]
    assert not schemas.errors("guest/journal/session.state.json", state[0]["body"])


def test_an_unreadable_stop_body_still_ends_the_turn(
    context: ControlContext, hooks: HookClient, manager: sessions.SessionManager
) -> None:
    put(context, "working")
    assert hooks.post("Stop", raw=b"{not json").json() == {}
    assert states(context) == [{"state": "idle"}]


def test_the_addon_calls_the_control_process(context: ControlContext) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class Control:
        def call(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
            calls.append((op, args))
            return {"state": "idle"}

    api = ApiContext(config=context.config, schemas=context.schemas, control=Control())  # type: ignore[arg-type]
    cases: list[tuple[str, dict[str, Any] | None]] = [
        ("Stop", {"session_id": CLAUDE_ID}),
        ("Stop", {"session_id": 5, "error": "rate_limit"}),
        ("StopFailure", None),
        ("StopFailure", {"session_id": CLAUDE_ID, "error": "overloaded"}),
        ("StopFailure", {"error": "something_new"}),
        ("StopFailure", {"error": 429}),
    ]
    for event, body in cases:
        call = HookCall(event=event, session_id=SESSION_ID, body=body, decision="none", decorate=False)
        assert idle.handle(api, call) is None
    base = {"session_id": SESSION_ID}
    assert calls == [
        ("session.turn_ended", {**base, "claude_session_id": CLAUDE_ID, "failed": False}),
        ("session.turn_ended", {**base, "claude_session_id": None, "failed": False}),
        ("session.turn_ended", {**base, "claude_session_id": None, "failed": True, "stop_error": "unknown"}),
        ("session.turn_ended", {**base, "claude_session_id": CLAUDE_ID, "failed": True, "stop_error": "overloaded"}),
        ("session.turn_ended", {**base, "claude_session_id": None, "failed": True, "stop_error": "unknown"}),
        ("session.turn_ended", {**base, "claude_session_id": None, "failed": True, "stop_error": "unknown"}),
    ]
    assert idle.ADDON.events == frozenset({"Stop", "StopFailure"})
    assert json.dumps(sorted(idle.ADDON.events)) == '["Stop", "StopFailure"]'


# ------------------------------------------------------------------------------------- moved-target rule (D-5)

EXCUSE = "The change is merged with develop. develop has moved again, merged, not tested."


def write_rule(manager: sessions.SessionManager, depth: object, rule: object) -> None:
    identity = {"task_id": "t", "parent_session_id": None if depth == 0 else "p", "depth": depth}
    meta = {"identity": identity, "stopped_at": None, moved_target.FIELD: rule}
    manager._write_meta(SESSION_ID, meta)


def ended(context: ControlContext, text: str | None) -> list[dict[str, Any]]:
    put(context, "working")
    args: dict[str, Any] = {"session_id": SESSION_ID, "claude_session_id": None, "failed": False}
    if text is not None:
        args["final_text"] = text
    assert control.turn_ended(context, args) == {"state": "idle"}
    return states(context)


def test_a_main_session_whose_final_text_matches_names_only_the_rule_version(
    context: ControlContext, manager: sessions.SessionManager, schemas: Any
) -> None:
    """ADR-1316 D-5: the guest applies the hub's rule; the idle record names the rule's version, never the text."""
    write_rule(manager, 0, hub_rule.RULE)
    assert ended(context, EXCUSE) == [{"state": "idle", "moved_target": hub_rule.VERSION}]
    records, _ = context.journal.read(after=0, limit=100)
    assert not schemas.errors("guest/journal/session.state.json", records[-1]["body"])
    assert "develop" not in json.dumps([record["body"] for record in records])


@pytest.mark.parametrize(
    ("depth", "rule", "text"),
    [
        (0, hub_rule.RULE, "All tests pass and both reviews are posted."),  # no excuse
        (0, hub_rule.RULE, None),  # no final text
        (0, None, EXCUSE),  # a session started without a rule (an older runner)
        (0, {"version": 1}, EXCUSE),  # a rule that cannot be applied
        (1, hub_rule.RULE, EXCUSE),  # a subagent: its parent reads its result
    ],
)
def test_no_case_without_a_main_session_a_rule_and_a_matching_text(
    context: ControlContext, manager: sessions.SessionManager, depth: int, rule: object, text: str | None
) -> None:
    write_rule(manager, depth, rule)
    assert ended(context, text) == [{"state": "idle"}]


def test_a_failing_check_never_holds_up_the_end_of_the_turn(
    context: ControlContext,
    manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_rule(manager, 0, hub_rule.RULE)

    def broken(rule: object, text: object) -> int | None:
        raise RuntimeError("bug")

    monkeypatch.setattr(moved_target, "matches", broken)
    assert ended(context, EXCUSE) == [{"state": "idle"}]
    assert "moved-target check failed" in capsys.readouterr().err


def test_the_stop_hook_passes_the_final_text_to_the_check(
    context: ControlContext, hooks: HookClient, manager: sessions.SessionManager, schemas: Any
) -> None:
    write_rule(manager, 0, hub_rule.RULE)
    put(context, "working")
    body = hook_body("Stop", session_id=CLAUDE_ID, last_assistant_message=EXCUSE)
    assert hooks.post("Stop", body).json() == {}
    assert states(context) == [{"state": "idle", "claude_session_id": CLAUDE_ID, "moved_target": hub_rule.VERSION}]


def test_the_final_text_of_a_stop_body() -> None:
    assert idle.final_text(None) is None
    assert idle.final_text({"last_assistant_message": 7}) is None
    assert idle.final_text({"last_assistant_message": "  "}) is None
    long = "a" * 5 + "x" * moved_target.TEXT_MAX
    assert idle.final_text({"last_assistant_message": long}) == "x" * moved_target.TEXT_MAX  # its closing words


# ------------------------------------------------------------------------------------------------ compaction addon


def test_pre_compact_opens_and_post_compact_closes_the_window(
    context: ControlContext, hooks: HookClient, manager: sessions.SessionManager
) -> None:
    """2026-12-10: the turn ended on "Prompt is too long" (`StopFailure`, the session `idle`), then Claude Code's
    compaction was refused because no turn was confirmed. Its `PreCompact` hook now opens the window the gateway
    honours, and `PostCompact` closes it again."""
    put(context, "working")
    failed = hook_body("StopFailure", session_id=CLAUDE_ID, error="invalid_request")
    assert hooks.post("StopFailure", failed).status == 200
    assert current(context) == "idle"
    assert turns.check(context, {"session_id": SESSION_ID}) == {"confirmed": False, "compaction": False}
    assert hooks.post("PreCompact", hook_body("PreCompact", session_id=CLAUDE_ID, trigger="auto")).json() == {}
    assert turns.check(context, {"session_id": SESSION_ID}) == {"confirmed": False, "compaction": True}
    assert hooks.post("PostCompact", hook_body("PostCompact", session_id=CLAUDE_ID, trigger="auto")).json() == {}
    assert turns.check(context, {"session_id": SESSION_ID}) == {"confirmed": False, "compaction": False}
    # the guest decided nothing: the session is idle and recovered; the facts are journaled for the hub
    assert current(context) == "idle"
    records, _ = context.journal.read(after=0, limit=100)
    events = [record["body"].get("event") for record in records if record["kind"] == "session.hook"]
    assert events == ["StopFailure", "PreCompact", "PostCompact"]
    assert "failed" not in [state["state"] for state in states(context)]


def test_an_accepted_prompt_closes_the_window(context: ControlContext, manager: sessions.SessionManager) -> None:
    put(context, "idle")
    turns.compaction(context, {"session_id": SESSION_ID, "open": True})
    PromptRegistry(context.journal, context.state).register(SESSION_ID, PROMPT_ID, "Go on.")
    assert prompts.check(context, {"session_id": SESSION_ID, "prompt": "Go on."})["accepted"] is True
    assert turns.check(context, {"session_id": SESSION_ID}) == {"confirmed": True, "compaction": False}


def test_a_refused_prompt_leaves_the_window(context: ControlContext, manager: sessions.SessionManager) -> None:
    put(context, "idle")
    turns.compaction(context, {"session_id": SESSION_ID, "open": True})
    # an unreadable hook body is the refusal (`prompt` null): no turn, the window stays
    assert prompts.check(context, {"session_id": SESSION_ID, "prompt": None})["accepted"] is False
    assert turns.check(context, {"session_id": SESSION_ID}) == {"confirmed": False, "compaction": True}


def test_the_compaction_addon_calls_the_control_process(context: ControlContext) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class Control:
        def call(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
            calls.append((op, args))
            return {}

    api = ApiContext(config=context.config, schemas=context.schemas, control=Control())  # type: ignore[arg-type]
    for event in ("PreCompact", "PostCompact"):
        call = HookCall(event=event, session_id=SESSION_ID, body=None, decision="none", decorate=False)
        assert compaction.handle(api, call) is None
    assert calls == [
        ("turn.compaction", {"session_id": SESSION_ID, "open": True}),
        ("turn.compaction", {"session_id": SESSION_ID, "open": False}),
    ]
    assert compaction.ADDON.events == frozenset({"PreCompact", "PostCompact"})


REJECTED_429 = (
    "API Error: Request rejected (429) · This request would exceed your account's rate limit. Please try again later."
)
"""The text a session ended its turn with on 2026-12-10 and then sat idle until a person wrote again."""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # the hook body of that turn: the class Claude Code names wins
        (
            {"error": "rate_limit", "error_details": "429 Too Many Requests", "last_assistant_message": REJECTED_429},
            "rate_limit",
        ),
        # without a known class, the text that names the HTTP 429 makes it a rate limit
        ({"error": "unknown", "last_assistant_message": REJECTED_429}, "rate_limit"),
        ({"last_assistant_message": REJECTED_429}, "rate_limit"),
        ({"error": "something_new", "error_details": "429 Too Many Requests"}, "rate_limit"),
        ({"error": "unknown", "error_details": "HTTP 429"}, "rate_limit"),
        ({"error": "unknown", "error_details": "http 429"}, "unknown"),
        # a status field of 429
        ({"error": 429, "status": 429}, "rate_limit"),
        ({"status_code": "429"}, "rate_limit"),
        ({"status": True, "status_code": 4290}, "unknown"),
        # the digits alone, or inside another token, are no HTTP 429
        ({"error": 429, "error_details": "429"}, "unknown"),
        ({"error": "unknown", "last_assistant_message": "request req_429 failed (4290)"}, "unknown"),
        ({"error": "unknown", "last_assistant_message": "HTTP 4290 or XHTTP 429 or 1429 Too Many"}, "unknown"),
        ({"error": "unknown", "last_assistant_message": "id-429 Too Many"}, "unknown"),
        # a known class keeps its own meaning, and a number that only contains 429 is no 429
        ({"error": "overloaded", "last_assistant_message": REJECTED_429}, "overloaded"),
        ({"error": "unknown", "last_assistant_message": "API Error: 4290 tokens over the limit"}, "unknown"),
        ({"error": "unknown", "error_details": 429, "last_assistant_message": ["429"]}, "unknown"),
        (None, "unknown"),
    ],
)
def test_the_error_class_of_a_rejected_429(body: dict[str, Any] | None, expected: str) -> None:
    assert idle.stop_error(body) == expected


def test_the_real_429_text_ends_the_turn_as_a_rate_limit(
    context: ControlContext, hooks: HookClient, manager: sessions.SessionManager
) -> None:
    put(context, "working")
    body = hook_body("StopFailure", session_id=CLAUDE_ID, error="unknown", last_assistant_message=REJECTED_429)
    assert hooks.post("StopFailure", body).status == 200
    assert states(context) == [{"state": "idle", "claude_session_id": CLAUDE_ID, "stop_error": "rate_limit"}]
