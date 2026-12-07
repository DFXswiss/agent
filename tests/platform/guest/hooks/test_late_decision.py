"""HOT-51 stage 2 (ADR-371): a decision hook answers within ``DECISION_SECONDS`` even when the control process is held
up (the incidents of 2026-12-01 and 2026-12-02: IO pressure, large file transfers; the guest ended the sessions). What
is not decided in time gets the closed answer; a late
decision ends the session only when the guest's state now contradicts what Claude Code got."""

from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Any, cast

import pytest

from agent_guest import capacity, hooks, server
from agent_guest.apisock import NOT_SENT, SENT, ApiClient, ApiSockError
from agent_guest.config import GuestConfig
from agent_guest.hooks import HookAddon, HookCall
from agent_guest.routing import HttpError, Router
from agent_guest.sandbox import settings
from agent_guest.schema import SchemaSet
from agent_guest.server import ApiContext
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN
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


def reported_once(control: Control) -> bool:
    """The session was ended once, for its prompt."""
    return control.reported() == [{"session_id": SESSION_ID, "event": "UserPromptSubmit"}]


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
def test_a_slow_addon_of_a_turns_end_is_answered_in_time_and_still_ends_the_turn(
    guest_config: GuestConfig, schemas: SchemaSet, event: str
) -> None:
    control = Control()
    idle = Recording(frozenset({"Stop", "StopFailure"}), slow=control)
    response = handle(guest_config, schemas, control, event, hook_body(event), addons=[("idle", cast(HookAddon, idle))])
    assert (response.status, body_of(response)) == (200, {})
    control.release.set()
    eventually(lambda: idle.calls == [event])  # the addon that ends the turn still ran
    assert control.reported() == []


@pytest.mark.parametrize("event", ["Stop", "StopFailure"])
def test_a_late_decision_of_a_turns_end_still_ends_the_turn(
    guest_config: GuestConfig, schemas: SchemaSet, event: str
) -> None:
    """The record of the turn's end itself is late (the control process held up): `{}` in time, then the idle addon
    still ends the turn; the session goes on."""
    control = Control(slow=("journal.append",))
    idle = Recording(frozenset({"Stop", "StopFailure"}))
    response = handle(guest_config, schemas, control, event, hook_body(event), addons=[("idle", cast(HookAddon, idle))])
    assert (response.status, body_of(response)) == (200, {})
    control.release.set()
    eventually(lambda: idle.calls == [event])
    assert failures(control) == 1
    assert control.reported() == []


