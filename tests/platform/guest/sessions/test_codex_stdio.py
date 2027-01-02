"""Hermetic boundary tests for the isolated Codex app-server stdio adapter."""

from __future__ import annotations

import json
import queue
import threading
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

import pytest

import agent_guest.codex_stdio as codex
from agent_guest import antigravity_runtime
from agent_guest.codex_stdio import (
    APPROVAL_POLICY,
    CLIENT_NAME,
    CLIENT_VERSION,
    MAX_LINE,
    MAX_PROMPT,
    MODEL_PROVIDER,
    SANDBOX_MODE,
    CodexStdioSession,
    FailureCode,
    ProtocolFailure,
    ThreadConfig,
)
from agent_guest.codex_terminal import Tap
from agent_guest.policy import STOP_ERRORS, Policy

THREAD = "thread-1"
TURN_1 = "turn-1"
TURN_2 = "turn-2"
CONFIG = ThreadConfig(model_id="gpt-safe", workspace="/srv/sessions/example/work")
INITIALIZE = {
    "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
    "capabilities": {"experimentalApi": True},
}
"""What the guest announces: itself, and the capability the session's terminal client needs on the connection it reads
(`agent_guest.codex_terminal`)."""


def encoded(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode() + b"\n"


def response(request_id: int, result: object) -> bytes:
    return encoded({"id": request_id, "result": result})


def delta(thread_id: str, turn_id: str, text: object) -> bytes:
    return encoded(
        {
            "method": "item/agentMessage/delta",
            "params": {"threadId": thread_id, "turnId": turn_id, "delta": text},
        }
    )


def completed(thread_id: str, turn_id: str, status: str = "completed") -> bytes:
    return encoded(
        {
            "method": "turn/completed",
            "params": {"threadId": thread_id, "turn": {"id": turn_id, "status": status}},
        }
    )


class FakeTransport:
    """In-repository byte transport: chunks, failures and blocking reads, without a child process."""

    def __init__(
        self,
        items: Iterable[object] = (),
        *,
        fail_write_at: set[int] | None = None,
        close_error: bool = False,
        blocking: bool = False,
        before_read: Callable[[bytes], None] | None = None,
    ) -> None:
        self.items = deque(items)
        self.feed_queue: queue.Queue[object] = queue.Queue()
        self.writes: list[bytes] = []
        self.fail_write_at = fail_write_at or set()
        self.close_error = close_error
        self.blocking = blocking
        self.before_read = before_read
        self.waiting = threading.Event()
        self.closed = 0

    def write(self, data: bytes) -> None:
        number = len(self.writes) + 1
        if number in self.fail_write_at:
            raise BrokenPipeError
        self.writes.append(data)

    def read(self, size: int, timeout: float) -> bytes:
        if self.items:
            item = self.items.popleft()
        elif self.blocking:
            self.waiting.set()
            try:
                item = self.feed_queue.get(timeout=min(timeout, 2.0))
            except queue.Empty as exc:
                raise TimeoutError from exc
        else:
            raise TimeoutError
        if isinstance(item, BaseException):
            raise item
        if not isinstance(item, bytes):
            return item  # type: ignore[return-value]
        if self.before_read is not None:
            self.before_read(item)
        if len(item) > size:
            self.items.appendleft(item[size:])
            return item[:size]
        return item

    def feed(self, *items: object) -> None:
        for item in items:
            self.feed_queue.put(item)

    def close(self) -> None:
        self.closed += 1
        if self.close_error:
            raise OSError

    def messages(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.writes]


def opening(*between: bytes, thread_id: str = THREAD) -> list[bytes]:
    return [response(1, {"capabilities": {}}), *between, response(2, {"thread": {"id": thread_id}})]


def opened(transport: FakeTransport, **changes: Any) -> CodexStdioSession:
    session = CodexStdioSession(transport, changes.pop("config", CONFIG), **changes)
    assert session.start().thread_id == THREAD
    return session


def code(value: ProtocolFailure | None) -> FailureCode | None:
    return None if value is None else value.code


def test_two_sequential_prompts_share_one_thread_and_stream_ordered_normalized_output() -> None:
    server_request = {
        "id": "approval-1",
        "method": "item/commandExecution/requestApproval",
        "params": {"command": "do not reflect me", "secret": "hidden"},
    }
    transport = FakeTransport(
        [
            *opening(encoded(server_request)),
            response(3, {"turn": {"id": TURN_1}}),
            delta("stray-thread", TURN_1, "ignored"),
            delta(THREAD, "stray-turn", "ignored"),
            delta(THREAD, TURN_1, "first "),
            delta(THREAD, TURN_1, "answer"),
            completed(THREAD, TURN_1),
            completed(THREAD, TURN_1),  # duplicate/out-of-order notification before the next response
            response(999, {"turn": {"id": "stray"}}),
            response(4, {"turn": {"id": TURN_2}}),
            delta(THREAD, TURN_2, "follow-up"),
            completed(THREAD, TURN_2),
        ]
    )
    session = CodexStdioSession(transport, CONFIG)

    first_open = session.start()
    second_open = session.start()
    chunks: list[str] = []
    first = session.turn("prompt-1", "first prompt", chunks.append)
    second = session.turn("prompt-2", "second prompt", chunks.append)

    assert first_open.thread_id == second_open.thread_id == THREAD
    assert not first_open.replayed
    assert second_open.replayed
    assert (first.turn_id, second.turn_id) == (TURN_1, TURN_2)
    assert first.record is not None
    assert second.record is not None
    assert first.record.body == {
        "message_id": TURN_1,
        "role": "assistant",
        "text": "first answer",
        "turn": 1,
        "stop_reason": "completed",
    }
    assert second.record.body["text"] == "follow-up"
    assert second.record.body["turn"] == 2
    assert chunks == ["first ", "answer", "follow-up"]

    messages = transport.messages()
    assert messages[:2] == [
        {"id": 1, "method": "initialize", "params": INITIALIZE},
        {"method": "initialized"},
    ]
    assert {
        "id": "approval-1",
        "error": {"code": codex.UNSUPPORTED_CODE, "message": codex.UNSUPPORTED_MESSAGE},
    } in messages
    thread_start = next(message for message in messages if message.get("method") == "thread/start")
    assert thread_start["params"] == {
        "model": CONFIG.model_id,
        "modelProvider": MODEL_PROVIDER,
        "cwd": CONFIG.workspace,
        "approvalPolicy": APPROVAL_POLICY,
        "sandbox": SANDBOX_MODE,
    }
    assert "hidden" not in json.dumps(messages)
    starts = [message for message in messages if message.get("method") == "turn/start"]
    assert [message["params"]["threadId"] for message in starts] == [THREAD, THREAD]
    assert starts[0]["params"]["input"] == [{"type": "text", "text": "first prompt", "text_elements": []}]


def test_prompt_replay_and_conflict_never_dispatch_a_second_turn() -> None:
    transport = FakeTransport(
        [*opening(), response(3, {"turn": {"id": TURN_1}}), delta(THREAD, TURN_1, "ok"), completed(THREAD, TURN_1)]
    )
    session = opened(transport)
    calls: list[str] = []
    first = session.turn("same-id", "same text", calls.append)
    count = len(transport.writes)

    replay = session.turn("same-id", "same text", calls.append)
    conflict = session.turn("same-id", "different text", calls.append)

    assert first.record == replay.record
    assert replay.replayed
    assert code(conflict.failure) == FailureCode.PROMPT_CONFLICT
    assert conflict.replayed
    assert len(transport.writes) == count
    assert calls == ["ok"]


def test_a_long_session_forgets_the_oldest_replay_and_never_refuses_a_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """More prompts than `REMEMBERED_PROMPTS` all run: the oldest outcome is forgotten for a new one, never the
    running turn's, and the newest still replays."""
    monkeypatch.setattr(codex, "REMEMBERED_PROMPTS", 2)
    turns = ("turn-a", "turn-b", "turn-c")
    transport = FakeTransport(
        [
            *opening(),
            *[
                item
                for index, turn in enumerate(turns)
                for item in (
                    response(3 + index, {"turn": {"id": turn}}),
                    delta(THREAD, turn, turn),
                    completed(THREAD, turn),
                )
            ],
        ]
    )
    session = opened(transport)
    results = [session.turn(f"p-{index}", f"text {index}") for index in range(3)]
    assert [code(result.failure) for result in results] == [None, None, None]
    assert list(session._prompts) == ["p-1", "p-2"]
    assert session.turn("p-2", "text 2").replayed
    # with no room at all the running turn's own placeholder is the only outcome kept
    monkeypatch.setattr(codex, "REMEMBERED_PROMPTS", 0)
    session._prompts.clear()
    session._remember("p-9", ("digest", results[0]))
    assert list(session._prompts) == ["p-9"]


def test_interrupt_is_sent_once_and_an_interrupted_turn_does_not_close_the_thread() -> None:
    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}})], blocking=True)
    session = opened(transport)
    result: list[Any] = []
    worker = threading.Thread(target=lambda: result.append(session.turn("prompt", "wait", None)))
    worker.start()
    assert transport.waiting.wait(2)

    first = session.interrupt()
    again = session.interrupt()
    transport.feed(response(first.request_id or 0, {}), completed(THREAD, TURN_1, "interrupted"))
    worker.join(2)

    assert not worker.is_alive()
    assert first.sent
    assert not first.replayed
    assert again.sent
    assert again.replayed
    assert again.request_id == first.request_id
    assert code(result[0].failure) == FailureCode.INTERRUPTED
    assert session._thread_id == THREAD
    assert transport.closed == 0


