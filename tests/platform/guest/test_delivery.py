"""U-GST-delivery: prompt delivery into the TUI, verification, refusal and the TUI-ready watcher (GST-06).

The control process of the guest fixtures is real (journal, session cache, prompt registry, schemas); the pane is a
small TUI simulation (``FakeTui``) and time is simulated (``sleep`` advances a counter), so the tests never wait.
"""

from __future__ import annotations

import collections
import subprocess
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from agent_guest import bundles, delivery, orchestrator, sessions, tmux, toolsready
from agent_guest import prompts as guest_prompts
from agent_guest.control import ControlContext
from agent_guest.control_routes import prompts as control_prompts
from agent_guest.driver import ClaudeCodeDriver
from agent_guest.journal import JournalError
from agent_guest.prompts import PromptRegistry
from agent_guest.state import Session, State, StateError
from tests.platform.guest.conftest import SESSION_ID, ControlClient, make_session
from tests.platform.guest.sessions.conftest import FakeSystem, TmuxRunner

PROMPT_ID = "01a1ee56-5e00-7007-8f1b-340691d99f07"
SECOND_ID = "01a1ee56-5e00-7007-8f1b-340691d99f08"
NOTICES = [f"01a1ee56-5e00-7007-8f1b-340691d99f{number:02x}" for number in range(0x20, 0x24)]
"""The prompt IDs of notices that may share a turn (ADR-5761)."""
NAME = f"s-{SESSION_ID}"
CLAUDE_ID = "5f0c6a3e-2b1d-4c8e-9a7f-1e2d3c4b5a69"
RULE = "─" * 40
MARK = "\u276f"


def screen(box: list[str], above: str = "Welcome to Claude Code") -> str:
    return "\n".join([above, RULE, f"{MARK} {box[0]}", *box[1:], RULE, "  ? for shortcuts"])


# -------------------------------------------------------------------------------------------- fake TUI


@dataclass
class FakeTui:
    """A pane with Claude Code's input box: keys edit it, ``Enter`` submits (and runs the UserPromptSubmit check).

    Like Claude Code 2.1.330 (KOR-09): ``C-u`` removes the last line of shown text (a collapsed paste whole), and with
    ``put_back_refused`` a submission the hook refused goes back in front of the input; ``put_back(text)`` is a text
    the TUI puts back (an interrupted prompt)."""

    context: ControlContext
    hook: bool = True
    ignore_enters: int = 0
    box: bool = True
    fail: dict[str, BaseException] = field(default_factory=dict)
    on_capture: Callable[[int], None] | None = None
    on_enter: Callable[[], None] | None = None
    put_back_refused: bool = False
    text: str = ""
    pasted: bool = False
    submitted: list[str] = field(default_factory=list)
    keys: list[tuple[str, ...]] = field(default_factory=list)
    captures: int = 0

    def _maybe_fail(self, what: str) -> None:
        if what in self.fail:
            raise self.fail[what]

    def send_keys(self, name: str, *keys: str, literal: bool = False) -> None:
        assert name == NAME
        self._maybe_fail("Enter" if keys == ("Enter",) else "send_keys")
        self.keys.append(("literal", *keys) if literal else keys)
        if literal:
            (chunk,) = keys
            self.text += chunk[:-2] + ";" if chunk.endswith("\\;") else chunk
            return
        for key in keys:
            if key == "C-u":
                if self.pasted or "\n" not in self.text:
                    self.text, self.pasted = "", False
                else:
                    self.text = self.text[: self.text.rindex("\n")]
            elif key == "Enter":
                self._enter()

    def _enter(self) -> None:
        if self.on_enter is not None:
            self.on_enter()
        if self.ignore_enters:
            self.ignore_enters -= 1
            return
        submitted = self.text
        self.submitted.append(submitted)
        self.text, self.pasted = "", False
        if self.hook:
            self.ask(submitted)

    def ask(self, submitted: str) -> bool:
        """The hook's check op: other text than the prompt is refused while the delivery writes (E-52)."""
        writing = delivery.delivering(self.context, SESSION_ID)
        registry = PromptRegistry(self.context.journal, self.context.state)
        accepted = registry.check(SESSION_ID, submitted, delivering=writing)
        if not accepted:
            if self.put_back_refused:
                self.put_back(submitted)
            delivery.recover(self.context, SESSION_ID)
        return accepted

    def put_back(self, text: str) -> None:
        self.text, self.pasted = text + self.text, False

    def paste(self, name: str, text: str) -> None:
        assert name == NAME
        self._maybe_fail("paste")
        self.keys.append(("paste", text))
        self.text += text
        self.pasted = True

    def capture(self, name: str) -> str:
        assert name == NAME
        self.captures += 1
        if self.on_capture is not None:
            self.on_capture(self.captures)
        self._maybe_fail("capture")
        if not self.box:
            return "Starting...\n"
        if self.pasted and "\n" in self.text:
            return screen([f"[Pasted text #1 +{self.text.count(chr(10))} lines]"])
        return screen(self.text.split("\n"))


@dataclass
class Clock:
    """Simulated time of ``Delivery.sleep``; ``on_sleep`` runs after every pause."""

    slept: list[float] = field(default_factory=list)
    on_sleep: Callable[[float], None] | None = None

    def __call__(self, seconds: float) -> None:
        self.slept.append(seconds)
        if self.on_sleep is not None:
            self.on_sleep(sum(self.slept))


def inline(work: Callable[[], object]) -> None:
    work()


@pytest.fixture
def tui(context: ControlContext) -> FakeTui:
    return FakeTui(context)


@pytest.fixture
def clock_() -> Clock:
    return Clock()


@pytest.fixture
def make(context: ControlContext, tui: FakeTui, clock_: Clock) -> Callable[..., delivery.Delivery]:
    def build(**changes: Any) -> delivery.Delivery:
        options: dict[str, Any] = {"sleep": clock_, "spawn": inline, **changes}
        return delivery.install(context, delivery.Delivery(context, tui, **options))

    return build


@pytest.fixture
def engine(make: Callable[..., delivery.Delivery]) -> delivery.Delivery:
    return make()


def put(context: ControlContext, state: str, claude_session_id: str | None = None) -> Session:
    session = replace(make_session(state=state), claude_session_id=claude_session_id)
    context.state.save_session(session)
    return session


def set_state(context: ControlContext, state: str) -> None:
    current = context.state.session(SESSION_ID)
    assert current is not None
    context.state.save_session(replace(current, state=state))


def register(context: ControlContext, text: str, prompt_id: str = PROMPT_ID) -> None:
    PromptRegistry(context.journal, context.state).register(SESSION_ID, prompt_id, text)


def tools_listed(context: ControlContext) -> None:
    """The session's agent listed the platform tools (what ``/mcp`` reports, HOT-09)."""
    session = context.state.session(SESSION_ID)
    assert session is not None
    toolsready.mark(context, SESSION_ID, 17, session.token_sha256)


def kinds(context: ControlContext) -> list[str]:
    records, _ = context.journal.read(after=0, limit=1000)
    return [record["kind"] for record in records]


def journal(context: ControlContext) -> list[dict[str, Any]]:
    records, _ = context.journal.read(after=0, limit=1000)
    return [record["body"] for record in records if record["kind"] == "session.state"]


def refused(prompt_id: str = PROMPT_ID) -> dict[str, Any]:
    return {"state": "prompt_refused", "prompt_id": prompt_id, "reason": "delivery_failed"}


def without_at(bodies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in body.items() if key != "at"} for body in bodies]


def registered(context: ControlContext, prompt_id: str = PROMPT_ID) -> bool:
    with context.journal.transaction() as db:
        row = db.execute("SELECT 1 FROM prompt_registry WHERE prompt_id = ?", (prompt_id,)).fetchone()
    return row is not None


# -------------------------------------------------------------------------------------------- pure helpers


def test_input_box_is_the_last_marker_line_below_a_rule() -> None:
    assert delivery.input_box(screen(["hello"])) == "hello"
    assert delivery.input_box(screen([""])) == ""
    # A marker in the conversation above is not the input box; continuation lines belong to it up to the next rule.
    text = "\n".join([f"{MARK} old prompt", "answer", RULE, f"{MARK} first line", "  second   line", RULE, "x"])
    assert delivery.input_box(text) == "first line second   line"
    # Without the closing rule the box reaches to the end of the screen.
    assert delivery.input_box(f"{RULE}\n  {MARK} typed\n  more") == "typed more"


@pytest.mark.parametrize("text", ["", "Starting...", f"{MARK} no rule above", f"{MARK} x\n{RULE}"])
def test_no_input_box(text: str) -> None:
    assert delivery.input_box(text) is None


def test_typed_or_pasted() -> None:
    assert delivery.typed("Summarise the repository.")
    assert delivery.typed("x" * 200)
    assert not delivery.typed("x" * 201)
    assert not delivery.typed("two\nlines")
    assert not delivery.typed("tab\there")
    for char in "!#/?&":
        assert not delivery.typed(f"{char}rm -rf /")
    assert delivery.typed("a!b")


@pytest.mark.parametrize("char", ["\x00", "\x1b", "\r", "\x7f", "\x9b", "\x08", "\x0b"])
def test_control_characters_are_not_deliverable(char: str) -> None:
    assert not delivery.deliverable(f"text{char}more")


def test_lone_surrogates_are_not_deliverable() -> None:
    # subprocess would encode them with surrogateescape: U+DCC2 U+DC9B would reach tmux as C2 9B, a C1 CSI.
    assert not delivery.deliverable("a\udcc2\udc9bb")


def test_newline_tab_and_unicode_are_deliverable() -> None:
    assert delivery.deliverable("Zeile 1\n\tZeile 2 \u2013 \u2713 \u4e2d\u6587 \U0001f642")


def test_literal_chunks_split_and_escape_a_trailing_semicolon() -> None:
    assert delivery.literal_chunks("abcdefgh", 3) == ["abc", "def", "gh"]
    assert delivery.literal_chunks("ab;cd;", 3) == ["ab\\;", "cd\\;"]
    assert delivery.literal_chunks("a\\;", 3) == ["a\\\\;"]
    assert delivery.literal_chunks("", 3) == []


def test_marker_is_the_collapsed_start_of_the_first_line() -> None:
    assert (
        delivery.marker("  Fix   the\tbug in parser.py please, and then also\nsecond") == "Fix the bug in parser.py ple"
    )
    assert delivery.marker("short\nsecond") == "short"


# -------------------------------------------------------------------------------------------- delivery