@pytest.mark.parametrize("event", ["Stop", "StopFailure"])
def test_a_turns_end_tries_the_control_process_again(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    """A short outage of the control process does not lose the turn's end (`TURN_RETRY_SECONDS`)."""
    waits: list[float] = []
    control = Control(fail=("session.resolve",))

    def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            control.fail = ()  # the control process is back

    monkeypatch.setattr(hooks, "SLEEP", wait)
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    idle = Recording(frozenset({"Stop", "StopFailure"}))
    response = handle(guest_config, schemas, control, event, hook_body(event), addons=[("idle", cast(HookAddon, idle))])
    assert (response.status, body_of(response)) == (200, {})
    assert waits == list(hooks.TURN_RETRY_SECONDS[:2])
    assert idle.calls == [event]
    assert control.reported() == []


class Overloaded(Control):
    """A control process busy with large file transfers of several sessions (the waves of 2026-12-02): its first
    answers to the session lookup, the record of a turn's end and `session.turn_ended` come after the client's own
    time, so each such call fails as sent but unanswered (`apisock.SENT`)."""

    def __init__(self, late: int) -> None:
        super().__init__()
        self.late = {"session.resolve": late, "session.hook": late, "session.turn_ended": late}

    def _late(self, name: str) -> None:
        if self.late.get(name, 0) > 0:
            self.late[name] -= 1
            raise ApiSockError("unavailable", [SENT])

    def resolve_session(self, token: str | None, peer_uid: int | None = None) -> dict[str, Any]:
        self._late("session.resolve")
        return super().resolve_session(token, peer_uid)

    def append(self, kind: str, body: dict[str, Any], session_id: str | None = None) -> int:
        if kind == "session.hook":
            self._late("session.hook")
        return super().append(kind, body, session_id)

    def call(self, op: str, args: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        self._late(op)
        return super().call(op, args, timeout)


class TurnEnded:
    """The idle addon's call of `session.turn_ended` against the control stand-in."""

    events = frozenset({"Stop", "StopFailure"})

    def __init__(self) -> None:
        self.ended: list[str] = []

    def handle(self, context: ApiContext, call: HookCall) -> str | None:
        context.control.call("session.turn_ended", {"session_id": call.session_id})
        self.ended.append(call.event)
        return None


@pytest.mark.parametrize("event", ["Stop", "StopFailure"])
def test_a_turns_end_survives_a_control_process_busy_with_file_transfers(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    """The case of 2026-12-02 08:03 CET: the control process answers after more than the client's time; the session
    lookup and the turn's end are tried again until it answers, the record is only counted - the turn is ended and
    the session is not ended."""
    monkeypatch.setattr(hooks, "SLEEP", lambda seconds: None)
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    late = len(hooks.TURN_RETRY_SECONDS)
    assert late == 5  # the whole window: a regression to fewer attempts fails here
    control = Overloaded(late=late)
    idle = TurnEnded()
    response = handle(guest_config, schemas, control, event, hook_body(event), addons=[("idle", cast(HookAddon, idle))])
    assert (response.status, body_of(response)) == (200, {})
    eventually(lambda: idle.ended == [event])
    assert control.reported() == []  # the session goes on
    assert control.late["session.turn_ended"] == 0  # every late answer was used up by the attempts
    assert [op for op, _ in control.calls].count("session.turn_ended") == 1  # then answered in time, once


def test_a_turns_end_whose_record_never_gets_through_still_ends_the_turn(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hooks, "SLEEP", lambda seconds: None)
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    control = Overloaded(late=0)
    control.late["session.hook"] = 99  # the record is sent but never answered in time
    idle = TurnEnded()
    handle(guest_config, schemas, control, "Stop", hook_body("Stop"), addons=[("idle", cast(HookAddon, idle))])
    eventually(lambda: idle.ended == ["Stop"])
    assert control.reported() == []
    assert failures(control) == 1
    assert control.late["session.hook"] == 98  # sent once, never repeated (it might have been written)


def test_a_call_that_reached_the_control_process_is_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_again` retries only a call that never reached the control process: one that was sent may have run (a repeat
    would record the turn's end twice)."""
    monkeypatch.setattr(hooks, "SLEEP", lambda seconds: None)
    calls: list[int] = []

    def sent() -> None:
        calls.append(1)
        raise ApiSockError("unavailable", [SENT])

    with pytest.raises(ApiSockError):
        hooks._again("Stop", sent)
    assert calls == [1]

    def unsent() -> str:
        calls.append(2)
        if calls.count(2) < 3:
            raise ApiSockError("unavailable")
        return "done"

    assert hooks._again("Stop", unsent) == "done"
    assert calls.count(2) == 3
    calls.clear()
    with pytest.raises(ApiSockError):
        hooks._again("PreToolUse", unsent)  # only a turn's end is tried again
    assert calls == [2]


def test_the_attempts_of_a_turns_end_stop_waiting_within_their_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each attempt itself waits up to `apisock.RECONNECT_SECONDS` for a control process that is away: the waits of
    `_again` stop once attempts and waits used `TURN_RETRY_BUDGET_SECONDS`, then one last attempt."""
    now = [0.0]
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    def away() -> None:
        now[0] += 10.0  # the attempt waited RECONNECT_SECONDS for the control process
        raise ApiSockError("unavailable", [NOT_SENT])

    monkeypatch.setattr(hooks, "MONOTONIC", lambda: now[0])
    monkeypatch.setattr(hooks, "SLEEP", sleep)
    with pytest.raises(ApiSockError):
        hooks._again("Stop", away)
    assert waits == [1.0, 2.0]  # 10 + 1 + 10 + 2 + 10 = 33 s: past the 31 s, no further wait
    assert now[0] == 43.0  # the last attempt after it

    def at_once() -> None:
        raise ApiSockError("unavailable", [NOT_SENT])

    now[0], waits[:] = 0.0, []
    with pytest.raises(ApiSockError):
        hooks._again("Stop", at_once)
    assert waits == list(hooks.TURN_RETRY_SECONDS)  # attempts that fail at once keep every wait

    def slow() -> None:
        now[0] += 15.0  # the control process is there but busy: the request left and got no answer in time
        raise ApiSockError("unavailable", [SENT])

    now[0], waits[:] = 0.0, []
    with pytest.raises(ApiSockError):
        hooks._again("Stop", slow, repeatable=True)
    assert waits == list(hooks.TURN_RETRY_SECONDS)  # a slow control process keeps every wait (HOT-51 stage 2)
    assert now[0] == 6 * 15.0 + sum(hooks.TURN_RETRY_SECONDS)


def test_a_prompt_check_that_never_reached_the_control_process_leaves_the_session_alone(
    guest_config: GuestConfig, schemas: SchemaSet
) -> None:
    """The control process stayed away longer than the wait for it: the check was never sent, nothing was accepted,
    Claude Code has its `block` - like a refusal, the session goes on. A check that was sent may have accepted the
    prompt: that session still ends, and so does one whose check the control process answered `unavailable` itself
    (an error after the acceptance was committed)."""
    control = Control(unsent=("prompt.check",))
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    eventually(lambda: failures(control) == 1)
    assert control.reported() == []

    for other in (Control(sent=("prompt.check",)), Control(fail=("prompt.check",))):
        handle(guest_config, schemas, other, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
        eventually(partial(reported_once, other))


def test_a_turns_end_without_any_control_process_answers_in_time(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hooks, "SLEEP", lambda seconds: None)
    control = Control(fail=("session.resolve",))
    response = handle(guest_config, schemas, control, "Stop", hook_body("Stop"))
    assert (response.status, body_of(response)) == (200, {})


def test_an_answer_that_left_late_is_reported_once_the_session_is_known(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This process itself was held up past Claude Code's hook time before the worker even named the session: the
    worker reports it as soon as it does (Claude Code may have gone on without the decision)."""
    monkeypatch.setattr(hooks, "HOOK_TIMEOUT_SECONDS", hooks.LATE_MARGIN_SECONDS)  # every answer counts as late
    control = Control(slow=("session.resolve",))
    response = handle(guest_config, schemas, control, "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert body_of(response) == hooks.closed_answer("PreToolUse")
    assert control.reported() == []  # the session is not known yet
    control.release.set()
    eventually(lambda: control.reported() == [{"session_id": SESSION_ID, "event": "PreToolUse"}])


def test_when_every_worker_is_busy_a_tool_call_is_denied_at_once(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hooks, "WORKERS", 1)
    monkeypatch.setattr(hooks, "_WORKERS", hooks._Workers())
    control = Control(slow=("hook.pre_tool_use",))
    first = handle(guest_config, schemas, control, "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert body_of(first) == hooks.closed_answer("PreToolUse")  # its worker still waits for the decision
    started = time.monotonic()
    second = handle(guest_config, schemas, control, "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert time.monotonic() - started < 1.0  # at once, without a worker (no wait for the deadline)
    assert body_of(second) == hooks.closed_answer("PreToolUse")
    assert [op for op, _ in control.calls].count("hook.pre_tool_use") == 1  # the second call was never decided
    control.release.set()
    eventually(control.done.is_set)


def test_the_router_answers_closed_when_even_its_own_time_passed(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API process stalls past the server's `HANDLER_TIMEOUT` before the deadline's answer: the router sends the
    closed answer."""
    monkeypatch.setattr(hooks, "DECISION_SECONDS", 5.0)
    control = Control(slow=("hook.pre_tool_use",))
    context = ApiContext(config=guest_config, schemas=schemas, control=cast(ApiClient, control))
    api = server.ApiHttpServer(replace(guest_config, api_port=0), Router(hooks.routes([])), context)
    api.handler_timeout = 0.3
    serving = threading.Thread(target=api.serve_forever, args=(0.05,), daemon=True)
    serving.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", api.server_address[1], timeout=30)
        body = json.dumps(tool_body("PreToolUse", "Read", {})).encode()
        connection.request("POST", "/hooks/PreToolUse", body=body, headers={"Authorization": f"Bearer {SESSION_TOKEN}"})
        answer = connection.getresponse()
        status, payload = answer.status, json.loads(answer.read())
        connection.close()
        assert (status, payload) == (200, hooks.closed_answer("PreToolUse"))
    finally:
        control.release.set()
        api.shutdown()
        api.server_close()


def test_once_the_closed_answer_left_no_tool_decision_is_asked_for(
    guest_config: GuestConfig, schemas: SchemaSet
) -> None:
    """The session was named only after the deadline: no `hook.pre_tool_use` op is sent any more (no question, no
    decision Claude Code would not get); the deny Claude Code got is journaled."""
    control = Control(slow=("session.resolve",))
    response = handle(guest_config, schemas, control, "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert body_of(response) == hooks.closed_answer("PreToolUse")
    control.release.set()
    eventually(lambda: any(kind == "session.hook" for kind, _ in control.appended))
    assert [op for op, _ in control.calls if op == "hook.pre_tool_use"] == []
    (record,) = [body for kind, body in control.appended if kind == "session.hook"]
    assert (record["decision"], record["rule"]) == ("deny", 4)
    assert control.reported() == []


def test_once_the_closed_answer_left_a_prompt_check_is_the_refusal(
    guest_config: GuestConfig, schemas: SchemaSet
) -> None:
    control = Control(slow=("session.resolve",), answers={"prompt.check": {"accepted": False}})
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    control.release.set()
    eventually(lambda: any(op == "prompt.check" for op, _ in control.calls))
    ((_, args),) = [(op, args) for op, args in control.calls if op == "prompt.check"]
    assert args["prompt"] is None  # the refusal: the registered prompt stays unused and is delivered again
    assert "answer_by" in args


def test_a_refusal_that_gets_no_answer_leaves_the_session_alone(guest_config: GuestConfig, schemas: SchemaSet) -> None:
    """The control process is overloaded: the session is named after the deadline and the refusal itself gets no
    answer in time. The refusal can accept nothing and Claude Code has its `block`: counted, the session goes on."""
    control = Control(slow=("session.resolve",), fail=("prompt.check",))
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    control.release.set()
    eventually(lambda: failures(control) == 1)
    time.sleep(0.2)  # a report would follow the count on the worker's thread at once
    ((_, args),) = [(op, args) for op, args in control.calls if op == "prompt.check"]
    assert args["prompt"] is None
    assert control.reported() == []


def test_a_request_held_up_past_the_routers_time_answers_closed_and_reports_an_accepted_prompt(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request's own thread overran the router's time (which may have sent the closed answer itself): it sends
    the closed answer too, and a prompt the control process accepted meanwhile is reported (Claude Code saw `block`)."""
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    monkeypatch.setattr(hooks, "ROUTER_SECONDS", 0.0)  # simulates the overrun
    control = Control()
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    eventually(lambda: control.reported() == [{"session_id": SESSION_ID, "event": "UserPromptSubmit"}])


def test_a_worker_that_cannot_start_answers_closed_and_frees_its_slot(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hooks, "WORKERS", 1)
    monkeypatch.setattr(hooks, "_WORKERS", hooks._Workers())

    class Broken:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading, "Thread", Broken)
        response = handle(guest_config, schemas, Control(), "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert (response.status, body_of(response)) == (200, hooks.closed_answer("PreToolUse"))
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    again = handle(guest_config, schemas, Control(), "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert body_of(again)["hookSpecificOutput"]["permissionDecision"] == "allow"  # the slot was freed


def test_with_every_handler_busy_the_router_answers_a_tool_call_closed(
    guest_config: GuestConfig, schemas: SchemaSet
) -> None:
    """All of the server's handler slots are taken (model and MCP requests, slow hooks): a `PreToolUse` gets `deny`,
    the closed answer: the tool does not run."""
    context = ApiContext(config=guest_config, schemas=schemas, control=cast(ApiClient, Control()))
    api = server.ApiHttpServer(replace(guest_config, api_port=0), Router(hooks.routes([])), context)
    while api.handler_slots.acquire(blocking=False):
        pass
    serving = threading.Thread(target=api.serve_forever, args=(0.05,), daemon=True)
    serving.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", api.server_address[1], timeout=30)
        body = json.dumps(tool_body("PreToolUse", "Read", {})).encode()
        connection.request("POST", "/hooks/PreToolUse", body=body, headers={"Authorization": f"Bearer {SESSION_TOKEN}"})
        answer = connection.getresponse()
        status, payload = answer.status, json.loads(answer.read())
        connection.close()
        assert (status, payload) == (200, hooks.closed_answer("PreToolUse"))
    finally:
        api.shutdown()
        api.server_close()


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


def test_a_decision_after_eleven_seconds_never_lets_the_tool_run(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the real limits through the real API server: the control process decides a `PreToolUse` only after 11 s.
    Claude Code gets the closed `deny` in time, so the tool does not run; the late `allow` changes nothing and the
    session goes on."""
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    control = Control(slow=("hook.pre_tool_use",))
    context = ApiContext(config=guest_config, schemas=schemas, control=cast(ApiClient, control))
    api = server.ApiHttpServer(replace(guest_config, api_port=0), Router(hooks.routes([])), context)
    assert api.handler_timeout == server.HANDLER_TIMEOUT == 10.0
    serving = threading.Thread(target=api.serve_forever, args=(0.05,), daemon=True)
    serving.start()
    decided = threading.Timer(11.0, control.release.set)  # the decision comes after 11 s
    try:
        started = time.monotonic()
        decided.start()
        connection = http.client.HTTPConnection("127.0.0.1", api.server_address[1], timeout=30)
        body = json.dumps(tool_body("PreToolUse", "Bash", {"command": "rm -rf /work"})).encode()
        connection.request("POST", "/hooks/PreToolUse", body=body, headers={"Authorization": f"Bearer {SESSION_TOKEN}"})
        answer = connection.getresponse()
        status, payload = answer.status, json.loads(answer.read())
        elapsed = time.monotonic() - started
        connection.close()
        assert status == 200
        assert payload == hooks.closed_answer("PreToolUse")
        assert payload["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert REAL_DEADLINE <= elapsed < server.HANDLER_TIMEOUT
        assert not control.done.is_set()  # the answer left before the decision
        eventually(lambda: control.done.is_set() and failures(control) == 1)
        assert control.reported() == []  # the tool never ran: the session goes on
    finally:
        decided.cancel()
        control.release.set()
        api.shutdown()
        api.server_close()


def test_a_request_held_up_before_anything_was_decided_sends_the_closed_answer_and_reports_nothing(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request's own thread overran the router's time while the session was not even named: the closed answer,
    no decision to treat as late; the worker then only refuses the prompt (Claude Code saw `block`)."""
    monkeypatch.setattr(hooks, "ROUTER_SECONDS", 0.0)
    control = Control(slow=("session.resolve",), answers={"prompt.check": {"accepted": False}})
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    control.release.set()
    eventually(lambda: failures(control) == 1)
    ((_, args),) = [(op, args) for op, args in control.calls if op == "prompt.check"]
    assert args["prompt"] is None
    assert control.reported() == []


def test_a_late_accepted_prompt_whose_report_never_gets_through_is_logged(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report that ends the session is tried after each wait of `TURN_RETRY_SECONDS` and logged when the control
    process never takes it."""
    waits: list[float] = []
    monkeypatch.setattr(hooks, "SLEEP", waits.append)
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    monkeypatch.setattr(hooks, "ROUTER_SECONDS", 0.0)
    control = Control(fail=("session.hook_failed",))
    response = handle(guest_config, schemas, control, "UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"))
    assert body_of(response) == hooks.closed_answer("UserPromptSubmit")
    attempts = len(hooks.TURN_RETRY_SECONDS) + 1
    eventually(lambda: len(control.reported()) == attempts)
    errors: list[str] = []

    def logged() -> bool:
        errors.append(capsys.readouterr().err)
        return "a late accepted prompt could not be reported" in "".join(errors)

    eventually(logged)
    assert waits == list(hooks.TURN_RETRY_SECONDS)


def test_workers_that_cannot_be_measured_answer_closed(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bound of the workers is measured on the VM; when that fails, a decision hook gets its closed answer (a turn's
    end its `{}`), never `503`, and nothing is decided."""
    monkeypatch.setattr(hooks, "WORKERS", None)
    monkeypatch.setattr(hooks, "_WORKERS", hooks._Workers())

    def unreadable() -> Any:
        raise OSError("the cgroup files cannot be read")

    monkeypatch.setattr(capacity, "measured", unreadable)
    control = Control()
    tool = handle(guest_config, schemas, control, "PreToolUse", tool_body("PreToolUse", "Read", {}))
    assert (tool.status, body_of(tool)) == (200, hooks.closed_answer("PreToolUse"))
    end = handle(guest_config, schemas, control, "Stop", hook_body("Stop"))
    assert (end.status, body_of(end)) == (200, {})
    assert control.calls == []
    assert control.appended == []
    assert capsys.readouterr().err.count("workers unavailable") == 2


class NoThread:
    """`threading.Thread` of a process that can start no further thread."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def start(self) -> None:
        raise RuntimeError("can't start new thread")


def test_a_turns_end_is_worked_without_a_free_worker(
    guest_config: GuestConfig, schemas: SchemaSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every worker is busy: a turn's end is still worked (its addon ends the turn) on a thread outside the bound, which
    gives back no slot it did not take; when not even that thread starts, it gets its `{}` at once."""
    monkeypatch.setattr(hooks, "DECISION_SECONDS", REAL_DEADLINE)
    monkeypatch.setattr(hooks, "WORKERS", 1)
    monkeypatch.setattr(hooks, "_WORKERS", hooks._Workers())
    pool = hooks._WORKERS.slots()
    assert pool.acquire(blocking=False)  # the one worker is busy
    try:
        control = Control()
        idle = Recording(frozenset({"Stop"}))
        addons = [("idle", cast(HookAddon, idle))]
        response = handle(guest_config, schemas, control, "Stop", hook_body("Stop"), addons=addons)
        assert (response.status, body_of(response)) == (200, {})
        eventually(lambda: idle.calls == ["Stop"])
        assert not pool.acquire(blocking=False)  # still busy: nothing was given back
        with monkeypatch.context() as patch:
            patch.setattr(threading, "Thread", NoThread)
            again = handle(guest_config, schemas, control, "Stop", hook_body("Stop"), addons=addons)
        assert (again.status, body_of(again)) == (200, {})
        assert idle.calls == ["Stop"]
        assert not pool.acquire(blocking=False)
    finally:
        pool.release()


class CrashingClient(Control):
    """A control client that fails with an error of its own (no `ApiSockError`): on the session lookup, or on the
    record of a hook."""

    def __init__(self, *, on: str) -> None:
        super().__init__()
        self.on = on

    def resolve_session(self, token: str | None, peer_uid: int | None = None) -> dict[str, Any]:
        if self.on == "resolve":
            raise RuntimeError("broken client")
        return super().resolve_session(token, peer_uid)

    def append(self, kind: str, body: dict[str, Any], session_id: str | None = None) -> int:
        if self.on == "append" and kind == "session.hook":
            raise RuntimeError("broken client")
        return super().append(kind, body, session_id)


@pytest.mark.parametrize(
    ("event", "body", "answer"),
    [
        ("PreToolUse", tool_body("PreToolUse", "Read", {}), hooks.closed_answer("PreToolUse")),
        ("UserPromptSubmit", hook_body("UserPromptSubmit", prompt="x"), hooks.closed_answer("UserPromptSubmit")),
        ("Stop", hook_body("Stop"), {}),
    ],
)
def test_an_unexpected_error_before_the_session_is_known_is_answered_closed(
    guest_config: GuestConfig,
    schemas: SchemaSet,
    capsys: pytest.CaptureFixture[str],
    *,
    event: str,
    body: dict[str, Any],
    answer: dict[str, Any],
) -> None:
    """The worker never leaves the request without an answer: the closed one (a turn's end: `{}`), logged."""
    response = handle(guest_config, schemas, CrashingClient(on="resolve"), event, body)
    assert (response.status, body_of(response)) == (200, answer)
    assert f"hook {event} failed" in capsys.readouterr().err


def test_an_unexpected_error_of_a_turns_end_is_answered_empty_and_reported(
    guest_config: GuestConfig, schemas: SchemaSet, capsys: pytest.CaptureFixture[str]
) -> None:
    """The record of the turn's end fails with an error that is no outage: Claude Code gets its `{}` and the session is
    reported (its turn's state is unknown)."""
    control = CrashingClient(on="append")
    response = handle(guest_config, schemas, control, "Stop", hook_body("Stop"))
    assert (response.status, body_of(response)) == (200, {})
    eventually(lambda: control.reported() == [{"session_id": SESSION_ID, "event": "Stop"}])
    assert "hook Stop failed" in capsys.readouterr().err


def test_another_hook_without_the_control_process_is_unavailable(guest_config: GuestConfig, schemas: SchemaSet) -> None:
    """A hook without a decision and without a turn's end (here `Notification`) gets `503` when the session cannot be
    looked up."""
    with pytest.raises(HttpError) as error:
        handle(guest_config, schemas, Control(fail=("session.resolve",)), "Notification", hook_body("Notification"))
    assert error.value.code == "unavailable"


def test_the_deadline_leaves_room_below_the_server_and_claude_code() -> None:
    assert REAL_DEADLINE < server.HANDLER_TIMEOUT < settings.HOOK_TIMEOUT_SECONDS - hooks.LATE_MARGIN_SECONDS