@pytest.mark.parametrize(
    ("config", "timeout"),
    [
        (ThreadConfig(" bad", CONFIG.workspace), 1.0),
        (ThreadConfig(3, CONFIG.workspace), 1.0),  # type: ignore[arg-type]
        (ThreadConfig("gpt-safe", "relative"), 1.0),
        (ThreadConfig("gpt-safe", 3), 1.0),  # type: ignore[arg-type]
        (ThreadConfig("gpt-safe", "/srv/nul\x00path"), 1.0),
        (ThreadConfig("gpt-safe", "/srv/../escape"), 1.0),
        (ThreadConfig("gpt-safe", CONFIG.workspace, ""), 1.0),
        (ThreadConfig("gpt-safe", CONFIG.workspace, "nul\x00text"), 1.0),
        (ThreadConfig("gpt-safe", CONFIG.workspace, 3), 1.0),  # type: ignore[arg-type]
        (ThreadConfig("gpt-safe", CONFIG.workspace, resume_thread_id="bad id"), 1.0),
        (ThreadConfig("gpt-safe", CONFIG.workspace, resume_thread_id=3), 1.0),  # type: ignore[arg-type]
        (CONFIG, 0),
        (CONFIG, True),
        (CONFIG, float("nan")),
        (CONFIG, float("inf")),
    ],
)
def test_invalid_configuration_is_typed_and_replayed(config: ThreadConfig, timeout: float) -> None:
    transport = FakeTransport()
    session = CodexStdioSession(transport, config, timeout=timeout)
    first = session.start()
    second = session.start()
    assert code(first.failure) == FailureCode.INVALID_CONFIGURATION
    assert second.replayed
    assert second.failure == first.failure
    assert transport.writes == []
    assert transport.closed == 0


def test_a_resume_sends_exactly_the_messages_the_pinned_version_accepts() -> None:
    """The owner's decision of 2026-12-14 (ADR-1027): a resumed or restored session of the second program continues
    its thread (`thread/resume`) with the same fixed provider, approvals, sandbox, model and instructions as a new
    thread - never under those its rollout recorded - and never starts a new one. Review 2 of #1072, probe of 0.166.0:
    the pinned version finds the rollout by the thread ID alone, so the resume names only the thread, never a `path` -
    the exact messages are pinned here."""
    config = ThreadConfig(CONFIG.model_id, CONFIG.workspace, "fixed harness", resume_thread_id=THREAD)
    transport = FakeTransport(opening())
    session = CodexStdioSession(transport, config)
    assert session.start().thread_id == THREAD
    assert transport.messages() == [
        {"id": 1, "method": "initialize", "params": INITIALIZE},
        {"method": "initialized"},
        {
            "id": 2,
            "method": "thread/resume",
            "params": {
                "threadId": THREAD,
                "excludeTurns": True,  # a conversation of any length can be resumed
                "modelProvider": MODEL_PROVIDER,
                "cwd": CONFIG.workspace,
                "approvalPolicy": APPROVAL_POLICY,
                "sandbox": SANDBOX_MODE,
                "model": CONFIG.model_id,
                "developerInstructions": "fixed harness",
            },
        },
    ]


def test_the_session_keeps_what_its_terminal_shows() -> None:
    """The answers the terminal client gets for its own `initialize` and its first `thread/resume`, and whether the
    program can read the conversation back: only once it had a turn."""
    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), completed(THREAD, TURN_1)])
    session = opened(transport)
    assert session.initialized == {"capabilities": {}}
    assert (session.recorded, session.opened) == (False, {"thread": {"id": THREAD}})
    accepted: list[dict[str, Any]] = []
    assert session.turn("prompt-1", "first", on_started=accepted.append).failure is None
    assert accepted == [{"turn": {"id": TURN_1}}]
    assert session.recorded
    resumed = ThreadConfig(CONFIG.model_id, CONFIG.workspace, resume_thread_id=THREAD)
    assert opened(FakeTransport(opening()), config=resumed).recorded