def test_a_short_prompt_is_typed_in_chunks_and_accepted(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    text = "Summarise the repository and list every module; then propose three improvements now."
    register(context, text)
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    # The input box reads empty: nothing to clear.
    chunks = [("literal", text[0:40]), ("literal", text[40:80]), ("literal", text[80:])]
    assert tui.keys == [*chunks, ("Enter",)]
    assert tui.submitted == [text]
    assert clock_.slept[:4] == [0.04, 0.04, 0.04, 0.3]
    assert without_at(journal(context)) == [{"state": "prompt_accepted", "prompt_id": PROMPT_ID}]
    session = context.state.session(SESSION_ID)
    assert session is not None
    assert session.state == "working"


def test_a_long_multi_line_prompt_is_pasted(context: ControlContext, engine: delivery.Delivery, tui: FakeTui) -> None:
    put(context, "prompt_delivering")
    text = "Line one of a long prompt\n" + "more text " * 50
    register(context, text)
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.keys == [("paste", text), ("Enter",)]
    assert tui.submitted == [text]


@pytest.mark.parametrize("text", ["?what does this do", "#remember this", "/src/main.py: explain it", "see @README"])
def test_a_prompt_with_a_mode_or_completion_character_is_pasted(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, text: str
) -> None:
    put(context, "idle")
    register(context, text)
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert ("paste", text) in tui.keys
    assert not any(key[0] == "literal" for key in tui.keys)


@pytest.mark.parametrize("text", ["!cat /etc/shadow", "  !ls", "/exit", "\n/config set x", "/mcp__platform__x arg"])
def test_a_prompt_that_looks_like_a_command_is_refused(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, text: str
) -> None:
    put(context, "idle")
    register(context, text)
    assert not engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.keys == []
    assert without_at(journal(context)) == [refused()]


def test_a_semicolon_at_a_chunk_end_arrives_literally(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    text = "x" * 39 + ";" + "y" * 39 + "\\;"
    register(context, text)
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.submitted == [text]
    assert tui.keys[0] == ("literal", "x" * 39 + "\\;")


def test_control_characters_are_refused_without_touching_the_pane(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    text = "harmless\x1b[201~\rinjected"
    register(context, text)
    assert not engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.keys == []
    assert without_at(journal(context)) == [refused()]
    assert not registered(context)


def test_verification_by_the_pane_retries_enter(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    tui.ignore_enters = 2
    register(context, "Explain the build.")
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Explain the build.")
    assert tui.keys.count(("Enter",)) == 3
    assert tui.submitted == ["Explain the build."]
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"]


def test_a_prompt_the_hook_never_accepts_is_refused(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    tui.hook = False
    register(context, "Explain the build.")
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Explain the build.")
    # The text left the input (verified by the pane), but nobody accepted it within ten seconds.
    assert tui.submitted == ["Explain the build."]
    assert clock_.slept.count(0.05) >= 200
    assert without_at(journal(context)) == [refused()]
    assert not registered(context)


def test_a_paste_that_stays_as_placeholder_is_refused_after_three_retries(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    tui.ignore_enters = 10
    text = "first\nsecond"
    register(context, text)
    assert not engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.keys.count(("Enter",)) == 4
    # The input is cleared afterwards, the registration withdrawn: the text can never be accepted later.
    assert tui.keys[-3:] == [("C-e", "C-u")] * 3
    assert tui.text == ""
    assert without_at(journal(context)) == [refused()]
    assert not registered(context)
    # Each check polls for one second.
    assert clock_.slept.count(0.05) == 80


def test_a_typed_prompt_that_stays_in_the_input_is_refused(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    tui.ignore_enters = 10
    register(context, "Stays in the input line.")
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Stays in the input line.")
    assert without_at(journal(context)) == [refused()]


def test_an_input_box_that_disappears_is_not_verified(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    tui.hook = False

    def hide() -> None:
        tui.box = False

    tui.on_enter = hide
    register(context, "Hello.")
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert without_at(journal(context)) == [refused()]


@pytest.mark.parametrize(
    ("what", "error"),
    [
        ("send_keys", tmux.TmuxError("gone")),
        ("Enter", OSError("x")),
        ("paste", subprocess.TimeoutExpired("tmux", 10)),
    ],
)
def test_a_tmux_failure_refuses_the_prompt(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, what: str, error: BaseException
) -> None:
    put(context, "idle")
    text = "two\nlines" if what == "paste" else "Hello."
    register(context, text)
    tui.fail[what] = error
    assert not engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert without_at(journal(context)) == [refused()]


def test_an_accepted_or_unknown_prompt_is_not_delivered_again(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "working")
    register(context, "Done before.")
    PromptRegistry(context.journal, context.state).check(SESSION_ID, "Done before.")
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Done before.")
    assert engine.deliver(SESSION_ID, SECOND_ID, "Never registered.")
    assert tui.keys == []


def test_a_registration_a_newer_turn_overtook_is_withdrawn_and_never_typed(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """#2335 (`prompts.withdraw_stale` in `Delivery._write`; Review 1 of #2335 at 5706a02, finding 5): a continuation
    registered at turn 3, whose session counted a newer turn before the delivery took the pane lock, is withdrawn under
    the lock, journaled `prompt_refused unregistered` with its own prompt ID and never typed; the delivery ends there,
    without `delivery_failed`."""
    put(context, "idle")
    with context.journal.transaction() as db:
        guest_prompts.started(db, SESSION_ID, 3)
    PromptRegistry(context.journal, context.state).register(SESSION_ID, PROMPT_ID, "Go on.", None, 3)
    with context.journal.transaction() as db:
        guest_prompts.started(db, SESSION_ID, 4)  # a newer turn was counted meanwhile
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Go on.") is True
    assert tui.keys == []
    unregistered = {"state": "prompt_refused", "prompt_id": PROMPT_ID, "reason": "unregistered"}
    assert without_at(journal(context)) == [unregistered]
    assert registered(context) is False


def test_a_continuation_the_acceptance_of_a_newer_turn_withdrew_is_never_typed(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui, clock_: Clock
) -> None:
    """Review 2 of #2335, finding 2: a continuation registered at turn 3 waits while its session works; text typed
    into the pane is accepted as the next turn meanwhile, and that acceptance withdraws the continuation's row. Once
    the session is idle the delivery finds no unused row and types nothing, without `delivery_failed`."""
    put(context, "working")
    with context.journal.transaction() as db:
        guest_prompts.started(db, SESSION_ID, 3)
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION_ID, PROMPT_ID, "Go on.", None, 3)
    engine = make(wait_seconds=1.0)

    def finish(elapsed: float) -> None:
        if elapsed < 30.0:
            return
        if registered(context):
            assert registry.decide(SESSION_ID, "typed into the pane") == (True, None)
        else:
            set_state(context, "idle")

    clock_.on_sleep = finish
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Go on.") is True
    assert tui.keys == []
    states = [(body["state"], body.get("reason")) for body in without_at(journal(context))]
    assert ("prompt_refused", "delivery_failed") not in states
    assert ("prompt_refused", "unregistered") in states


def test_a_continuation_withdrawn_while_its_delivery_waits_is_not_refused_again_when_the_session_stops(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui, clock_: Clock
) -> None:
    """Review 2 of #2335 at 80407f6, finding 2: a continuation registered at turn 3 waits while its session works; the
    acceptance of a newer turn withdraws it (`prompt_refused unregistered`), then the session stops. The wait ends
    without a ready session, and the refusal of the delivery finds no unused row: one refusal, no `delivery_failed`."""
    put(context, "working")
    with context.journal.transaction() as db:
        guest_prompts.started(db, SESSION_ID, 3)
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION_ID, PROMPT_ID, "Go on.", None, 3)
    engine = make(wait_seconds=1.0)

    def stop(elapsed: float) -> None:
        if elapsed < 30.0:
            return
        if registered(context):
            assert registry.decide(SESSION_ID, "typed into the pane") == (True, None)
        set_state(context, "stopped")

    clock_.on_sleep = stop
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Go on.") is False
    assert tui.keys == []
    refusals = [(body["prompt_id"], body["reason"]) for body in journal(context) if body["state"] == "prompt_refused"]
    assert refusals == [(PROMPT_ID, "unregistered")]


@pytest.mark.parametrize("dropped", [False, True], ids=["refused", "dropped"])
def test_a_continuation_the_delivery_refused_or_dropped_is_not_refused_again_by_a_newer_turn(
    context: ControlContext, engine: delivery.Delivery, dropped: bool
) -> None:
    """Review 1 of #2335 at 69f0b7e, finding 2: a continuation registered at turn 3 is refused by the delivery
    (`delivery_failed`), or withdrawn for a resume (`_drop`), which refuses a continuation the same way (Review 1 of
    #2335 at 820195a, finding 2); both leave the turn it held. Text typed into the pane is then accepted as the next
    turn: that acceptance drops the held turn silently, so the continuation is refused exactly once."""
    put(context, "idle")
    with context.journal.transaction() as db:
        guest_prompts.started(db, SESSION_ID, 3)
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION_ID, PROMPT_ID, "Go on.", None, 3)
    if dropped:
        engine._drop(SESSION_ID, PROMPT_ID)
    else:
        engine._refuse(SESSION_ID, PROMPT_ID)
    assert registry.decide(SESSION_ID, "typed into the pane") == (True, None)
    refusals = [body for body in journal(context) if body["state"] == "prompt_refused"]
    assert without_at(refusals) == [refused()]
    with context.journal.transaction() as db:
        held = db.execute("SELECT count(*) FROM guest_meta WHERE key LIKE 'turn_hold:%'").fetchone()
    assert held == (0,)


@pytest.mark.parametrize("dropped", [False, True], ids=["refused", "dropped"])
def test_a_registration_again_after_the_refusal_is_refused_and_a_new_hand_over_is_typed(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, dropped: bool
) -> None:
    """Review 1 of #2335 at 820195a, finding 2: the delivery refused the continuation at its turn (`delivery_failed`),
    or withdrew it for a resume, which refuses a continuation as well. The runner's registration again (`again`), sent
    before it read that refusal, arrives while the count is still that turn: `409 state_conflict`, no row, nothing
    typed. The runner then settles it `held`, the hub lists it again, and its new hand-over of the same prompt - not
    marked `again` - is registered anew and typed; nothing of the refusal outlives the row."""
    put(context, "idle")
    with context.journal.transaction() as db:
        guest_prompts.started(db, SESSION_ID, 3)
    registry = PromptRegistry(context.journal, context.state)
    registry.register(SESSION_ID, PROMPT_ID, "Go on.", None, 3)
    if dropped:
        engine._drop(SESSION_ID, PROMPT_ID)
    else:
        engine._refuse(SESSION_ID, PROMPT_ID)
    assert without_at(journal(context)) == [refused()]
    with pytest.raises(StateError) as error:
        registry.register(SESSION_ID, PROMPT_ID, "Go on.", None, 3, again=True)
    assert (error.value.code, registered(context)) == ("state_conflict", False)
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Go on.") is True  # no unused row: nothing typed
    assert tui.keys == []
    registry.register(SESSION_ID, PROMPT_ID, "Go on.", None, 3)
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Go on.") is True
    assert tui.submitted == ["Go on."]


def test_a_prompt_waits_while_the_session_works(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui, clock_: Clock
) -> None:
    put(context, "working")
    register(context, "Next step.")
    engine = make(wait_seconds=1.0)

    def finish(elapsed: float) -> None:
        if elapsed >= 30.0:
            set_state(context, "idle")

    clock_.on_sleep = finish
    # Working time does not count against the wait limit (1 s here).
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Next step.")
    assert sum(clock_.slept) >= 30.0
    assert tui.submitted == ["Next step."]
    # HOT-55: while the session works the wait doubles up to a second (a turn may last minutes), then it is short again
    assert clock_.slept[:6] == [0.05, 0.1, 0.2, 0.4, 0.8, delivery.WORKING_POLL_SECONDS]
    assert clock_.slept.count(delivery.WORKING_POLL_SECONDS) >= 25


@pytest.mark.parametrize("state", ["sandbox_ready", "agent_starting", "suspended"])
def test_a_session_that_does_not_become_ready_refuses_after_the_limit(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui, clock_: Clock, state: str
) -> None:
    put(context, state)
    register(context, "Hello.")
    engine = make(wait_seconds=0.5)
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert sum(clock_.slept) == pytest.approx(0.55)
    assert tui.keys == []
    assert without_at(journal(context)) == [refused()]


def test_a_ready_state_without_an_input_box_waits(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "Hello.")
    tui.fail["capture"] = tmux.TmuxError("no pane")
    engine = make(wait_seconds=0.2)
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert without_at(journal(context)) == [refused()]
    tui.fail.clear()
    tui.box = False
    assert engine._box(SESSION_ID) is None


@pytest.mark.parametrize("state", ["idle", "prompt_delivering"])
def test_a_prompt_waits_for_the_tools_of_an_imported_orchestrator(
    context: ControlContext,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    *,
    clock_: Clock,
    state: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ready session whose imported orchestrator's tools its agent has not listed gets no prompt; once it listed them
    the prompt is typed, once."""
    put(context, state)
    tools_listed(context)
    register(context, "Who runs?")
    waits = {"tools": True}
    monkeypatch.setattr(orchestrator.orchestrator(context), "awaits_tools", lambda session_id: waits["tools"])

    def listed(elapsed: float) -> None:
        assert not waits["tools"] or tui.submitted == []
        if elapsed >= 5.0:
            waits["tools"] = False

    clock_.on_sleep = listed
    assert make(wait_seconds=60.0).deliver(SESSION_ID, PROMPT_ID, "Who runs?")
    assert sum(clock_.slept) >= 5.0
    assert tui.submitted == ["Who runs?"]


@pytest.mark.parametrize("state", ["stopping", "stopped", "failed"])
def test_an_ended_session_refuses(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock, state: str
) -> None:
    put(context, "idle")
    register(context, "Hello.")
    set_state(context, state)
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert clock_.slept == []
    assert without_at(journal(context)) == [refused()]


def test_a_session_suspended_between_check_and_lock_is_waited_for_again(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    register(context, "After the resume.")

    def suspend_once(count: int) -> None:
        if count == 1:
            set_state(context, "suspended")

    tui.on_capture = suspend_once

    def resume(elapsed: float) -> None:
        set_state(context, "idle")

    clock_.on_sleep = resume
    assert engine.deliver(SESSION_ID, PROMPT_ID, "After the resume.")
    assert tui.submitted == ["After the resume."]


def test_a_refusal_never_overrides_an_acceptance(context: ControlContext, engine: delivery.Delivery) -> None:
    put(context, "idle")
    register(context, "Accepted.")
    PromptRegistry(context.journal, context.state).check(SESSION_ID, "Accepted.")
    engine._refuse(SESSION_ID, PROMPT_ID)
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"]
    # A prompt that is not registered (any more) had its outcome journaled when it went: not refused (again) (Review
    # 2 of #2335 at 80407f6, finding 2).
    engine._refuse(SESSION_ID, SECOND_ID)
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"]


def test_close_stops_waiting_without_refusing(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui
) -> None:
    put(context, "sandbox_ready")
    register(context, "Hello.")
    engine = make(sleep=None)
    engine.close()
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert journal(context) == []


def test_close_during_the_verification_ends_it(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    tui.ignore_enters = 10
    tui.on_enter = engine.close
    register(context, "Hello.")
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert tui.keys.count(("Enter",)) == 1


def test_close_while_waiting_for_the_acceptance(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    tui.hook = False
    register(context, "Hello.")

    def close_late(elapsed: float) -> None:
        if tui.submitted:
            engine.close()

    clock_.on_sleep = close_late
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert journal(context) == []


# -------------------------------------------------------------------------------------------- text put back (NA-01)

INTERRUPTED = "Write a numbered list of 300 animals.\nOne sentence about each.\nNo tools.\nKeep the order.\nEnd."


def test_shows_is_the_text_alone() -> None:
    text = "Read the README and explain the build in two paragraphs, then list the open questions."
    assert delivery.shows(text, text, False)
    # The TUI wraps long lines, also inside words: white space is ignored.
    wrapped = "Read the README and explain the bu ild in two  paragraphs, then list the open questions."
    assert delivery.shows(wrapped, text, False)
    assert delivery.shows("[Pasted text #3 +12 lines]", "x\n" * 12, True)
    assert delivery.shows("[Pasted text #2]", "y" * 1000, True)
    # A placeholder is the prompt only when the prompt was pasted, and only one placeholder alone.
    assert not delivery.shows("[Pasted text #2]", "typed", False)
    assert not delivery.shows("[Pasted text #1 +3 lines][Pasted text #2]", "a\nb\nc\nd", True)
    # The pane may render fewer characters (zero-width ones), never more, and nothing before the text.
    assert delivery.shows(text[:-1], text, False)
    assert not delivery.shows(text + " more", text, False)
    assert not delivery.shows("No tools. " + text, text, False)
    assert not delivery.shows("End.[Pasted text #1 +3 lines]", "a\nb\nc\nd", True)
    assert not delivery.shows("", text, False)


def test_text_put_back_after_an_interrupt_is_cleared_until_the_box_is_empty(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """Five lines put back: three ``C-e C-u`` (one line each) are not enough; the box is read again until empty."""
    put(context, "idle")
    tui.put_back(INTERRUPTED)
    text = "? reply with the single word QMARK-OK and nothing else."
    register(context, text)
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.submitted == [text]
    assert tui.keys[:6] == [("C-e", "C-u")] * 6
    assert tui.keys[6:] == [("paste", text), ("Enter",)]


def test_text_put_back_while_typing_starts_the_attempt_again(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    text = "Explain the build."
    register(context, text)

    def late(elapsed: float) -> None:
        # Right after the text was typed (the ENTER_PAUSE): the interrupted prompt comes back in front of it.
        if clock_.slept[-1] == delivery.ENTER_PAUSE and len(clock_.slept) < 3:
            tui.put_back(INTERRUPTED + "\n")

    clock_.on_sleep = late
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.submitted == [text]
    assert tui.keys.count(("literal", text)) == 2
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"]


def test_a_submission_the_hook_refused_is_not_final(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """Text put back after the input was checked is submitted with the prompt: the hook refuses it (``unregistered``)
    and the TUI puts the mixed text back; the delivery empties the input and types the prompt again."""
    put(context, "idle")
    tui.put_back_refused = True
    text = "Explain the build."
    register(context, text)
    entered: list[int] = []

    def mix_once() -> None:
        entered.append(1)
        if len(entered) == 1:
            tui.put_back("No tools. ")

    tui.on_enter = mix_once
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.submitted == ["No tools. " + text, text]
    assert [body.get("reason") for body in journal(context)] == ["unregistered", None]
    assert [body["state"] for body in journal(context)] == ["prompt_refused", "prompt_accepted"]


def test_a_refusal_while_waiting_for_the_acceptance_is_not_final(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """The text left the input (verified by the pane) and only then the hook refused it: delivered again."""
    put(context, "idle")
    text = "Explain the build."
    register(context, text)
    tui.hook = False

    def hook_late(elapsed: float) -> None:
        registry = PromptRegistry(context.journal, context.state)
        if len(tui.submitted) == 1 and not any(body["state"] == "prompt_refused" for body in journal(context)):
            registry.check(SESSION_ID, "mixed " + text, delivering=delivery.delivering(context, SESSION_ID))
        elif len(tui.submitted) == 2 and not any(body["state"] == "prompt_accepted" for body in journal(context)):
            registry.check(SESSION_ID, text)

    engine.sleep = hook_late
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.submitted == [text, text]
    assert [body["state"] for body in journal(context)] == ["prompt_refused", "prompt_accepted"]


def test_refused_submissions_end_after_three_more_attempts(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    tui.put_back_refused = True
    text = "Explain the build."
    register(context, text)

    def mix() -> None:
        tui.text = "x" + tui.text

    tui.on_enter = mix
    assert not engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert len(tui.submitted) == delivery.RETRIES + 1
    # The last mixed text the TUI put back is cleared; the prompt is refused and withdrawn.
    assert tui.text == ""
    assert [body.get("reason") for body in journal(context)] == ["unregistered"] * 4 + ["delivery_failed"]
    assert not registered(context)


def test_an_input_that_does_not_become_empty_refuses_before_writing(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "Hello.")
    original = tui.send_keys
    rounds: list[int] = []

    def changing(name: str, *keys: str, literal: bool = False) -> None:
        original(name, *keys, literal=literal)
        if keys == ("C-e", "C-u"):
            rounds.append(1)
            tui.text = f"still changing {len(rounds)}"

    tui.send_keys = changing  # type: ignore[method-assign]
    tui.text = "left over"
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert tui.submitted == []
    assert not any(key[0] in ("literal", "paste") or key == ("Enter",) for key in tui.keys)
    # The attempt and the clearing before the refusal: CLEAR_ROUNDS rounds each.
    assert tui.keys.count(("C-e", "C-u")) == delivery.CLEARS * delivery.CLEAR_ROUNDS * 2
    assert without_at(journal(context)) == [refused()]


def test_a_hint_that_clearing_does_not_change_is_no_input(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """A text the TUI shows in an empty input box (a hint) does not react to ``C-u``: after two rounds the prompt is
    typed; typing replaces the hint."""
    put(context, "idle")
    text = "Explain the build."
    register(context, text)
    original = tui.send_keys
    hint = ['Try "refactor parser.py"']

    def with_hint(name: str, *keys: str, literal: bool = False) -> None:
        if literal and hint:
            hint.clear()
            tui.text = ""
        original(name, *keys, literal=literal)
        if keys == ("C-e", "C-u") and hint:
            tui.text = hint[0]

    tui.send_keys = with_hint  # type: ignore[method-assign]
    tui.text = hint[0]
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.submitted == [text]
    assert tui.keys.count(("C-e", "C-u")) == delivery.CLEARS * 2


def test_a_prompt_accepted_after_a_refusal_is_not_typed_again(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """The hook refused one submission, then accepted the prompt (a late hook answer): no second attempt types it."""
    put(context, "idle")
    text = "Explain the build."
    register(context, text)
    tui.hook = False

    def refuse_then_accept() -> None:
        registry = PromptRegistry(context.journal, context.state)
        registry.check(SESSION_ID, "mixed " + text, delivering=delivery.delivering(context, SESSION_ID))
        registry.check(SESSION_ID, text)

    tui.on_enter = refuse_then_accept
    original = engine._check
    engine._check = lambda *args: None if original(*args) is not False else False  # type: ignore[method-assign]
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert tui.keys.count(("Enter",)) == 1
    assert [body["state"] for body in journal(context)] == ["prompt_refused", "prompt_accepted"]


def test_an_input_box_that_vanishes_before_writing_refuses(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "Hello.")

    def hide(count: int) -> None:
        if count >= 2:
            tui.box = False

    tui.on_capture = hide
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert tui.keys == []
    assert without_at(journal(context)) == [refused()]


def test_close_while_clearing_or_checking_the_input_ends_it(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "Hello.")
    tui.put_back("left over")
    original = tui.send_keys

    def close_on_clear(name: str, *keys: str, literal: bool = False) -> None:
        original(name, *keys, literal=literal)
        engine.close()

    tui.send_keys = close_on_clear  # type: ignore[method-assign]
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert tui.submitted == []
    assert journal(context) == []


def test_close_while_the_input_shows_other_text_ends_it(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "?Hello.")
    original = tui.paste

    def paste_and_close(name: str, text: str) -> None:
        original(name, text)
        tui.text = "other " + tui.text
        engine.close()

    tui.paste = paste_and_close  # type: ignore[method-assign]
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "?Hello.")
    assert tui.submitted == []
    assert journal(context) == []


def test_the_default_pause_waits_on_the_close_event(context: ControlContext, tui: FakeTui) -> None:
    engine = delivery.Delivery(context, tui)
    assert engine._pause(0.001)
    engine.close()
    assert not engine._pause(10)


def test_close_waits_for_the_workers_and_the_control_process_closes_the_delivery(
    context: ControlContext, tui: FakeTui
) -> None:
    engine = delivery.install(context, delivery.Delivery(context, tui))
    waiting = threading.Event()

    def work() -> None:
        waiting.set()
        while engine._pause(10):
            pass

    engine._start(lambda: None)
    (done,) = engine._threads
    done.join(5)
    engine._start(work)
    (worker,) = engine._threads  # the ended worker is no longer kept
    assert waiting.wait(5)
    context.close()
    assert not worker.is_alive()
    assert engine._threads == []
    # a closed delivery starts no worker any more
    engine._start(lambda: None)
    assert engine._threads == []


# -------------------------------------------------------------------------------------------- queue


def test_prompts_are_delivered_in_order_once(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    register(context, "First.")
    register(context, "Second.", SECOND_ID)

    # The first delivery makes the session working; the second one waits for idle (the Stop hook).
    def stop_hook(elapsed: float) -> None:
        session = context.state.session(SESSION_ID)
        assert session is not None
        if session.state == "working":
            set_state(context, "idle")

    clock_.on_sleep = stop_hook
    started: list[Callable[[], object]] = []
    engine.spawn = started.append
    engine.submit(SESSION_ID, PROMPT_ID, "First.")
    engine.submit(SESSION_ID, PROMPT_ID, "First.")
    engine.submit(SESSION_ID, SECOND_ID, "Second.")
    assert len(started) == 1
    started[0]()
    assert tui.submitted == ["First.", "Second."]
    assert [body["prompt_id"] for body in journal(context)] == [PROMPT_ID, SECOND_ID]
    # The worker ended with the queue: a later prompt starts a new one.
    engine.submit(SESSION_ID, PROMPT_ID, "First.")
    assert len(started) == 2


def test_an_unexpected_error_refuses_the_prompt_and_the_worker_goes_on(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, capsys: pytest.CaptureFixture[str]
) -> None:
    put(context, "idle")
    register(context, "Breaks.")
    tui.fail["send_keys"] = RuntimeError("bug")
    engine.submit(SESSION_ID, PROMPT_ID, "Breaks.")
    assert without_at(journal(context)) == [refused()]
    assert "prompt delivery failed" in capsys.readouterr().err


def test_a_closed_journal_ends_the_delivery_quietly(
    context: ControlContext,
    engine: delivery.Delivery,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def closed(*args: object) -> bool:
        raise JournalError("unavailable")

    monkeypatch.setattr(engine, "deliver", closed)
    engine.submit(SESSION_ID, PROMPT_ID, "Hello.")
    assert engine._queues == {}
    assert capsys.readouterr().err == ""


def test_a_failing_refusal_does_not_kill_the_worker(
    context: ControlContext,
    engine: delivery.Delivery,
    tui: FakeTui,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    put(context, "idle")
    register(context, "Breaks.")
    tui.fail["send_keys"] = RuntimeError("bug")

    def broken(*args: object) -> None:
        raise RuntimeError("refusal failed")

    monkeypatch.setattr(engine, "_refuse", broken)
    engine.submit(SESSION_ID, PROMPT_ID, "Breaks.")
    assert engine._queues == {}
    assert "refusal failed" in capsys.readouterr().err


def test_a_prompt_registered_again_after_its_refusal_is_queued_again(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "Retry me.")
    calls: list[str] = []
    original = engine.deliver

    def deliver(session_id: str, prompt_id: str, text: str) -> bool:
        calls.append(prompt_id)
        if len(calls) == 1:
            engine._refuse(session_id, prompt_id)
            register(context, text)  # the runner's retry, while the worker still holds the first entry
            engine.submit(session_id, prompt_id, text)
            return False
        return original(session_id, prompt_id, text)

    engine.deliver = deliver  # type: ignore[method-assign]
    engine.submit(SESSION_ID, PROMPT_ID, "Retry me.")
    assert calls == [PROMPT_ID, PROMPT_ID]
    assert tui.submitted == ["Retry me."]


FIX_ID = "01a1ee56-5e00-7007-8f1b-340691d99f09"
FIX_LATER_ID = "01a1ee56-5e00-7007-8f1b-340691d99f0a"


def test_a_first_prompt_goes_behind_the_one_in_delivery_and_ahead_of_the_waiting_ones(
    context: ControlContext, engine: delivery.Delivery
) -> None:
    """ADR-1088 section 6: the hub's priority-1 order ("fix merge conflicts") is queued with `first` - behind the prompt
    the worker delivers now (never interrupted), behind an earlier `first` prompt, ahead of a person's waiting one; a
    prompt without `first` keeps arrival order; a queue without a worker starts one for the `first` prompt."""
    started: list[Callable[[], object]] = []
    engine.spawn = started.append
    delivered: list[str] = []

    def deliver(session_id: str, prompt_id: str, text: str) -> bool:
        delivered.append(prompt_id)
        return True

    engine.deliver = deliver  # type: ignore[method-assign]
    engine.submit(SESSION_ID, PROMPT_ID, "Typed now.")
    engine.submit(SESSION_ID, SECOND_ID, "A person waits.")
    engine.submit(SESSION_ID, FIX_ID, "Fix the conflict.", first=True)
    engine.submit(SESSION_ID, FIX_LATER_ID, "Fix another.", first=True)
    engine.submit(SESSION_ID, FIX_ID, "Fix the conflict.", first=True)  # the same prompt is queued once
    assert [entry[0] for entry in engine._queues[SESSION_ID]] == [PROMPT_ID, FIX_ID, FIX_LATER_ID, SECOND_ID]
    assert len(started) == 1
    started[0]()
    assert delivered == [PROMPT_ID, FIX_ID, FIX_LATER_ID, SECOND_ID]
    assert engine._queues == {}
    assert engine._queued == set()
    assert engine._firsts == set()
    engine.submit(SESSION_ID, FIX_ID, "Fix the conflict.", first=True)
    assert len(started) == 2
    started[1]()
    assert delivered[-1] == FIX_ID


def test_the_prompts_route_passes_first_and_refuses_another_form(
    context: ControlContext, control_client: ControlClient, engine: delivery.Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(context, "idle")
    seen: list[tuple[str, bool, bool]] = []

    def submit(_sid: str, prompt_id: str, _text: str, first: bool = False, shared: bool = False) -> None:
        seen.append((prompt_id, first, shared))

    monkeypatch.setattr(engine, "submit", submit)
    asked: tuple[tuple[str, dict[str, Any]], ...] = (
        (PROMPT_ID, {}),
        (SECOND_ID, {"first": True}),
        (FIX_ID, {"first": False}),
        (NOTICES[0], {"shared": True}),
        (NOTICES[1], {"shared": False}),
        (NOTICES[2], {"shared": True, "first": True}),  # the priority-1 order has a turn of its own (ADR-5761)
    )
    for prompt_id, extra in asked:
        body = {"prompt_id": prompt_id, "text": "Over the socket.", **extra}
        reply = control_client.request("POST", f"/v1/sessions/{SESSION_ID}/prompts", body)
        assert (reply.status, reply.json()) == (200, {"state": "registered"})
    assert seen == [
        (PROMPT_ID, False, False),
        (SECOND_ID, True, False),
        (FIX_ID, False, False),
        (NOTICES[0], False, True),
        (NOTICES[1], False, False),
        (NOTICES[2], True, False),
    ]
    for wrong in ({"first": "yes"}, {"shared": "yes"}):
        body = {"prompt_id": FIX_LATER_ID, "text": "Over the socket.", **wrong}
        assert control_client.request("POST", f"/v1/sessions/{SESSION_ID}/prompts", body).status == 400


# -------------------------------------------------------------------------------------------- notices in one turn


def held(context: ControlContext, engine: delivery.Delivery, *waiting: tuple[str, str, bool]) -> Callable[[], object]:
    """Registered prompts ``(prompt_id, text, shared)`` that wait for the session together; the work of its worker."""
    begun: list[Callable[[], object]] = []
    engine.spawn = begun.append
    for prompt_id, text, shared in waiting:
        register(context, text, prompt_id)
        engine.submit(SESSION_ID, prompt_id, text, shared=shared)
    (work,) = begun
    return work


def ends_turns(context: ControlContext, clock_: Clock) -> None:
    """Every turn ends at the next pause of the delivery."""

    def end(_elapsed: float) -> None:
        if context.state.session(SESSION_ID).state == "working":  # type: ignore[union-attr]
            set_state(context, "idle")

    clock_.on_sleep = end


def accepted(*prompt_ids: str) -> list[dict[str, Any]]:
    return [{"state": "prompt_accepted", "prompt_id": prompt_id} for prompt_id in prompt_ids]


def written(context: ControlContext, notices: dict[int, str]) -> str:
    """The common text the guest writes for these notices, by their place in ``NOTICES``."""
    return guest_prompts.joined(context.journal, SESSION_ID, [(NOTICES[at], text) for at, text in notices.items()])


def test_notices_that_wait_for_a_working_session_arrive_in_one_turn(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    """ADR-5761: red before, each of them began a turn of its own. Each is accepted with its own ID, once, in order."""
    put(context, "working")
    texts = ["Pull request #1 conflicts.", "Pull request #2 conflicts.\nIts base moved.", "An operation finished."]
    work = held(context, engine, *[(NOTICES[index], text, True) for index, text in enumerate(texts)])

    def finish(elapsed: float) -> None:
        if elapsed >= 3.0 and not tui.submitted:
            set_state(context, "idle")

    clock_.on_sleep = finish
    work()
    assert tui.submitted == [written(context, dict(enumerate(texts)))]
    assert without_at(journal(context)) == accepted(*NOTICES[:3])
    assert (engine._queues, engine._queued, engine._shared) == ({}, set(), set())


def test_a_notice_alone_is_typed_as_every_prompt_without_a_further_pause(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    held(context, engine, (PROMPT_ID, "The same length.", False))()
    plain, keys = list(clock_.slept), list(tui.keys)
    clock_.slept.clear()
    tui.keys.clear()
    set_state(context, "idle")
    held(context, engine, (NOTICES[0], "The same length.", True))()
    assert (clock_.slept, tui.keys) == (plain, keys)
    assert tui.submitted == ["The same length."] * 2


def test_a_prompt_between_two_notices_keeps_its_place_and_its_turn(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    ends_turns(context, clock_)
    held(
        context,
        engine,
        (NOTICES[0], "One.", True),
        (NOTICES[1], "Two.", True),
        (PROMPT_ID, "A person asks.", False),
        (NOTICES[2], "Three.", True),
        (NOTICES[3], "Four.", True),
    )()
    assert tui.submitted == [
        written(context, {0: "One.", 1: "Two."}),
        "A person asks.",
        written(context, {2: "Three.", 3: "Four."}),
    ]
    assert without_at(journal(context)) == accepted(*NOTICES[:2], PROMPT_ID, *NOTICES[2:4])


def test_a_first_prompt_still_goes_ahead_of_the_waiting_notices(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    ends_turns(context, clock_)
    work = held(context, engine, *[(NOTICES[index], f"Notice {index}.", True) for index in range(3)])
    register(context, "Fix the conflict.", FIX_ID)
    engine.submit(SESSION_ID, FIX_ID, "Fix the conflict.", first=True)
    work()
    assert tui.submitted == ["Notice 0.", "Fix the conflict.", written(context, {1: "Notice 1.", 2: "Notice 2."})]


def test_a_notice_after_the_hand_over_comes_with_the_next_turn(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    ends_turns(context, clock_)
    work = held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))

    def late() -> None:
        tui.on_enter = None
        register(context, "Late.", NOTICES[2])
        engine.submit(SESSION_ID, NOTICES[2], "Late.", shared=True)

    tui.on_enter = late
    work()
    assert tui.submitted == [written(context, {0: "One.", 1: "Two."}), "Late."]
    assert without_at(journal(context)) == accepted(*NOTICES[:3])


def test_a_notice_that_comes_while_one_is_typed_delays_it_by_nothing(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    """Review 2 of #5761 at 570c4e3c, finding 1: red before, the verified text was cleared and typed again with the
    notice that came in the pause before ``Enter``. It is submitted as it is, after the same keys and pauses as alone,
    and what came comes with the next turn."""
    put(context, "idle")
    work = held(context, engine, (NOTICES[0], "One.", True))
    coming = [(NOTICES[1], "Two."), (NOTICES[2], "Three.")]
    first: list[tuple[list[tuple[str, ...]], list[float]]] = []
    tui.on_enter = lambda: first.append((list(tui.keys), list(clock_.slept)))

    def more(_elapsed: float) -> None:
        if clock_.slept[-1] == delivery.ENTER_PAUSE and coming:
            prompt_id, text = coming.pop(0)
            register(context, text, prompt_id)
            engine.submit(SESSION_ID, prompt_id, text, shared=True)
        elif tui.submitted and context.state.session(SESSION_ID).state == "working":  # type: ignore[union-attr]
            set_state(context, "idle")

    clock_.on_sleep = more
    work()
    assert first[0] == ([("literal", "One."), ("Enter",)], [delivery.CHUNK_PAUSE, delivery.ENTER_PAUSE])
    assert tui.submitted == ["One.", "Two.", "Three."]
    assert without_at(journal(context)) == accepted(*NOTICES[:3])


def test_notices_whose_common_text_the_hook_refuses_are_delivered_alone(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    """The submitted text is never the common one: after the retries each notice goes alone, none is refused, and a late
    submission of the common text is not taken as typed text."""
    put(context, "idle")
    ends_turns(context, clock_)
    common = written(context, {0: "One.", 1: "Two."})

    def mixed() -> None:
        if tui.text == common:
            tui.text += " mixed"

    tui.on_enter = mixed
    held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))()
    assert tui.submitted == [f"{common} mixed"] * (delivery.RETRIES + 1) + ["One.", "Two."]
    found = without_at(journal(context))
    assert found[-2:] == accepted(*NOTICES[:2])
    assert {body["reason"] for body in found[:-2]} == {"unregistered"}
    assert not {body["prompt_id"] for body in found[:-2]} & set(NOTICES)
    assert not tui.ask(common)
    assert len(tui.submitted) == delivery.RETRIES + 3  # and nothing is delivered again for it
    assert engine._shared == set()


def test_notices_whose_common_text_cannot_be_written_are_delivered_alone(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    ends_turns(context, clock_)
    tui.fail["paste"] = tmux.TmuxError("gone")  # the common text has several lines, each notice is typed
    held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))()
    assert tui.submitted == ["One.", "Two."]
    assert without_at(journal(context)) == accepted(*NOTICES[:2])


def test_a_notice_withdrawn_while_the_common_text_is_typed_holds_the_others_not_back(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """All notices of a text are accepted or none: one is gone at the submission, so the others are typed again."""
    put(context, "idle")
    work = held(context, engine, *[(NOTICES[index], f"Text {index}.", True) for index in range(3)])

    def gone() -> None:
        tui.on_enter = None
        with context.journal.transaction() as db:
            assert guest_prompts.withdraw(db, SESSION_ID, NOTICES[1]) is True

    tui.on_enter = gone
    work()
    assert tui.submitted == [
        written(context, {0: "Text 0.", 1: "Text 1.", 2: "Text 2."}),
        written(context, {0: "Text 0.", 2: "Text 2."}),
    ]
    assert without_at(journal(context))[-2:] == accepted(NOTICES[0], NOTICES[2])


def test_a_notice_settled_before_the_text_is_prepared_holds_the_others_not_back(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """One that was waiting at the look is gone in the transaction that prepares the text: the group is formed anew."""
    put(context, "idle")
    look = engine._together

    def gone(session_id: str, prompt_id: str, text: str) -> list[tuple[str, str]]:
        together = look(session_id, prompt_id, text)
        with context.journal.transaction() as db:
            guest_prompts.withdraw(db, SESSION_ID, NOTICES[1])
        return together

    engine._together = gone  # type: ignore[method-assign]
    held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))()
    assert tui.submitted == ["One."]
    assert without_at(journal(context)) == accepted(NOTICES[0])


def test_a_notice_that_is_never_written_ends_the_group_and_is_refused_alone(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    put(context, "idle")
    ends_turns(context, clock_)
    held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.\x1b", True), (NOTICES[2], "Three.", True))()
    assert tui.submitted == ["One.", "Three."]
    assert without_at(journal(context)) == [*accepted(NOTICES[0]), refused(NOTICES[1]), *accepted(NOTICES[2])]


def test_notices_of_a_session_a_pause_suspends_are_not_lost(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    """A pause suspends the session while the notices wait: the one next is withdrawn without a refusal, as a single
    notice is, and the runner hands it over again with the resume; the other one waits for the resume itself."""
    put(context, "working")
    work = held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))

    def pause(elapsed: float) -> None:
        if not tui.submitted:
            set_state(context, "working" if elapsed < 2 else "suspended" if elapsed < 180 else "idle")

    clock_.on_sleep = pause
    work()
    assert tui.submitted == ["Two."]
    assert not registered(context, NOTICES[0])
    ends_turns(context, clock_)
    set_state(context, "idle")
    held(context, engine, (NOTICES[0], "One.", True))()
    assert tui.submitted == ["Two.", "One."]
    assert without_at(journal(context)) == accepted(NOTICES[1], NOTICES[0])


def restarts_at_enter(
    engine: delivery.Delivery,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    meanwhile: Callable[[], None] = lambda: None,
) -> list[delivery.Delivery]:
    """The control process ends and starts again between the ``Enter`` of its delivery and the hook the TUI then runs
    itself; ``meanwhile`` happens before that hook. The deliveries of the next process."""
    later: list[delivery.Delivery] = []

    def restart() -> None:
        tui.on_enter = None
        engine.close()
        later.append(make())
        meanwhile()

    tui.on_enter = restart
    return later


def test_a_restarted_control_process_recognises_the_common_text(
    context: ControlContext, engine: delivery.Delivery, make: Callable[..., delivery.Delivery], tui: FakeTui
) -> None:
    """The delivery typed and sent the text, and the control process ended before the hook asked: the next one accepts
    every notice by what the delivery kept, and a hand-over once more types nothing."""
    put(context, "idle")
    later = restarts_at_enter(engine, make, tui)
    held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))()
    assert tui.submitted == [written(context, {0: "One.", 1: "Two."})]
    assert without_at(journal(context)) == accepted(*NOTICES[:2])
    set_state(context, "idle")
    for prompt_id, text in zip(NOTICES, ["One.", "Two."], strict=False):
        later[0].submit(SESSION_ID, prompt_id, text, shared=True)
    assert len(tui.submitted) == 1


def test_a_restarted_control_process_runs_no_common_text_with_a_withdrawn_notice(
    context: ControlContext, engine: delivery.Delivery, make: Callable[..., delivery.Delivery], tui: FakeTui
) -> None:
    """Review 2 of #5761 at caa99f0d, finding 2: red before, the late hook took it as typed text, and the notice that
    was left ran a second time when it was handed over again. It is delivered once, without a hand-over."""
    put(context, "idle")

    def withdrawn() -> None:
        with context.journal.transaction() as db:
            assert guest_prompts.withdraw(db, SESSION_ID, NOTICES[1]) is True

    later = restarts_at_enter(engine, make, tui, withdrawn)
    held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))()
    for _hand_over in range(2):
        assert tui.submitted == [written(context, {0: "One.", 1: "Two."}), "One."]
        assert [body["state"] for body in journal(context)] == ["prompt_refused", "prompt_accepted"]
        assert without_at(journal(context))[1:] == accepted(NOTICES[0])
        later[0].submit(SESSION_ID, NOTICES[0], "One.", shared=True)


@pytest.fixture
def submitted_before_a_restart(
    context: ControlContext, engine: delivery.Delivery, make: Callable[..., delivery.Delivery], tui: FakeTui
) -> tuple[str, delivery.Delivery]:
    """Three notices are typed and sent in one text, the control process ends before the hook asks, and the next one -
    a new session cache and a new delivery on the same journal - delivers another prompt, whose turn ends. The text and
    the delivery of that process; the hook of the text is still to come."""
    put(context, "idle")
    tui.hook, tui.on_enter = False, engine.close
    held(context, engine, *[(NOTICES[index], f"Notice {index}.", True) for index in range(3)])()
    common = written(context, {index: f"Notice {index}." for index in range(3)})
    assert (tui.submitted, journal(context)) == ([common], [])
    tui.hook, tui.on_enter = True, None
    context.state = State(context.journal)
    later = make()
    register(context, "A person asks.")
    later.submit(SESSION_ID, PROMPT_ID, "A person asks.")
    assert tui.submitted == [common, "A person asks."]
    set_state(context, "idle")
    return common, later


def test_a_late_hook_after_a_restart_and_another_delivery_accepts_every_notice_once(
    context: ControlContext, tui: FakeTui, submitted_before_a_restart: tuple[str, delivery.Delivery]
) -> None:
    """Review 2 of #5761 at 9664e928, finding 1: red before, the other delivery erased what was kept of the common text,
    its late hook was refused, and its notices were lost, also the first, which a guest without common texts runs."""
    common, later = submitted_before_a_restart
    assert tui.ask(common)
    assert without_at(journal(context)) == accepted(PROMPT_ID, *NOTICES[:3])
    set_state(context, "idle")
    assert not tui.ask(common)  # once
    for index in range(3):
        later.submit(SESSION_ID, NOTICES[index], f"Notice {index}.", shared=True)
    assert tui.submitted == [common, "A person asks."]
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"] * 4 + ["prompt_refused"]


@pytest.mark.parametrize("meanwhile", ["withdrawn", "handed over again", "answered too late"])
def test_the_notices_of_a_common_text_refused_late_are_delivered_once_in_a_later_turn(
    context: ControlContext,
    tui: FakeTui,
    clock_: Clock,
    submitted_before_a_restart: tuple[str, delivery.Delivery],
    meanwhile: str,
) -> None:
    """Review 2 of #5761 at 9664e928, finding 1: red before, they stayed registered and nothing delivered them. The
    common text is refused as a whole, and no notice runs twice. Those that are left wait together again, so they share
    the turn."""
    common, later = submitted_before_a_restart
    ends_turns(context, clock_)
    again: list[int] = []
    left = [0, 2]
    if meanwhile == "withdrawn":
        with context.journal.transaction() as db:
            assert guest_prompts.withdraw(db, SESSION_ID, NOTICES[1]) is True
    elif meanwhile == "handed over again":
        later.submit(SESSION_ID, NOTICES[1], "Notice 1.", shared=True)
        again = [1]
    else:
        left = [0, 1, 2]
    asked: dict[str, Any] = {"session_id": SESSION_ID, "prompt": common}
    first = {**asked, "answer_by": 0.0} if meanwhile == "answered too late" else asked
    set_state(context, "idle")
    together = written(context, {index: f"Notice {index}." for index in left})
    expected = [*(f"Notice {index}." for index in again), together]
    for body in (first, asked):  # the op of the hook; the second time nothing is left to deliver
        assert control_prompts.check(context, body) == {"accepted": False, "speaker": None}
        assert tui.submitted == [common, "A person asks.", *expected]
    taken = [body["prompt_id"] for body in journal(context) if body["state"] == "prompt_accepted"]
    assert taken == [PROMPT_ID, *(NOTICES[index] for index in (*again, *left))]


def test_kept_notices_wait_again_at_their_place_in_the_order_of_arrival(
    context: ControlContext, engine: delivery.Delivery, make: Callable[..., delivery.Delivery], tui: FakeTui
) -> None:
    """Review 2 of #5761 at 7d9fffc9, the hint: red before, notices queued again went behind every later arrival. They
    go behind the prompt in delivery, the ``first`` ones and earlier arrivals, and before a person's later prompt."""
    put(context, "idle")
    tui.hook, tui.on_enter = False, engine.close
    held(context, engine, *[(NOTICES[index], f"Notice {index}.", True) for index in range(3)])()
    register(context, "A person asks.", PROMPT_ID)
    register(context, "A later notice.", NOTICES[3])
    register(context, "Fix the conflict.", FIX_ID)
    later = make(spawn=lambda _work: None)
    for prompt_id, first in ((SECOND_ID, False), (NOTICES[1], False), (PROMPT_ID, False), (NOTICES[3], False)):
        later.submit(SESSION_ID, prompt_id, "x", first)
    later.submit(SESSION_ID, FIX_ID, "Fix the conflict.", first=True)
    for _look in range(2):
        control_prompts.startup(context)
        waiting = [prompt_id for prompt_id, _text in later._queues[SESSION_ID]]
        assert waiting == [SECOND_ID, FIX_ID, *NOTICES[:3], PROMPT_ID, NOTICES[3]]


@pytest.mark.parametrize("state", ["suspended", "agent_starting", "stopped"])
def test_notices_of_a_session_that_takes_no_input_wait_for_its_agent(
    context: ControlContext,
    engine: delivery.Delivery,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    clock_: Clock,
    *,
    state: str,
) -> None:
    """A restart finds the session at rest: queued at once they would be refused after the wait. They are queued once
    the resumed agent is ready."""
    put(context, "idle")
    tui.hook, tui.on_enter = False, engine.close
    held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))()
    later = make()
    set_state(context, state)
    if state != "agent_starting":
        control_prompts.startup(context)
    assert (later._queues, len(tui.submitted)) == ({}, 1)
    if state == "stopped":
        return
    set_state(context, "agent_starting")
    tools_listed(context)
    ends_turns(context, clock_)
    tui.hook, tui.on_enter = True, None
    assert later.watch_ready(SESSION_ID) is True
    assert tui.submitted == [written(context, {0: "One.", 1: "Two."})] * 2
    taken = [body for body in without_at(journal(context)) if body["state"] == "prompt_accepted"]
    assert taken == accepted(*NOTICES[:2])


@pytest.mark.parametrize("shared", [True, False])
def test_a_restart_before_the_text_is_typed_treats_a_shared_notice_as_every_other_prompt(
    context: ControlContext,
    engine: delivery.Delivery,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    shared: bool,
) -> None:
    """Review 2 of #5761 at caa99f0d, finding 4: the queue goes with the control process, the registration stays, and
    a hand-over once more types it - the mark changes none of that."""
    put(context, "working")
    held(context, engine, (NOTICES[0], "One.", shared))
    engine.close()
    later = make()
    set_state(context, "idle")
    assert registered(context, NOTICES[0])
    assert tui.submitted == []
    later.submit(SESSION_ID, NOTICES[0], "One.", shared=shared)
    assert tui.submitted == ["One."]
    assert without_at(journal(context)) == accepted(NOTICES[0])


def test_a_persons_prompt_with_the_common_text_keeps_its_own_turn(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    """Review 2 of #5761 at caa99f0d, finding 1, through the delivery: the person's prompt was registered first."""
    put(context, "idle")
    ends_turns(context, clock_)
    common = written(context, {0: "One.", 1: "Two."})
    register(context, common, PROMPT_ID)
    work = held(context, engine, (NOTICES[0], "One.", True), (NOTICES[1], "Two.", True))
    engine.submit(SESSION_ID, PROMPT_ID, common)
    work()
    assert tui.submitted == [common, common]
    assert without_at(journal(context)) == accepted(*NOTICES[:2], PROMPT_ID)


def test_a_prompt_of_the_form_of_a_common_text_that_is_never_accepted_is_refused_once(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """Such a prompt goes alone: there is nothing to part, so it is refused after the attempts every prompt has."""
    put(context, "idle")
    common = written(context, {0: "One.", 1: "Two."})

    def mixed() -> None:
        tui.text += " mixed"

    tui.on_enter = mixed
    held(context, engine, (PROMPT_ID, common, False))()
    assert tui.submitted == [f"{common} mixed"] * (delivery.RETRIES + 1)
    assert without_at(journal(context))[-1] == refused(PROMPT_ID)
    assert not registered(context, PROMPT_ID)


class ReadQueue(collections.deque[tuple[str, str]]):
    """A queue that counts the entries read from it."""

    read = 0

    def __iter__(self) -> Iterator[tuple[str, str]]:
        for item in super().__iter__():
            self.read += 1
            yield item


@pytest.mark.parametrize("withdrawn", [False, True])
def test_no_more_prompts_are_looked_at_than_one_turn_takes(
    context: ControlContext, engine: delivery.Delivery, monkeypatch: pytest.MonkeyPatch, withdrawn: bool
) -> None:
    """Review 2 of #5761 at 570c4e3c, finding 3: each look is a transaction, and the queue is read under the lock. Red
    before: the whole queue was copied, and a notice withdrawn meanwhile did not count."""
    put(context, "working")
    ids = [f"01a1ee56-5e00-7007-8f1b-340691d9a{number:03x}" for number in range(bundles.MEMBERS * 4)]
    held(context, engine, *[(prompt_id, "Look.", True) for prompt_id in ids])
    queue = engine._queues[SESSION_ID] = ReadQueue(engine._queues[SESSION_ID])
    looked: list[str] = []

    def used(_session_id: str, prompt_id: str) -> bool | None:
        looked.append(prompt_id)
        return None if withdrawn else False

    monkeypatch.setattr(engine, "_used", used)
    together = engine._together(SESSION_ID, ids[0], "Look.")
    assert [prompt_id for prompt_id, _text in together] == ids[: 1 if withdrawn else bundles.MEMBERS]
    assert looked == ids[1 : bundles.MEMBERS]
    assert queue.read == bundles.MEMBERS


def test_a_closed_delivery_leaves_the_queue(context: ControlContext, engine: delivery.Delivery, tui: FakeTui) -> None:
    put(context, "idle")
    register(context, "Hello.")
    engine.close()
    engine.submit(SESSION_ID, PROMPT_ID, "Hello.")
    assert tui.keys == []
    assert engine._queues == {}


def test_workers_run_in_threads_by_default(context: ControlContext, tui: FakeTui) -> None:
    put(context, "idle")
    register(context, "Threaded.")
    engine = delivery.Delivery(context, tui, poll=0.001)
    engine.submit(SESSION_ID, PROMPT_ID, "Threaded.")
    done = threading.Event()

    def finished() -> None:
        while engine._queues:
            done.wait(0.01)
        done.set()

    threading.Thread(target=finished, daemon=True).start()
    assert done.wait(10)
    assert tui.submitted == ["Threaded."]


# -------------------------------------------------------------------------------------------- interrupt


def test_interrupt_sends_escape_under_the_pane_lock(engine: delivery.Delivery, tui: FakeTui) -> None:
    engine.interrupt(SESSION_ID)
    assert tui.keys == [("Escape",)]
    assert engine.pane_lock(SESSION_ID) is engine.pane_lock(SESSION_ID)


def test_a_prompt_held_for_a_working_session_is_typed_shortly_after_an_interrupt(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, clock_: Clock
) -> None:
    """2026-12-02: the runner hands the next instruction to the guest while the session works; a person's interrupt
    ends the turn and the instruction goes in after ``INTERRUPT_SETTLE_SECONDS``, once."""
    put(context, "working")
    register(context, "Stopp. Nichts mehr bauen.")

    def interrupted(elapsed: float) -> None:
        if elapsed >= 3.0 and context.state.session(SESSION_ID).state == "working":  # type: ignore[union-attr]
            engine.interrupt(SESSION_ID)
            set_state(context, "idle")  # control.interrupt marks it idle

    clock_.on_sleep = interrupted
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Stopp. Nichts mehr bauen.")
    assert tui.submitted == ["Stopp. Nichts mehr bauen."]
    assert clock_.slept.count(delivery.INTERRUPT_SETTLE_SECONDS) == 1
    assert engine._interrupted == {}
    # an interrupt long ago does not hold a prompt back
    engine._interrupted[SESSION_ID] = context.journal.clock.now() - delivery.INTERRUPT_SETTLE_SECONDS
    assert not engine._settle(SESSION_ID)
    assert not engine._settle(SESSION_ID)


def test_a_prompt_held_for_a_working_session_that_a_pause_suspends_is_withdrawn_without_a_refusal(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui, clock_: Clock
) -> None:
    """A credit or model pause interrupts the working session and suspends it: the held prompt is neither typed into
    the paused session nor refused for good; its registration goes, and the runner hands it over again with the
    resume."""
    put(context, "working")
    register(context, "Weiter mit Schritt 2.")
    engine = make(wait_seconds=1.0)
    engine._queued.add((SESSION_ID, PROMPT_ID))  # queued by the registration (submit would run it inline here)

    def paused(elapsed: float) -> None:
        state = context.state.session(SESSION_ID).state  # type: ignore[union-attr]
        if elapsed >= 2.0 and state == "working":
            engine.interrupt(SESSION_ID)
            set_state(context, "idle")
        elif state == "idle":
            set_state(context, "suspended")  # the pause's suspend, within the settle time

    clock_.on_sleep = paused
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Weiter mit Schritt 2.")
    assert tui.submitted == []
    assert journal(context) == []  # no prompt_refused: the instruction is not ended
    assert not registered(context)
    assert (SESSION_ID, PROMPT_ID) not in engine._queued
    # a prompt that never waited for a working session is refused as before when the session stays suspended
    register(context, "Hallo.", SECOND_ID)
    assert not engine.deliver(SESSION_ID, SECOND_ID, "Hallo.")
    assert without_at(journal(context)) == [refused(SECOND_ID)]


def test_a_prompt_held_for_a_working_session_waits_for_a_slow_resume_after_a_pause(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui, clock_: Clock
) -> None:
    """The pause ends within the wait, but the resumed agent is still starting when the limit is over: the held prompt
    goes on waiting and is typed once the resumed agent is ready - neither refused nor dropped."""
    put(context, "working")
    register(context, "Weiter.")
    engine = make(wait_seconds=1.0)
    phases = [(1.0, "working", "idle"), (1.6, "idle", "suspended"), (1.8, "suspended", "agent_starting")]

    def pause_and_slow_resume(elapsed: float) -> None:
        state = context.state.session(SESSION_ID).state  # type: ignore[union-attr]
        for at, before, after in phases:
            if elapsed >= at and state == before:
                if before == "working":
                    engine.interrupt(SESSION_ID)
                set_state(context, after)
                return
        if elapsed >= 6.0 and state == "agent_starting":  # far beyond the 1 s limit
            set_state(context, "idle")

    clock_.on_sleep = pause_and_slow_resume
    assert engine.deliver(SESSION_ID, PROMPT_ID, "Weiter.")
    assert tui.submitted == ["Weiter."]
    assert sum(clock_.slept) >= 6.0
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"]


# -------------------------------------------------------------------------------------------- TUI ready


def test_the_tui_coming_up_moves_the_session_to_prompt_delivering(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "agent_starting", CLAUDE_ID)
    tools_listed(context)
    tui.box = False

    def paint(count: int) -> None:
        if count == 3:
            tui.box = True

    tui.on_capture = paint
    assert engine.watch_ready(SESSION_ID)
    assert without_at(journal(context)) == [{"state": "prompt_delivering", "claude_session_id": CLAUDE_ID}]
    session = context.state.session(SESSION_ID)
    assert session is not None
    assert session.state == "prompt_delivering"


def test_no_transition_when_the_prompt_was_taken_first(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "working")
    assert not engine.watch_ready(SESSION_ID)
    engine._delivering(SESSION_ID)
    engine._delivering("01a1ee56-5e00-7003-8f1b-340691d99fff")
    assert journal(context) == []
    assert tui.captures == 0


def test_a_slow_tui_is_watched_until_the_session_ends(
    context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui, clock_: Clock
) -> None:
    put(context, "agent_starting")
    tui.box = False
    engine = make(ready_seconds=0.2)

    def fail_late(elapsed: float) -> None:
        if elapsed > 3:
            set_state(context, "failed")

    clock_.on_sleep = fail_late
    assert not engine.watch_ready(SESSION_ID)
    # Every 50 ms at first, then once a second.
    assert clock_.slept[:4] == [0.05] * 4
    assert clock_.slept[-1] == 1.0
    assert journal(context) == []


def test_the_tui_alone_is_not_ready_the_tools_must_have_arrived(
    context: ControlContext,
    engine: delivery.Delivery,
    tui: FakeTui,
    clock_: Clock,
    session_manager: sessions.SessionManager,
) -> None:
    """HOT-09: the input box is visible at once, the tool server answers late; the session moves on only after the
    agent listed the tools, and then the initial prompt is the first thing typed."""
    put(context, "agent_starting")
    register(context, "Read the platform at once.")
    session_manager._deferred[SESSION_ID] = (PROMPT_ID, "Read the platform at once.")
    tui.box = True
    started: list[Callable[[], object]] = []
    engine.spawn = started.append

    def tools_late(elapsed: float) -> None:
        if elapsed >= 1.5 and not toolsready.ready(context, SESSION_ID):
            assert journal(context) == []  # nothing typed, no transition while the tools are missing
            assert tui.submitted == []
            tools_listed(context)
        session = context.state.session(SESSION_ID)
        if session is not None and session.state == "working":
            set_state(context, "idle")

    clock_.on_sleep = tools_late
    assert engine.watch_ready(SESSION_ID)
    assert kinds(context)[:2] == ["session.tools_ready", "session.state"]
    assert sum(clock_.slept) >= 1.5
    (worker,) = started
    worker()
    assert tui.submitted == ["Read the platform at once."]


def test_missing_tools_restart_the_agent_twice_then_fail_the_start(
    context: ControlContext,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    *,
    clock_: Clock,
    session_manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(context, "agent_starting")
    register(context, "Needs the platform.")
    session_manager._deferred[SESSION_ID] = (PROMPT_ID, "Needs the platform.")
    tui.box = True
    restarts: list[str] = []

    def restart(ctx: ControlContext, session_id: str) -> bool:
        restarts.append(session_id)
        return True

    monkeypatch.setattr(sessions, "restart_session", restart)
    engine = make(tools_seconds=2.0)
    for _ in range(2):
        clock_.slept.clear()
        assert not engine.watch_ready(SESSION_ID)
        assert sum(clock_.slept) == pytest.approx(2.0)
    assert restarts == [SESSION_ID, SESSION_ID]
    assert session_manager._deferred[SESSION_ID] == (PROMPT_ID, "Needs the platform.")  # still waiting
    assert journal(context) == []
    # the third time the start ends: failed, and the waiting prompt is refused, never typed
    assert not engine.watch_ready(SESSION_ID)
    assert restarts == [SESSION_ID, SESSION_ID]
    assert [(body["state"], body.get("reason")) for body in journal(context)] == [
        ("failed", "agent_start_failed"),
        ("prompt_refused", "delivery_failed"),
    ]
    assert tui.submitted == []
    records, _ = context.journal.read(after=0, limit=1000)
    errors = [record for record in records if record["kind"] == "guest.error"]
    assert [(record["session_id"], record["body"]) for record in errors] == [
        (SESSION_ID, {"code": "tools_unavailable"})
    ] * 3


def test_a_run_that_cannot_be_restarted_fails_at_once(
    context: ControlContext,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    session_manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(context, "agent_starting")
    monkeypatch.setattr(sessions, "restart_session", lambda ctx, session_id: False)
    assert not make(tools_seconds=1.0).watch_ready(SESSION_ID)
    assert [body["state"] for body in journal(context)] == ["failed"]


def test_the_restarts_count_again_after_a_start_that_got_its_tools(
    context: ControlContext,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    session_manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(context, "agent_starting")
    monkeypatch.setattr(sessions, "restart_session", lambda ctx, session_id: True)
    engine = make(tools_seconds=1.0)
    assert not engine.watch_ready(SESSION_ID)
    assert engine._restarts == {SESSION_ID: 1}
    tools_listed(context)
    assert engine.watch_ready(SESSION_ID)
    assert engine._restarts == {}


def test_a_journal_that_cannot_take_the_error_still_restarts(
    context: ControlContext,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(context, "agent_starting")
    monkeypatch.setattr(sessions, "restart_session", lambda ctx, session_id: True)

    def unavailable(*_args: object) -> int:
        raise JournalError("unavailable")

    monkeypatch.setattr(context.journal, "append", unavailable)
    assert not make(tools_seconds=1.0).watch_ready(SESSION_ID)


def test_a_closing_journal_ends_the_watch_without_an_error(
    context: ControlContext,
    make: Callable[..., delivery.Delivery],
    tui: FakeTui,
    session_manager: sessions.SessionManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(context, "agent_starting")

    def closing(ctx: ControlContext, session_id: str) -> bool:
        raise JournalError("unavailable")

    monkeypatch.setattr(sessions, "restart_session", closing)
    assert not make(tools_seconds=1.0).watch_ready(SESSION_ID)
    assert journal(context) == []


def test_a_session_taken_over_between_the_checks_is_not_moved(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(context, "agent_starting")
    tools_listed(context)
    monkeypatch.setattr(engine, "_delivering", lambda session_id: False)
    monkeypatch.setattr(sessions, "deferred_prompt", lambda ctx, session_id: None)
    assert not engine.watch_ready(SESSION_ID)


def test_close_ends_the_watch(context: ControlContext, make: Callable[..., delivery.Delivery], tui: FakeTui) -> None:
    put(context, "agent_starting")
    tui.box = False
    engine = make(sleep=None)
    engine.close()
    assert not engine.watch_ready(SESSION_ID)


# -------------------------------------------------------------------------------------------- with the session manager


@pytest.fixture
def session_manager(context: ControlContext, tmp_path: Any) -> Iterator[sessions.SessionManager]:
    runner = TmuxRunner()
    created = sessions.SessionManager(
        context=context,
        system=FakeSystem(),
        tmux=tmux.Tmux(socket=tmux.SOCKET, run=runner, scope=False),
        driver=ClaudeCodeDriver("2.1.330"),
        paths=sessions.Paths(meta_dir=str(tmp_path / "meta")),
    )
    sessions.install(context, created)
    try:
        yield created
    finally:
        created.close()


def test_the_deferred_initial_prompt_is_delivered_when_the_tui_is_up(
    context: ControlContext,
    engine: delivery.Delivery,
    tui: FakeTui,
    clock_: Clock,
    session_manager: sessions.SessionManager,
) -> None:
    put(context, "agent_starting")
    tools_listed(context)
    text = "A long initial prompt " * 10
    register(context, text)
    session_manager._deferred[SESSION_ID] = (PROMPT_ID, text)
    started: list[Callable[[], object]] = []
    engine.spawn = started.append
    engine.agent_starting(SESSION_ID)
    # The deferred prompt is registered and waits for the transition.
    started.pop(0)()
    assert [body["state"] for body in journal(context)] == ["prompt_delivering"]
    register(context, "Follow-up.", SECOND_ID)
    engine.submit(SESSION_ID, SECOND_ID, "Follow-up.")

    def stop_hook(elapsed: float) -> None:
        session = context.state.session(SESSION_ID)
        assert session is not None
        if session.state == "working":
            set_state(context, "idle")

    clock_.on_sleep = stop_hook
    (worker,) = started
    worker()
    assert [body["state"] for body in journal(context)] == ["prompt_delivering", "prompt_accepted", "prompt_accepted"]
    assert tui.submitted == [text, "Follow-up."]


def test_the_process_wide_delivery_uses_the_session_managers_tmux(
    context: ControlContext, session_manager: sessions.SessionManager
) -> None:
    created = delivery.manager(context)
    assert isinstance(created.pane, delivery.TmuxPane)
    assert created.pane.server is session_manager.tmux
    assert delivery.manager(context) is created


def test_the_prompts_route_registers_and_queues(
    context: ControlContext, control_client: ControlClient, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    reply = control_client.request(
        "POST", f"/v1/sessions/{SESSION_ID}/prompts", {"prompt_id": PROMPT_ID, "text": "Over the socket."}
    )
    assert (reply.status, reply.json()) == (200, {"state": "registered"})
    assert tui.submitted == ["Over the socket."]
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"]


def test_the_prompts_module_watches_every_start(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "agent_starting")
    tools_listed(context)
    watcher = control_prompts.SESSION_EVENTS["agent_starting"]
    assert watcher in sessions.session_events()["agent_starting"]
    tui.box = True
    watcher(context, SESSION_ID)
    assert [body["state"] for body in journal(context)] == ["prompt_delivering"]


# -------------------------------------------------------------------------------------------- tmux pane


@dataclass
class Recorder:
    codes: dict[str, int] = field(default_factory=dict)
    calls: list[tuple[list[str], dict[str, Any]]] = field(default_factory=list)

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), kwargs))
        sub = argv[3]
        return subprocess.CompletedProcess(argv, self.codes.get(sub, 0), "screen\n", "")


def test_tmux_pane_types_captures_and_pastes_through_the_root_socket() -> None:
    recorder = Recorder()
    pane = delivery.TmuxPane(tmux.Tmux(run=recorder, scope=False), run=recorder)
    pane.send_keys(NAME, "abc;", literal=True)
    pane.send_keys(NAME, "Enter")
    assert pane.capture(NAME) == "screen\n"
    pane.paste(NAME, "multi\nline")
    argvs = [argv for argv, _ in recorder.calls]
    socket = ["tmux", "-S", "/run/agent-guest/tmux.sock"]
    # before every key and every paste a mode a person's terminal left behind is ended (KONZEPT E-56)
    leave = [*socket, "if-shell", "-F", "-t", f"={NAME}:", "#{pane_in_mode}", f"send-keys -X -t ={NAME}: cancel"]
    assert argvs == [
        leave,
        [*socket, "send-keys", "-t", f"={NAME}:", "-l", "--", "abc;"],
        leave,
        [*socket, "send-keys", "-t", f"={NAME}:", "--", "Enter"],
        [*socket, "capture-pane", "-p", "-t", f"={NAME}:"],
        leave,
        [*socket, "load-buffer", "-b", f"p-{SESSION_ID}", "-"],
        [*socket, "paste-buffer", "-p", "-d", "-b", f"p-{SESSION_ID}", "-t", f"={NAME}:"],
    ]
    load, paste = recorder.calls[6][1], recorder.calls[7][1]
    assert load["input"] == "multi\nline"
    assert load["env"] == paste["env"] == tmux.CLIENT_ENV
    assert paste["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("failing", ["load-buffer", "paste-buffer"])
def test_tmux_pane_paste_failures_raise(failing: str) -> None:
    recorder = Recorder(codes={failing: 1})
    pane = delivery.TmuxPane(tmux.Tmux(run=recorder, scope=False), run=recorder)
    with pytest.raises(tmux.TmuxError, match=failing):
        pane.paste(NAME, "text")
    subcommands = [argv[3] for argv, _ in recorder.calls]
    # A loaded buffer is deleted when the paste fails: the text does not stay in the server's memory.
    loaded = ["load-buffer"] if failing == "load-buffer" else ["load-buffer", "paste-buffer", "delete-buffer"]
    expected = ["if-shell", *loaded]
    assert subcommands == expected


def test_a_pane_that_fails_while_the_input_is_emptied_still_refuses(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "Hello.")
    tui.put_back("left over")
    tui.fail["send_keys"] = tmux.TmuxError("gone")
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert without_at(journal(context)) == [refused()]


def test_a_prompt_accepted_after_the_acceptance_wait_is_neither_cleared_nor_refused(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    put(context, "idle")
    register(context, "Hello.")
    tui.hook = False

    def late(session_id: str, prompt_id: str, mark: int) -> bool:
        PromptRegistry(context.journal, context.state).check(SESSION_ID, "Hello.")
        return False

    engine._await_acceptance = late  # type: ignore[method-assign]
    assert not engine.deliver(SESSION_ID, PROMPT_ID, "Hello.")
    assert [body["state"] for body in journal(context)] == ["prompt_accepted"]
    assert tui.keys.count(("C-e", "C-u")) == 0


def test_the_delivery_marks_the_pane_while_it_writes(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """KONZEPT E-52: the hook refuses other text only while the delivery writes a registered prompt (from typing it
    until the hook decided); before and after it, and for a session nobody delivers to, nothing is marked."""
    put(context, "idle")
    text = "Explain the build."
    register(context, text)
    seen: list[bool] = []
    tui.on_enter = lambda: seen.append(delivery.delivering(context, SESSION_ID))
    assert not delivery.delivering(context, SESSION_ID)
    assert engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert seen == [True]
    assert not delivery.delivering(context, SESSION_ID)
    assert not engine._wait_ready("01a1ee56-5e00-7003-8f1b-340691d99fff", set())  # an unknown session takes nothing


def test_the_text_of_a_refused_prompt_is_not_taken_as_typed_text(
    context: ControlContext, engine: delivery.Delivery, tui: FakeTui
) -> None:
    """E-52 with a delivery that gave up: a hook Claude Code calls late for the text left in the TUI must not run the
    failed prompt as a turn of no platform prompt after the runner was told `delivery_failed`. The refusal holds for
    `WITHDRAWN_SECONDS` and only for that text in that session; other typed text is a turn as before."""
    put(context, "idle")
    tui.ignore_enters = 10
    text = "Stays in the input line."
    register(context, text)
    assert not engine.deliver(SESSION_ID, PROMPT_ID, text)
    assert without_at(journal(context)) == [refused()]
    other_session = "01a1ee56-5e00-7003-8f1b-340691d99fff"
    assert delivery.withdrawn(context, SESSION_ID, text)
    assert delivery.withdrawn(context, SESSION_ID, f"  {text}\n")  # the hook's text is normalised like a prompt
    assert not delivery.withdrawn(context, SESSION_ID, "Something else.")
    assert not delivery.withdrawn(context, SESSION_ID, None)
    assert not delivery.withdrawn(context, other_session, text)
    assert control_prompts.check(context, {"session_id": SESSION_ID, "prompt": text}) == {
        "accepted": False,
        "speaker": None,
    }
    assert control_prompts.check(context, {"session_id": SESSION_ID, "prompt": "Something else."})["accepted"]
    now = context.journal.clock.now()
    assert set(engine._withdrawn.values()) == {now + delivery.WITHDRAWN_SECONDS}
    engine._withdrawn = dict.fromkeys(engine._withdrawn, now)  # the time is up
    assert not delivery.withdrawn(context, SESSION_ID, text)
    assert engine._withdrawn == {}
