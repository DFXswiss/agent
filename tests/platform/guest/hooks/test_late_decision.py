"""HOT-51 stage 2 (ADR-371): a decision hook answers within ``DECISION_SECONDS`` even when the control process is held
up (the incidents of 2026-12-01: IO pressure on the VM, the control process answered after more than 10 s, the API
server answered ``503`` and the guest ended the sessions). What is not decided in time gets the closed answer; a late
decision ends the session only when the guest's state now contradicts what Claude Code got."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any, cast

import pytest

from agent_guest import hooks, server
from agent_guest.config import GuestConfig
from agent_guest.hooks import HookAddon, HookCall
from agent_guest.sandbox import settings
from agent_guest.schema import SchemaSet
from agent_guest.server import ApiContext
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.hooks.conftest import hook_body, tool_body
from tests.platform.guest.hooks.test_fail_closed import Control, handle
from tests.platform.guest.hooks.test_hooks import NOTICE

DEADLINE = 0.2
REAL_DEADLINE = hooks.DECISION_SECONDS


@pytest.fixture(autouse=True)
def short_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hooks, "DECISION_SECONDS", DEADLINE)


def eventually(check: Callable[[], bool]) -> None:
    """Wait for the worker that decides after the answer left (at most 5 s)."""
    deadline = time.monotonic() + 5
    while not check():
        assert time.monotonic() < deadline, "the worker did not finish"
        time.sleep(0.01)


def body_of(response: Any) -> Any:
    return json.loads(cast(bytes, response.body))


def failures(control: Control) -> int:
    return control.appended.count(("guest.error", {"code": "hook_handler_failed"}))


class Recording:
    """An addon that records its calls and returns `text`."""

    def __init__(self, events: frozenset[str], text: str | None = None, *, slow: Control | None = None) -> None:
        self.events, self.text, self.slow = events, text, slow
        self.calls: list[str] = []

    def handle(self, context: ApiContext, call: HookCall) -> str | None:
        if self.slow is not None:
            assert self.slow.release.wait(10)
        self.calls.append(call.event)
        return self.text


def test_a_late_tool_decision_is_denied_in_time_and_the_session_goes_on(
    guest_config: GuestConfig, schemas: SchemaSet
) -> None:
    control = Control(slow=("hook.pre_tool_use",))
    started = time.monotonic()
    response = handle(guest_config, schemas, control, "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert time.monotonic() - started < DEADLINE + 1
    assert (response.status, body_of(response)) == (200, hooks.closed_answer("PreToolUse"))
    control.release.set()
    eventually(lambda: failures(control) == 1)
    assert control.reported() == []  # the tool never ran: no reason to end the session


def test_a_prompt_accepted_after_claude_code_saw_it_blocked_ends_the_session(
    guest_config: GuestConfig, schemas: SchemaSet
) -> None:
    control = Control(slow=("prompt.check",))
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    control.release.set()
    eventually(lambda: control.reported() == [{"session_id": SESSION_ID, "event": "UserPromptSubmit"}])
    assert failures(control) == 1


def test_a_prompt_refused_late_leaves_the_session_alone(guest_config: GuestConfig, schemas: SchemaSet) -> None:
    control = Control(slow=("prompt.check",), answers={"prompt.check": {"accepted": False}})
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    control.release.set()
    eventually(lambda: control.done.is_set() and failures(control) == 1)
    assert control.reported() == []


@pytest.mark.parametrize("event", ["Stop", "StopFailure"])
def test_a_late_end_of_turn_is_answered_in_time_and_still_ends_the_turn(
    guest_config: GuestConfig, schemas: SchemaSet, event: str
) -> None:
    control = Control()
    idle = Recording(frozenset({"Stop", "StopFailure"}), slow=control)
    response = handle(guest_config, schemas, control, event, hook_body(event), addons=[("idle", cast(HookAddon, idle))])
    assert (response.status, body_of(response)) == (200, {})
    control.release.set()
    eventually(lambda: idle.calls == [event])  # the addon that ends the turn still ran
    assert control.reported() == []


def test_an_addon_of_a_decorated_answer_does_not_run_once_the_answer_left(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decision was in time, an addon was slow: Claude Code gets the decision without the texts; the slow addon's
    text is counted as lost, the next addon (which would consume a notice) does not run."""
    monkeypatch.setattr(hooks, "DECISION_SECONDS", 2.0)  # the decision itself is in time also on a loaded machine
    control = Control()
    slow = Recording(frozenset({"PreToolUse"}), NOTICE, slow=control)
    after = Recording(frozenset({"PreToolUse"}), NOTICE)
    addons = [("slow", cast(HookAddon, slow)), ("after", cast(HookAddon, after))]
    response = handle(guest_config, schemas, control, "PreToolUse", tool_body("PreToolUse", "Read", {}), addons=addons)
    assert body_of(response) == {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}
    control.release.set()
    eventually(lambda: failures(control) == 1)
    assert slow.calls == ["PreToolUse"]
    assert after.calls == []
    assert control.reported() == []


def test_a_decision_in_time_carries_the_addon_texts(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)  # in time also on a loaded test machine
    control = Control()
    addon = Recording(frozenset({"PreToolUse"}), NOTICE)
    body = tool_body("PreToolUse", "Read", {})
    response = handle(guest_config, schemas, control, "PreToolUse", body, addons=[("note", cast(HookAddon, addon))])
    assert body_of(response)["hookSpecificOutput"]["additionalContext"] == NOTICE
    assert failures(control) == 0
    assert control.reported() == []


def test_the_deadline_leaves_room_below_the_server_and_claude_code() -> None:
    assert REAL_DEADLINE < server.HANDLER_TIMEOUT < settings.HOOK_TIMEOUT_SECONDS - hooks.LATE_MARGIN_SECONDS