def test_a_new_conversation_keeps_the_fixed_selections_and_takes_the_next_prompt() -> None:
    transport = FakeTransport(
        [
            *opening(),
            response(3, {"turn": {"id": TURN_1}}),
            completed(THREAD, TURN_1),
            response(4, {"thread": {"id": "thread-2"}}),
            response(5, {"turn": {"id": TURN_2}}),
            completed("thread-2", TURN_2),
        ]
    )
    session = opened(transport)
    assert session.turn("prompt-1", "first").failure is None
    assert session.renew().thread_id == "thread-2"
    assert not session.recorded
    assert session.opened == {"thread": {"id": "thread-2"}}
    first, second = [message for message in transport.messages() if message["method"] == "thread/start"]
    assert first["params"] == second["params"]
    assert session.turn("prompt-2", "second").thread_id == "thread-2"


def test_a_new_conversation_needs_a_live_one_and_ends_the_exchange_when_it_fails() -> None:
    assert code(CodexStdioSession(FakeTransport(), CONFIG).renew().failure) == FailureCode.NOT_STARTED
    refused = FakeTransport([*opening(), encoded({"id": 3, "error": {"code": -1}})])
    session = opened(refused)
    assert code(session.renew().failure) == FailureCode.RESPONSE_FAILED
    assert refused.closed == 1
    assert code(session.renew().failure) == FailureCode.RESPONSE_FAILED  # closed: the same failure again
    unsent = FakeTransport(opening(), fail_write_at={4})
    assert opened(unsent).renew().failure is not None


def began(turn_id: object = TURN_1, thread_id: str = THREAD) -> bytes:
    return encoded({"method": "turn/started", "params": {"threadId": thread_id, "turn": {"id": turn_id}}})


@pytest.mark.parametrize(
    "messages",
    [
        [response(3, {}), began(), completed(THREAD, TURN_1)],
        [began(), response(3, {}), completed(THREAD, TURN_1)],  # the program may name the turn before its answer
        [
            response(3, {}),
            encoded({"method": "turn/started", "params": []}),
            encoded({"method": "turn/started", "params": {"threadId": THREAD, "turn": []}}),
            began(7),
            began("other", "thread-2"),
            began(),
            completed(THREAD, TURN_1),
        ],
    ],
    ids=["after", "before", "stray"],
)
def test_a_compaction_is_a_turn_of_its_own(messages: list[bytes]) -> None:
    transport = FakeTransport([*opening(), *messages])
    session = opened(transport)
    accepted: list[dict[str, Any]] = []
    result = session.compact("compact-1", accepted.append)
    assert (result.failure, result.turn_id, accepted) == (None, TURN_1, [{}])
    assert transport.messages()[-1] == {"id": 3, "method": "thread/compact/start", "params": {"threadId": THREAD}}


def test_a_refused_compaction_leaves_the_conversation() -> None:
    transport = FakeTransport(
        [
            *opening(),
            encoded({"id": 3, "error": {"code": -1}}),
            response(4, {"turn": {"id": TURN_1}}),
            completed(THREAD, TURN_1),
        ]
    )
    session = opened(transport)
    assert code(session.compact("compact-1").failure) == FailureCode.RESPONSE_FAILED
    assert transport.closed == 0
    assert session.turn("prompt-1", "next").failure is None


def test_a_compaction_that_breaks_ends_the_exchange(monkeypatch: pytest.MonkeyPatch) -> None:
    assert code(CodexStdioSession(FakeTransport(), CONFIG).compact("c").failure) == FailureCode.NOT_STARTED
    unsent = opened(FakeTransport(opening(), fail_write_at={4}))
    first = code(unsent.compact("c").failure)
    assert first is not None
    assert code(unsent.compact("d").failure) == first  # closed
    silent = FakeTransport([*opening(), response(3, {})])
    assert opened(silent).compact("c").failure is not None
    assert silent.closed == 1
    asking = FakeTransport([*opening(), response(3, {}), encoded({"id": 9, "method": "ask"})], fail_write_at={5})
    assert opened(asking).compact("c").failure is not None
    flooded = opened(FakeTransport([*opening(), response(3, {}), b"{}\n", b"{}\n"]))
    monkeypatch.setattr(codex, "MAX_MESSAGES", 2)
    assert code(flooded.compact("c").failure) == FailureCode.MESSAGE_LIMIT


def test_only_the_asked_for_shortening_may_ask_the_model_and_only_while_it_runs() -> None:
    seen: list[bool] = []
    told: list[bool] = []
    session: CodexStdioSession

    def look(_item: bytes) -> None:
        seen.append(session.shortening)

    transport = FakeTransport(
        [*opening(), response(3, {}), began(), completed(THREAD, TURN_1), response(4, {"turn": {"id": TURN_2}})],
    )
    session = CodexStdioSession(transport, CONFIG, on_compaction=told.append)
    assert not session.shortening
    assert session.start().failure is None
    transport.before_read = look
    assert session.compact("compact-1").failure is None
    assert seen == [True, True, True]
    assert not session.shortening
    begun = {"id": "one", "type": codex.COMPACTION_ITEM}
    for method in ("item/started", "item/completed"):
        params = {"threadId": THREAD, "turnId": TURN_2, "item": begun}
        transport.items.append(encoded({"method": method, "params": params}))
    transport.items.append(completed(THREAD, TURN_2))
    assert session.turn("prompt-1", "next").failure is None
    assert seen[3:] == [False] * 4
    assert told == [False, True]


def shortened(event: str, number: int = 0, **more: Any) -> bytes:
    item = {"id": f"item-{number}", "type": codex.COMPACTION_ITEM}
    params = {"threadId": THREAD, "turnId": TURN_1, "item": item, **more}
    return encoded({"method": f"item/{event}", "params": params})


def shortening_turn(messages: list[bytes], *, tapped: bool, **changes: Any) -> tuple[FailureCode | None, list[bool]]:
    """How a turn with ``messages`` ended and what the guest noted; ``tapped``: behind the terminal's ``Tap``, as every
    session of the platform runs."""
    told: list[bool] = []
    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), *messages], blocking=True)
    found: Any = Tap(transport) if tapped else transport
    session = opened(found, **{"on_compaction": told.append, **changes})
    result = session.turn("prompt-1", "next")
    session.teardown()
    return code(result.failure), told


@pytest.mark.parametrize("tapped", [True, False])
@pytest.mark.parametrize("count", [1, 3])
def test_the_end_of_a_shortening_is_no_message_of_the_turns_limit(
    monkeypatch: pytest.MonkeyPatch, count: int, tapped: bool
) -> None:
    """The last message a turn may have is its end, with any number of shortenings; one message more is too many."""
    messages = [shortened(event, number) for number in range(count) for event in ("started", "completed")]
    monkeypatch.setattr(codex, "MAX_MESSAGES", count + 1)
    assert shortening_turn([*messages, completed(THREAD, TURN_1)], tapped=tapped) == (None, [False, True] * count)
    other = encoded({"method": "item/updated", "params": {}})
    failure, told = shortening_turn([*messages, other, completed(THREAD, TURN_1)], tapped=tapped)
    assert (failure, told) == (FailureCode.MESSAGE_LIMIT, [False, True] * count)


def test_no_program_sends_without_a_limit_with_shortenings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each end that is not counted has a beginning that is; an end without one counts like every other message."""
    monkeypatch.setattr(codex, "MAX_MESSAGES", 4)
    begun = [shortened("started", number) for number in range(5)]
    assert shortening_turn(begun, tapped=True)[0] == FailureCode.MESSAGE_LIMIT
    assert shortening_turn([shortened("completed")] * 4, tapped=False) == (FailureCode.MESSAGE_LIMIT, [])


def test_only_so_many_shortenings_of_a_turn_are_noted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex, "MAX_COMPACTIONS", 2)
    messages = [shortened(event, number) for number in range(4) for event in ("started", "completed")]
    assert shortening_turn([*messages, completed(THREAD, TURN_1)], tapped=False) == (None, [False, True] * 2)


def test_what_the_program_adds_to_the_end_of_a_shortening_breaks_no_turn() -> None:
    """Half a character, which the guest takes in no line of its own."""
    end = shortened("completed", more="@").replace(b"@", b"\xed\xa0\x80")
    messages = [shortened("started"), end, completed(THREAD, TURN_1)]
    assert shortening_turn(messages, tapped=True) == (None, [False, True])


def test_the_time_the_guest_takes_to_note_a_shortening_is_not_the_turns() -> None:
    now = [0.0]
    told: list[bool] = []

    def slow(done: bool) -> None:
        told.append(done)
        now[0] += 5.0

    messages = [shortened("started"), shortened("completed"), completed(THREAD, TURN_1)]
    changes: dict[str, Any] = {"on_compaction": slow, "clock": lambda: now[0], "turn_timeout": 1.0}
    assert shortening_turn(messages, tapped=False, **changes)[0] is None
    assert told == [False, True]


def test_a_resume_answered_with_another_thread_fails_closed() -> None:
    config = ThreadConfig(CONFIG.model_id, CONFIG.workspace, resume_thread_id="thread-2")
    transport = FakeTransport(opening())  # the program answers with THREAD
    session = CodexStdioSession(transport, config)
    opened_result = session.start()
    assert code(opened_result.failure) == FailureCode.PROTOCOL_ERROR
    assert opened_result.thread_id is None


@pytest.mark.parametrize("turn_timeout", [0, True, float("nan"), float("inf")])
def test_invalid_turn_timeout_is_typed_and_replayed(turn_timeout: float) -> None:
    transport = FakeTransport()
    session = CodexStdioSession(transport, CONFIG, turn_timeout=turn_timeout)

    first = session.start()
    second = session.start()

    assert code(first.failure) == FailureCode.INVALID_CONFIGURATION
    assert second.failure == first.failure
    assert second.replayed
    assert transport.writes == []


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ((b"",), FailureCode.PROCESS_EXITED),
        ((b"{", b""), FailureCode.PARTIAL_READ),
        ((TimeoutError(),), FailureCode.TIMEOUT),
        ((OSError(),), FailureCode.READ_FAILED),
        ((ValueError(),), FailureCode.READ_FAILED),
        ((RuntimeError("private transport detail"),), FailureCode.READ_FAILED),
        (("not-bytes",), FailureCode.READ_FAILED),
        ((b"\xff\n",), FailureCode.INVALID_ENCODING),
        ((b"{\n",), FailureCode.INVALID_MESSAGE),
        ((b"[]\n",), FailureCode.INVALID_MESSAGE),
        ((b"x" * (MAX_LINE + 1),), FailureCode.LINE_TOO_LARGE),
    ],
)
def test_start_read_boundaries_fail_closed_without_raw_diagnostics(
    items: tuple[object, ...], expected: FailureCode
) -> None:
    transport = FakeTransport(items)
    result = CodexStdioSession(transport, CONFIG).start()
    assert code(result.failure) == expected
    named = f"code=<FailureCode.{expected.name}: '{expected.value}'>"
    assert repr(result.failure) == f"ProtocolFailure({named}, stop_error=None)"
    assert transport.closed == 1


@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_each_start_write_failure_is_typed(fail_at: int) -> None:
    transport = FakeTransport(opening(), fail_write_at={fail_at})
    result = CodexStdioSession(transport, CONFIG).start()
    assert code(result.failure) == FailureCode.WRITE_FAILED
    assert transport.closed == 1


def test_server_request_denial_write_failure_fails_start_closed() -> None:
    request = encoded({"id": "approval", "method": "approval", "params": {"secret": "hidden"}})
    transport = FakeTransport(opening(request), fail_write_at={4})
    result = CodexStdioSession(transport, CONFIG).start()
    assert code(result.failure) == FailureCode.WRITE_FAILED
    assert "hidden" not in repr(result)
    assert transport.closed == 1


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        ([encoded({"method": "response.failed", "params": {"secret": "never returned"}})], FailureCode.RESPONSE_FAILED),
        ([encoded({"id": 1, "error": {"message": "secret"}})], FailureCode.RESPONSE_FAILED),
        ([response(1, [])], FailureCode.PROTOCOL_ERROR),
        ([response(1, {}), response(2, {"thread": {"id": "bad id"}})], FailureCode.PROTOCOL_ERROR),
    ],
)
def test_start_response_failures_are_generic(messages: list[bytes], expected: FailureCode) -> None:
    transport = FakeTransport(messages)
    result = CodexStdioSession(transport, CONFIG).start()
    assert code(result.failure) == expected
    assert "secret" not in repr(result)


def test_blank_lines_stray_ids_bool_ids_and_unrepresentable_server_requests_are_ignored() -> None:
    transport = FakeTransport(
        [
            b"\n",
            encoded({"method": "response.failed", "params": {"threadId": "other", "turnId": "old"}}),
            response(True, {"wrong": True}),
            response(99, {"wrong": True}),
            response(1, {}),
            encoded({"id": True, "method": "approval", "params": {"x": 1}}),
            encoded({"id": codex.MAX_REQUEST_ID + 1, "method": "approval", "params": {"x": 1}}),
            encoded({"id": [], "method": "approval", "params": {"x": 1}}),
            response(2, {"thread": {"id": THREAD}}),
        ]
    )
    result = CodexStdioSession(transport, CONFIG).start()
    assert result.thread_id == THREAD
    assert len(transport.writes) == 3


def test_trusted_developer_instructions_are_sent_only_on_thread_start() -> None:
    config = ThreadConfig(CONFIG.model_id, CONFIG.workspace, "fixed harness")
    transport = FakeTransport(opening())
    assert CodexStdioSession(transport, config).start().thread_id == THREAD
    messages = transport.messages()
    thread_start = next(message for message in messages if message.get("method") == "thread/start")
    assert thread_start["params"]["developerInstructions"] == "fixed harness"
    assert "developerInstructions" not in messages[0]["params"]


def test_message_count_and_deadline_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex, "MAX_MESSAGES", 1)
    transport = FakeTransport([response(99, {})])
    assert code(CodexStdioSession(transport, CONFIG).start().failure) == FailureCode.MESSAGE_LIMIT

    ticks = iter([0.0, 2.0])
    timed = CodexStdioSession(FakeTransport(), CONFIG, clock=lambda: next(ticks), timeout=1.0)
    assert code(timed.start().failure) == FailureCode.TIMEOUT


def test_turn_can_finish_after_the_command_timeout_with_a_separate_runtime_budget() -> None:
    now = [0.0]
    opening_messages = opening()
    schedule = deque(
        [
            (opening_messages[0], 0.0),
            (opening_messages[1], 0.0),
            (response(3, {"turn": {"id": TURN_1}}), 0.5),
            (completed(THREAD, TURN_1), 2.0),
        ]
    )

    class ScheduledTransport(FakeTransport):
        def read(self, size: int, timeout: float) -> bytes:
            item, available_at = schedule[0]
            if available_at - now[0] > timeout:
                now[0] += timeout
                raise TimeoutError
            schedule.popleft()
            now[0] = available_at
            assert len(item) <= size
            return item

    transport = ScheduledTransport()
    session = opened(transport, clock=lambda: now[0], timeout=1.0, turn_timeout=5.0)

    result = session.turn("prompt", "text")

    assert result.failure is None
    assert result.record is not None
    assert now[0] == 2.0
    assert sum(message.get("method") == "turn/start" for message in transport.messages()) == 1


@pytest.mark.parametrize(
    ("ending", "expected"),
    [(TimeoutError(), FailureCode.TIMEOUT), (b"", FailureCode.PROCESS_EXITED)],
)
def test_turn_timeout_and_process_exit_consume_the_prompt_without_redispatch(
    ending: object, expected: FailureCode
) -> None:
    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), ending])
    session = opened(transport, timeout=1.0)

    first = session.turn("prompt", "text")
    writes = len(transport.writes)
    replay = session.turn("prompt", "text")

    assert code(first.failure) == expected
    assert replay.failure == first.failure
    assert replay.replayed
    assert len(transport.writes) == writes
    assert sum(message.get("method") == "turn/start" for message in transport.messages()) == 1
    assert transport.closed == 1


@pytest.mark.parametrize(
    ("prompt_id", "text"),
    [
        ("", "text"),
        ("bad id", "text"),
        ("prompt", ""),
        ("prompt", "nul\x00text"),
        ("prompt", "\ud800"),
        ("prompt", "x" * (MAX_PROMPT + 1)),
        ("prompt", 3),
        ([], "text"),
    ],
)
def test_invalid_prompts_are_refused_before_dispatch(prompt_id: Any, text: Any) -> None:
    transport = FakeTransport(opening())
    session = opened(transport)
    before = len(transport.writes)
    result = session.turn(prompt_id, text)
    assert code(result.failure) == FailureCode.INVALID_PROMPT
    assert len(transport.writes) == before


def test_not_started_closed_busy_and_starting_states_are_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    not_started = CodexStdioSession(FakeTransport(), CONFIG)
    assert code(not_started.turn("p-1", "text").failure) == FailureCode.NOT_STARTED
    never_started = CodexStdioSession(FakeTransport(), CONFIG)
    assert not never_started.teardown().already_closed
    assert code(never_started.start().failure) == FailureCode.CLOSED

    transport = FakeTransport(opening())
    session = opened(transport)
    session._active = codex._ActiveTurn(THREAD, "other", 1)
    assert code(session.turn("p-3", "text").failure) == FailureCode.ALREADY_RUNNING
    session._active = None
    session._call_lock.acquire()
    try:
        assert code(session.turn("p-4", "text").failure) == FailureCode.ALREADY_RUNNING
    finally:
        session._call_lock.release()

    session._active = codex._ActiveTurn(THREAD, "other", 1)
    assert code(session.interrupt().failure) == FailureCode.TURN_NOT_STARTED
    session._active = None
    assert code(session.interrupt().failure) == FailureCode.NO_ACTIVE_TURN
    assert not session.teardown().already_closed
    assert code(session.turn("p-5", "text").failure) == FailureCode.CLOSED
    assert code(session.interrupt().failure) == FailureCode.CLOSED
    assert code(session.start().failure) == FailureCode.CLOSED


@pytest.mark.parametrize(
    ("after_turn_start", "expected", "terminal"),
    [
        (
            encoded({"method": "response.failed", "params": {"threadId": THREAD, "turnId": TURN_1, "secret": "x"}}),
            FailureCode.RESPONSE_FAILED,
            True,
        ),
        (
            encoded({"method": "response.failed", "params": {"secret": "x"}}),
            FailureCode.RESPONSE_FAILED,
            True,
        ),
        (delta(THREAD, TURN_1, 7), FailureCode.PROTOCOL_ERROR, True),
        (completed(THREAD, TURN_1, "failed"), FailureCode.TURN_FAILED, False),
        (completed(THREAD, TURN_1, "interrupted"), FailureCode.INTERRUPTED, False),
        (completed(THREAD, TURN_1, "inProgress"), FailureCode.PROTOCOL_ERROR, True),
    ],
)
def test_turn_notifications_return_typed_failures(
    after_turn_start: bytes, expected: FailureCode, terminal: bool
) -> None:
    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), after_turn_start])
    session = opened(transport)
    result = session.turn("prompt", "text")
    assert code(result.failure) == expected
    assert "secret" not in repr(result)
    assert transport.closed == (1 if terminal else 0)


def http(name: str, status: object) -> dict[str, Any]:
    return {name: {"httpStatusCode": status}}


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ("usageLimitExceeded", "rate_limit"),
        ("rateLimitExceeded", "rate_limit"),
        ("serverOverloaded", "overloaded"),
        ("flexUnavailable", "overloaded"),
        ("policyCapacityUnavailable", "overloaded"),
        ("internalServerError", "server_error"),
        ("unauthorized", "authentication_failed"),
        ("modelNotFound", "model_not_found"),
        ("badRequest", "invalid_request"),
        ("contextWindowExceeded", "invalid_request"),
        ("sandboxError", "unknown"),
        ("nameOfALaterVersion", "unknown"),
        (http("responseTooManyFailedAttempts", 429), "rate_limit"),
        (http("httpConnectionFailed", 529), "overloaded"),
        (http("responseStreamConnectionFailed", 502), "server_error"),
        (http("responseStreamDisconnected", None), "server_error"),
        (http("httpConnectionFailed", 402), "billing_error"),
        (http("httpConnectionFailed", 418), "unknown"),
        ({"responseStreamDisconnected": None}, "server_error"),
        ({"activeTurnNotSteerable": {"turnKind": "review"}}, "unknown"),
        ({**http("httpConnectionFailed", 429), "another": {}}, "unknown"),
        (None, "unknown"),
    ],
)
def test_a_failed_turn_names_its_error_class_and_the_next_turn_runs(info: object, expected: str) -> None:
    error = {"message": "private provider text", "codexErrorInfo": info}
    turn = {"id": TURN_1, "status": "failed", "error": error}
    transport = FakeTransport(
        [
            *opening(),
            response(3, {"turn": {"id": TURN_1}}),
            encoded({"method": "turn/completed", "params": {"threadId": THREAD, "turn": turn}}),
            response(4, {"turn": {"id": TURN_2}}),
            delta(THREAD, TURN_2, "ok"),
            completed(THREAD, TURN_2),
        ]
    )
    session = opened(transport)
    failed = session.turn("first", "text")
    assert failed.failure == ProtocolFailure(FailureCode.TURN_FAILED, expected)
    assert expected in STOP_ERRORS
    assert "private" not in repr(failed)
    assert transport.closed == 0
    following = session.turn("second", "text")
    assert following.failure is None
    assert following.record is not None
    assert following.record.body["text"] == "ok"


@pytest.mark.parametrize("error", [None, "text", {}])
def test_a_failed_turn_without_error_information_is_unknown(error: object) -> None:
    assert codex.stop_error({"error": error}) == codex.stop_error({}) == "unknown"


def test_every_class_of_a_failed_turn_is_one_the_platform_knows() -> None:
    assert {*codex.TURN_ERRORS.values(), *codex.HTTP_STATUS_ERRORS.values(), codex.UNKNOWN_ERROR} <= STOP_ERRORS


@pytest.mark.parametrize(
    ("turn_response", "expected"),
    [
        (encoded({"id": 3, "error": {"message": "private"}}), FailureCode.RESPONSE_FAILED),
        (response(3, []), FailureCode.PROTOCOL_ERROR),
        (response(3, {"turn": {"id": "bad id"}}), FailureCode.PROTOCOL_ERROR),
    ],
)
def test_turn_start_response_failures_consume_the_prompt_once(turn_response: bytes, expected: FailureCode) -> None:
    transport = FakeTransport([*opening(), turn_response])
    session = opened(transport)
    first = session.turn("prompt", "text")
    writes = len(transport.writes)
    replay = session.turn("prompt", "text")
    assert code(first.failure) == expected
    assert replay.replayed
    assert replay.failure == first.failure
    assert len(transport.writes) == writes


def test_turn_ids_must_be_unique_within_the_thread() -> None:
    transport = FakeTransport(
        [
            *opening(),
            response(3, {"turn": {"id": TURN_1}}),
            completed(THREAD, TURN_1),
            response(4, {"turn": {"id": TURN_1}}),
        ]
    )
    session = opened(transport)
    assert session.turn("first", "text").failure is None
    duplicate = session.turn("second", "text")
    assert code(duplicate.failure) == FailureCode.PROTOCOL_ERROR
    assert transport.closed == 1


def test_teardown_while_turn_start_response_arrives_does_not_run_the_turn() -> None:
    holder: dict[str, CodexStdioSession] = {}

    def close_on_turn_response(item: bytes) -> None:
        if b'"id":3' in item:
            holder["session"].teardown()

    transport = FakeTransport(
        [*opening(), response(3, {"turn": {"id": TURN_1}})],
        before_read=close_on_turn_response,
    )
    session = opened(transport)
    holder["session"] = session
    result = session.turn("prompt", "text")
    assert code(result.failure) == FailureCode.CLOSED
    assert result.turn_id is None
    assert transport.closed == 1


def test_stray_failed_and_completed_events_do_not_affect_the_matching_turn() -> None:
    transport = FakeTransport(
        [
            *opening(),
            response(3, {"turn": {"id": TURN_1}}),
            encoded({"method": "response.failed", "params": {"threadId": "other", "turnId": TURN_1}}),
            completed("other", TURN_1, "failed"),
            completed(THREAD, "other", "failed"),
            delta(THREAD, TURN_1, "ok"),
            completed(THREAD, TURN_1),
        ]
    )
    result = opened(transport).turn("prompt", "text")
    assert result.failure is None
    assert result.record is not None
    assert result.record.body["text"] == "ok"


def test_server_request_during_a_turn_is_denied_without_execution_or_reflection() -> None:
    request = {
        "id": 77,
        "method": "item/network/requestApproval",
        "params": {"url": "https://secret.invalid", "authorization": "hidden"},
    }
    transport = FakeTransport(
        [*opening(), response(3, {"turn": {"id": TURN_1}}), encoded(request), completed(THREAD, TURN_1)]
    )
    result = opened(transport).turn("prompt", "text")
    assert result.failure is None
    denial = transport.messages()[-1]
    assert denial == {"id": 77, "error": {"code": -32601, "message": "Unsupported"}}
    assert "secret.invalid" not in json.dumps(transport.messages())
    assert "authorization" not in json.dumps(transport.messages())


def test_server_request_denial_write_failure_terminates_turn() -> None:
    request = encoded({"id": 77, "method": "approval", "params": {"secret": "hidden"}})
    transport = FakeTransport(
        [*opening(), response(3, {"turn": {"id": TURN_1}}), request],
        fail_write_at={5},
    )
    session = opened(transport)
    result = session.turn("prompt", "text")
    assert code(result.failure) == FailureCode.WRITE_FAILED
    assert "hidden" not in repr(result)
    assert transport.closed == 1


def test_output_is_utf8_normalized_bounded_and_callback_failure_is_generic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex, "MAX_TEXT", 5)
    transport = FakeTransport(
        [
            *opening(),
            response(3, {"turn": {"id": TURN_1}}),
            delta(THREAD, TURN_1, "abcd"),
            delta(THREAD, TURN_1, "éé"),
            delta(THREAD, TURN_1, "z"),
            completed(THREAD, TURN_1),
        ]
    )
    seen: list[str] = []
    result = opened(transport).turn("prompt", "text", seen.append)
    assert result.record is not None
    assert result.record.body["text"] == "abcdz"
    assert result.truncated
    assert result.record.body["truncated"] is True
    assert seen == ["abcd", "z"]

    callback_transport = FakeTransport(
        [*opening(), response(3, {"turn": {"id": TURN_1}}), delta(THREAD, TURN_1, "private model text")]
    )
    callback_session = opened(callback_transport)

    def broken(_: str) -> None:
        raise RuntimeError("sensitive callback detail")

    failed = callback_session.turn("prompt", "text", broken)
    assert code(failed.failure) == FailureCode.CALLBACK_FAILED
    assert "sensitive" not in repr(failed)
    assert callback_transport.closed == 1


def test_turn_read_and_write_failures_are_terminal() -> None:
    write_transport = FakeTransport(opening(), fail_write_at={4})
    write_session = opened(write_transport)
    assert code(write_session.turn("prompt", "text").failure) == FailureCode.WRITE_FAILED
    assert write_transport.closed == 1

    read_transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), OSError()])
    read_session = opened(read_transport)
    assert code(read_session.turn("prompt", "text").failure) == FailureCode.READ_FAILED
    assert read_transport.closed == 1


def test_interrupt_write_failure_is_terminal_and_preserves_the_failure() -> None:
    transport = FakeTransport(opening(), fail_write_at={4})
    session = opened(transport)
    session._active = codex._ActiveTurn(THREAD, "prompt", 1, TURN_1)
    interrupted = session.interrupt()
    assert code(interrupted.failure) == FailureCode.WRITE_FAILED
    assert transport.closed == 1
    assert code(session.turn("next", "text").failure) == FailureCode.WRITE_FAILED


def test_teardown_is_idempotent_and_reports_close_failure() -> None:
    transport = FakeTransport(opening())
    session = opened(transport)
    first = session.teardown()
    second = session.teardown()
    assert not first.already_closed
    assert first.failure is None
    assert second.already_closed
    assert second.failure is None
    assert transport.closed == 1

    failed_transport = FakeTransport(opening(), close_error=True)
    failed_session = opened(failed_transport)
    failed = failed_session.teardown()
    assert code(failed.failure) == FailureCode.TEARDOWN_FAILED
    assert failed_transport.closed == 1


def test_pure_id_and_prompt_boundaries() -> None:
    assert CodexStdioSession._protocol_id("a")
    assert not CodexStdioSession._protocol_id(1)
    assert not CodexStdioSession._protocol_id("bad id")
    assert CodexStdioSession._representable_request_id(0)
    assert CodexStdioSession._representable_request_id(-codex.MAX_REQUEST_ID)
    assert CodexStdioSession._representable_request_id("server-1")
    assert not CodexStdioSession._representable_request_id(False)
    assert not CodexStdioSession._representable_request_id(codex.MAX_REQUEST_ID + 1)
    assert not CodexStdioSession._representable_request_id("bad id")
    assert CodexStdioSession._prompt_digest("text") is not None
    assert CodexStdioSession._prompt_digest(3) is None
    assert CodexStdioSession._prompt_digest("") is None
    assert CodexStdioSession._prompt_digest("x\x00") is None
    assert CodexStdioSession._prompt_digest("\ud800") is None


def test_internal_fail_closed_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CodexStdioSession(FakeTransport(), CONFIG)
    deadline = session.clock() + 10

    assert code(session._send({"invalid": object()}, deadline)) == FailureCode.PROTOCOL_ERROR
    monkeypatch.setattr(codex, "MAX_LINE", 8)
    assert code(session._send({"long": "value"}, deadline)) == FailureCode.LINE_TOO_LARGE

    session._buffer.extend(b"123456789\n")
    failed = session._read_message(deadline)
    assert isinstance(failed, ProtocolFailure)
    assert code(failed) == FailureCode.LINE_TOO_LARGE
    assert not session._matches(None, codex._ActiveTurn(THREAD, "prompt", 1, TURN_1))

    active = codex._ActiveTurn(THREAD, "missing", 1, TURN_1)
    result = session._finish_turn(active, ProtocolFailure(FailureCode.TURN_FAILED))
    assert result.failure == ProtocolFailure(FailureCode.TURN_FAILED)
    assert session._prompts["missing"][0] == ""

    closing = FakeTransport(close_error=True)
    terminal = CodexStdioSession(closing, CONFIG)
    terminal._terminate(ProtocolFailure(FailureCode.PROCESS_EXITED))
    terminal._terminate(ProtocolFailure(FailureCode.PROTOCOL_ERROR))
    assert terminal._terminal == ProtocolFailure(FailureCode.PROCESS_EXITED)
    assert closing.closed == 1


def test_turn_message_limit_is_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex, "MAX_MESSAGES", 1)
    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), encoded({"method": "other"})])
    session = opened(transport)
    result = session.turn("prompt", "text")
    assert code(result.failure) == FailureCode.MESSAGE_LIMIT
    assert transport.closed == 1


def test_a_deadline_passed_while_waiting_for_output_is_a_timeout() -> None:
    """The read deadline is checked before every read, not only before a write (ADR-1027 carry-over)."""
    ticks = iter([0.0, 0.0, 100.0])
    session = CodexStdioSession(FakeTransport(opening()), CONFIG, clock=lambda: next(ticks, 100.0))
    assert code(session.start().failure) == FailureCode.TIMEOUT


def test_a_response_failed_without_parameters_fails_the_running_turn() -> None:
    turn = encoded({"id": 3, "result": {"turn": {"id": TURN_1}}})
    failed = encoded({"method": "response.failed", "params": "not an object"})
    session = opened(FakeTransport([*opening(), turn, failed]))
    assert code(session.turn("p1", "hello").failure) == FailureCode.RESPONSE_FAILED


# --- file changes (ADR-1027 amendment of 2026-12-13) ------------------------------------------------------------------

WORK = CONFIG.workspace


def announced(item_id: str, changes: object, *, method: str = "item/started", item_type: str = "fileChange") -> bytes:
    item = {"type": item_type, "id": item_id, "changes": changes, "status": "inProgress"}
    return encoded({"method": method, "params": {"item": item, "threadId": THREAD, "turnId": TURN_1}})


def asked(request_id: int, item_id: object, thread_id: str = THREAD) -> bytes:
    params = {"threadId": thread_id, "turnId": TURN_1, "itemId": item_id, "startedAtMs": 1}
    return encoded({"id": request_id, "method": codex.FILE_CHANGE_APPROVAL, "params": params})


def change(path: object, moved: object = None, kind: str = "update") -> dict[str, Any]:
    return {"path": path, "kind": {"type": kind, "move_path": moved}, "diff": "x"}


def decisions(messages: Iterable[bytes], check: codex.PathCheck | None) -> tuple[dict[object, str], list[str]]:
    """The guest's answer to each approval request of one turn, and the locations the check was asked for."""
    seen: list[str] = []

    def recording(kind: str, path: str) -> bool:
        assert kind == "edit"
        seen.append(path)
        return check is not None and check(kind, path)

    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), *messages, completed(THREAD, TURN_1)])
    session = opened(transport, paths=None if check is None else recording)
    assert session.turn("prompt", "text").failure is None
    answers = {m["id"]: m["result"]["decision"] for m in transport.messages() if "result" in m}
    return answers, seen


def inside(_kind: str, path: str) -> bool:
    """A stand-in of the session policy: inside the workspace and no `.git` segment."""
    return path.startswith(WORK + "/") and ".git" not in path.split("/")


def test_the_session_runs_without_the_programs_sandbox_and_asks_for_every_change() -> None:
    assert (APPROVAL_POLICY, SANDBOX_MODE) == ("untrusted", "danger-full-access")


def test_a_file_change_inside_the_workspace_is_accepted_after_the_policy_checked_each_location() -> None:
    answers, seen = decisions(
        [
            announced("f1", [change(f"{WORK}/a.md", kind="add"), change(f"{WORK}/b.md", f"{WORK}/c.md")]),
            asked(10, "f1"),
        ],
        inside,
    )
    assert answers == {10: "accept"}
    assert seen == [f"{WORK}/a.md", f"{WORK}/b.md", f"{WORK}/c.md"]  # the rename target is checked too


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ([change(f"{WORK}/.git/config")], "a location the policy refuses"),
        ([change(f"{WORK}/ok.md"), change("/etc/passwd")], "one location of several outside"),
        ([change(f"{WORK}/ok.md", f"{WORK}/.git/hooks/pre-commit")], "a rename target the policy refuses"),
        ([change(f"{WORK}/ok.md", "/tmp/out.md")], "a rename target outside"),
        ([change(f"{WORK}/../escape.md")], "a .. segment"),
        ([change("relative.md")], "a relative path"),
        ([change(f"{WORK}/a\x00b")], "a NUL byte"),
        ([change(7)], "a path that is no string"),
        ([change(f"{WORK}/ok.md", 7)], "a rename target that is no string"),
        ([{"path": f"{WORK}/ok.md", "kind": "update"}], "a kind that is no object"),
        ([], "no change at all"),
        ("x", "changes that are no list"),
    ],
)
def test_a_file_change_the_policy_or_the_shape_refuses_is_declined(changes: object, reason: str) -> None:
    answers, _ = decisions([announced("f1", changes), asked(10, "f1")], inside)
    assert answers == {10: "decline"}, reason


def test_an_approval_that_cannot_be_matched_is_declined() -> None:
    answers, seen = decisions(
        [
            announced("f1", [change(f"{WORK}/ok.md")]),
            announced("f2", [change(f"{WORK}/ok.md")], method="item/completed"),  # not an announcement
            announced("f3", [change(f"{WORK}/ok.md")], item_type="commandExecution"),
            announced(7, [change(f"{WORK}/ok.md")]),  # type: ignore[arg-type]
            asked(10, "never-announced"),
            asked(11, "f2"),
            asked(12, "f3"),
            asked(13, 7),
            asked(14, "f1", thread_id="other-thread"),
            asked(15, "f1"),  # consumed by the request of the other thread: asked once only
        ],
        inside,
    )
    assert answers == dict.fromkeys(range(10, 16), "decline")
    assert seen == []
    # the announcement of `item/updated` counts like `item/started`
    answers, _ = decisions([announced("f4", [change(f"{WORK}/ok.md")], method="item/updated"), asked(10, "f4")], inside)
    assert answers == {10: "accept"}


def test_without_a_policy_and_with_a_failing_one_every_change_is_declined() -> None:
    messages = [announced("f1", [change(f"{WORK}/ok.md")]), asked(10, "f1")]
    assert decisions(messages, None)[0] == {10: "decline"}

    def broken(_kind: str, _path: str) -> bool:
        raise OSError("cannot stat")

    assert decisions(messages, broken)[0] == {10: "decline"}
    assert decisions(messages, lambda _kind, _path: 1)[0] == {10: "decline"}  # type: ignore[arg-type,return-value]


def test_approvals_with_malformed_parameters_and_other_requests_keep_their_answers() -> None:
    malformed = encoded({"id": 10, "method": codex.FILE_CHANGE_APPROVAL, "params": "x"})
    other = encoded({"id": 11, "method": "item/commandExecution/requestApproval", "params": {"itemId": "f1"}})
    transport = FakeTransport(
        [*opening(), response(3, {"turn": {"id": TURN_1}}), malformed, other, completed(THREAD, TURN_1)]
    )
    assert opened(transport, paths=inside).turn("prompt", "text").failure is None
    by_id = {m.get("id"): m for m in transport.messages()}
    assert by_id[10] == {"id": 10, "result": {"decision": "decline"}}
    assert by_id[11] == {"id": 11, "error": {"code": -32601, "message": "Unsupported"}}


def test_remembered_announcements_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex, "REMEMBERED_PROMPTS", 2)
    answers, _ = decisions(
        [*(announced(f"f{n}", [change(f"{WORK}/ok.md")]) for n in range(3)), asked(10, "f0"), asked(11, "f2")],
        inside,
    )
    assert answers == {10: "decline", 11: "accept"}  # the oldest announcement was forgotten


def test_the_real_session_policy_refuses_protected_names_and_links(tmp_path: Any) -> None:
    """With the session policy itself (``antigravity_runtime.path_check``): a workspace file is accepted; ``.git``,
    ``.codex``, ``.agents``, ``AGENTS.md``, a link out of the workspace and the harness file are declined."""
    work = tmp_path / "srv" / "s" / "work"
    (work / "docs").mkdir(parents=True)
    (work / "etc-link").symlink_to("/etc")
    harness = tmp_path / "harness.md"
    harness.write_text("RULES\n")
    check = antigravity_runtime.path_check(Policy(str(work), str(harness)))
    config = ThreadConfig(model_id="gpt-safe", workspace=str(work))
    cases = {
        "ok": [change(f"{work}/docs/new.md", kind="add")],
        "git": [change(f"{work}/.git/config")],
        "codex": [change(f"{work}/.codex/config.toml", kind="add")],
        "agents": [change(f"{work}/.agents/mcp_config.json", kind="add")],
        "agents-md": [change(f"{work}/AGENTS.md", kind="add")],
        "link": [change(f"{work}/etc-link/passwd")],
        "harness": [change(str(harness))],
        "rename": [change(f"{work}/docs/new.md", f"{work}/.codex/x")],
    }
    messages = [announced(name, value) for name, value in cases.items()]
    messages += [asked(100 + index, name) for index, name in enumerate(cases)]
    transport = FakeTransport([*opening(), response(3, {"turn": {"id": TURN_1}}), *messages, completed(THREAD, TURN_1)])
    session = opened(transport, config=config, paths=check)
    assert session.turn("prompt", "text").failure is None
    answers = {m["id"]: m["result"]["decision"] for m in transport.messages() if "result" in m}
    assert answers == {100: "accept", **dict.fromkeys(range(101, 100 + len(cases)), "decline")}
