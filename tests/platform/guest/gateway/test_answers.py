"""One rule for both agent programs: how an answer's form and events are read (``agent_guest.answers``), and that
nothing that fails while a request is read or ended costs its answer, its model-request slot or, where it can still be
written, its ``usage`` record (``gateway.Gateway._finish``, ``relay_gateway._Metered.close``)."""

from __future__ import annotations

import io
import json
import sys
import tracemalloc
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import gateway as gateway_module
from agent_guest import relay_gateway
from agent_guest.answers import AnswerReader, Event
from agent_guest.apisock import ApiSockError
from agent_guest.gateway import Gateway, UsageMeter, _Call
from agent_guest.gateway_credentials import parse_credential
from agent_guest.responses_usage import ResponsesMeter
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.gateway.conftest import OPUS, PROGRAM_MODEL, credential_body

MARK = b"\xef\xbb\xbf"
LIMIT = 1 << 20


def splits(answer: bytes) -> list[list[bytes]]:
    """The answer cut in two at every byte, and into single bytes."""
    cut = [[answer[:at], answer[at:]] for at in range(len(answer) + 1)]
    return [*cut, [answer[at : at + 1] for at in range(len(answer))]]


@pytest.mark.parametrize(
    ("answer", "events"),
    [
        pytest.param(b"event: a\ndata: 1\n\ndata:2\n\n", [(b"a", b"1"), (b"", b"2")], id="lf"),
        pytest.param(b"event: a\rdata: 1\r\rdata:2\r\r", [(b"a", b"1"), (b"", b"2")], id="cr"),
        pytest.param(b"event: a\r\ndata: 1\r\n\r\ndata:2\r\n\r\n", [(b"a", b"1"), (b"", b"2")], id="crlf"),
        pytest.param(b": x\r\ndata: 1\r\n\rdata:  2\r\ndata\n\n", [(b"", b"1"), (b"", b" 2\n")], id="mixed"),
        pytest.param(MARK + b"data: 1\n" + MARK + b"\ndata: 2\n\n", [(b"", b"1"), (b"", b"2")], id="marks"),
        pytest.param(b" \r\n\tdata: 1\n\ndata: 2\n\n", [(b"", b"2")], id="space-before-a-field"),
        pytest.param(b"event: ping\n\n", [(b"ping", None)], id="no-data"),
        pytest.param(b"data: 1", [(b"", b"1")], id="no-line-end"),
        pytest.param(b"data: 1\r", [(b"", b"1")], id="no-empty-line"),
        pytest.param(b"\r\n \n", [], id="white-space"),
    ],
)
def test_the_events_are_the_same_wherever_the_answer_is_split(answer: bytes, events: list[Event]) -> None:
    for pieces in splits(answer):
        reader = AnswerReader(max_json=LIMIT, max_event=LIMIT)
        found = [event for piece in pieces for event in reader.feed(piece)]
        assert [*found, *reader.finish()] == events, pieces[0]
        assert (bool(reader.json), reader.unread) == (False, False)


@pytest.mark.parametrize("before", [b"", b" \r\n\t", MARK, MARK + b"\n "])
def test_an_object_is_a_json_answer_wherever_it_is_split(before: bytes) -> None:
    for pieces in splits(before + b'{"a": 1}'):
        reader = AnswerReader(max_json=LIMIT, max_event=LIMIT)
        assert [event for piece in pieces for event in reader.feed(piece)] == []
        assert reader.finish() == []
        assert (reader.json, reader.text, reader.marked) == (True, b'{"a": 1}', before.startswith(MARK))


@pytest.mark.parametrize("over", [0, 1], ids=["at-the-bound", "above-it"])
@pytest.mark.parametrize(
    ("line", "ends"),
    [
        pytest.param(b"%s", b"\n", id="white-space"),
        pytest.param(b"%s", b"\r\n", id="white-space-crlf"),
        pytest.param(b"%s:", b"\n", id="white-space-before-a-field"),
        pytest.param(MARK + b"%s", b"\n", id="after-a-mark"),
        pytest.param(b"\n%s", b"\n", id="second-line"),
    ],
)
def test_the_first_line_of_a_stream_has_the_bound_of_every_line(line: bytes, ends: bytes, over: int) -> None:
    """Review finding: white space before the first other byte was dropped before it was counted. The event behind the
    empty line after it is read either way."""
    limit = 16
    first = line % (b" " * (limit + over - len(line.strip(b"\n")) + 2))
    assert len(first.strip(b"\n")) == limit + over
    for pieces in splits(first + ends + b"event: ping" + ends * 2 + b"data: 1" + ends * 2):
        reader = AnswerReader(max_json=LIMIT, max_event=limit)
        found = [event for piece in pieces for event in reader.feed(piece)]
        assert [*found, *reader.finish()] == [(b"ping", None), (b"", b"1")][over:], pieces
        assert reader.unread is bool(over), pieces


def test_white_space_before_json_counts_only_with_all_bytes() -> None:
    for more, unread in ((0, False), (1, True)):
        answer = b" " * (40 - len(b'{"a": 1}') + more) + b'{"a": 1}'
        for pieces in splits(answer):
            reader = AnswerReader(max_json=40, max_event=8)
            assert [event for piece in pieces for event in reader.feed(piece)] == []
            assert reader.finish() == []
            assert (reader.json, reader.unread) == (True, unread), pieces
            assert reader.text == (b"" if unread else b'{"a": 1}')


def test_very_many_short_data_lines_take_no_more_than_the_bound() -> None:
    """Joined as they come: one object per line took 58 MB for a bound of 4 MiB."""
    limit = 256 * 1024
    chunk = b"data:1\n" * 512
    reader = AnswerReader(max_json=limit, max_event=limit)
    tracemalloc.start()
    try:
        for _ in range(limit // 1024 - 1):  # two bytes of each line are kept
            reader.feed(chunk)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert not reader.unread
    assert peak < 3 * limit
    [(_name, data)] = reader.finish()
    assert data is not None
    assert len(data) == (limit // 1024 - 1) * 1024 - 1


# ------------------------------------------------------------------------------------------- the first program's meter

START = b'{"type":"message_start","message":{"usage":{"input_tokens":7,"output_tokens":1}}}'
DELTA = b'{"type":"message_delta","usage":{"output_tokens":9}}'
WHOLE = b'{"type":"message","content":[],"usage":{"input_tokens":7,"output_tokens":9}}'


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(b"data: " + START + b"\n\ndata: " + DELTA + b"\n\n", id="lf"),
        pytest.param(b"data: " + START + b"\r\rdata: " + DELTA + b"\r\r", id="cr"),
        pytest.param(b"data: " + START + b"\r\n\r\ndata: " + DELTA + b"\r\n\r\n", id="crlf"),
        pytest.param(MARK + b"data: " + START + b"\n\ndata: " + DELTA + b"\n\n", id="mark-before-a-stream"),
        pytest.param(b"data: " + START + b"\n\ndata: " + DELTA, id="no-line-end-at-the-end"),
        pytest.param(WHOLE, id="json"),
        pytest.param(MARK + b"\r\n" + WHOLE, id="mark-before-json"),
    ],
)
def test_the_first_programs_usage_is_read_from_the_answer_itself(answer: bytes) -> None:
    for pieces in splits(answer):
        meter = UsageMeter()
        for piece in pieces:
            meter.feed(piece)
        meter.finish()
        assert (meter.tokens, meter.unread) == ({"input_tokens": 7, "output_tokens": 9}, False), pieces[0]
        assert meter.streaming is (b"data: " in answer)


@pytest.mark.parametrize(
    ("answer", "streamed", "unread"),
    [
        pytest.param(b"data: " + START + b"\n\n", True, False, id="stream"),
        pytest.param(WHOLE, False, False, id="json"),
        pytest.param(MARK + WHOLE, False, True, id="mark-before-json"),
        pytest.param(b": only a comment\n\n", True, False, id="stream-without-an-event"),
        pytest.param(b"event: ping\n\n", True, False, id="event-without-data"),
        pytest.param(b"not an answer", True, True, id="neither"),
        pytest.param(b"", True, False, id="empty-stream"),
        pytest.param(b"\r\n", True, False, id="white-space-stream"),
        pytest.param(b"", False, True, id="empty-json"),
        pytest.param(b"\r\n", False, True, id="white-space-json"),
        pytest.param(b"<html>\n<body>no\n</body></html>\n", False, True, id="page-for-json"),
        pytest.param(b"[]\n", False, True, id="list-for-json"),
        pytest.param(b"upstream error\n", False, True, id="text-for-json"),
        pytest.param(b": only a comment\n\n", False, True, id="stream-without-an-event-for-json"),
        pytest.param(b"data: " + START + b"\n\n", False, False, id="stream-for-json"),
        pytest.param(b"<html>\n<body>no\n</body></html>\n", True, False, id="page-for-a-stream"),
        pytest.param(b"[]\n", True, False, id="list-for-a-stream"),
        pytest.param(b"upstream error\n", True, False, id="text-for-a-stream"),
        pytest.param(MARK[:1], True, True, id="one-byte-of-a-mark"),
        pytest.param(MARK[:2], True, True, id="two-bytes-of-a-mark"),
        pytest.param(MARK, True, False, id="only-a-mark"),
    ],
)
def test_a_window_answer_in_no_readable_form_is_refused(answer: bytes, streamed: bool, unread: bool) -> None:
    """An answer without any event is what the request asked for: refused for JSON, and passed on empty for a stream,
    also when it holds a text, of which nothing is passed on."""
    for pieces in splits(answer):
        meter = UsageMeter(window=True, streamed=streamed)
        for piece in pieces:
            meter.feed(piece)
        meter.finish()
        assert meter.unread is unread, pieces


@pytest.mark.parametrize(("size", "unread"), [(LIMIT, False), (LIMIT + 1, True)])
def test_a_window_stream_whose_first_line_is_too_long_is_refused(size: int, unread: bool) -> None:
    meter = UsageMeter(window=True, streamed=True)
    white = b" " * size
    for at in range(0, size, 64 * 1024):
        meter.feed(white[at : at + 64 * 1024])
    meter.feed(b'\nevent: ping\ndata: {"type":"ping"}\n\n')
    meter.finish()
    assert (meter.unread, meter.events) == (unread, [] if unread else [{"type": "ping"}])


# --------------------------------------------------------------------------------- the end of a request, both programs


class Upstream:
    """The connection to a provider and its answer in one."""

    status = 200
    length = 0

    def __init__(self, pieces: list[bytes], *, closes: bool) -> None:
        self.pieces = list(pieces)
        self.closes = closes

    def read1(self, _size: int) -> bytes:
        return self.pieces.pop(0) if self.pieces else b""

    def getheader(self, name: str) -> str | None:
        return "text/event-stream" if name == "Content-Type" else None

    def close(self) -> None:
        if not self.closes:
            raise RuntimeError("close")


class Journal:
    def __init__(self, fails: Exception | None) -> None:
        self.fails = fails
        self.records: list[dict[str, Any]] = []

    def append(self, _kind: str, body: dict[str, Any], _session_id: str) -> int:
        if self.fails is not None:
            raise self.fails
        self.records.append(body)
        return len(self.records)


FIRST = "first"
SECOND = "second"
ANSWERS = {
    FIRST: [b"data: " + START + b"\n\n", b'data: {"type":"message_delta","usage":{"output_tokens":9,"cost":0.5}}\n\n'],
    SECOND: [
        b'data: {"type":"response.created"}\n\n',
        b"data: "
        + json.dumps({"type": "response.completed", "response": {"usage": {"output_tokens": 9}}}).encode()
        + b"\n\n",
    ],
}


def answered(program: str, gateway: Any, upstream: Any) -> tuple[Any, Any]:
    """The answer of a forwarded request as its program reads it, and its meter; the request holds a slot."""
    slot = gateway.model_slot()
    assert slot.take()
    if program == FIRST:
        credential = parse_credential(credential_body("api_key", "http://127.0.0.1:9"))
        usage = UsageMeter()
        call = _Call(SESSION_ID, OPUS, b"{}", record_usage=True)
        return gateway._relay(upstream, upstream, call, credential=credential, meter=usage, slot=slot), usage
    credential = parse_credential(credential_body("openai_api_key", "http://127.0.0.1:9"))
    meter = ResponsesMeter(status=200)
    relayed: Any = SimpleNamespace(
        checked=SimpleNamespace(model=PROGRAM_MODEL), raw=b"{}", control=gateway.control, session_id=SESSION_ID
    )
    journal = relay_gateway._journal(gateway, relayed, credential, upstream)
    return relay_gateway._Metered(upstream, upstream, meter, journal, slot), meter


@pytest.mark.parametrize("program", [FIRST, SECOND])
@pytest.mark.parametrize(("missing", "counts"), [(0, True), (1, True), (2, True), (3, False)])
def test_the_last_event_counts_without_its_empty_line(program: str, missing: int, counts: bool) -> None:
    """One rule for both programs: an answer broken off after the last byte of an event's data has said what it used;
    broken off one byte earlier it has not, and what the events before said stays."""
    answer = b"".join(ANSWERS[program])
    control: Any = Journal(None)
    body, _meter = answered(program, Gateway(control), Upstream([answer[: len(answer) - missing]], closes=True))
    assert b"".join(body) == answer[: len(answer) - missing]
    [record] = control.records
    assert record["output_tokens"] == (9 if counts else 1 if program == FIRST else 0)


def broken(*_args: Any) -> None:
    raise RuntimeError("some of the content")


@pytest.mark.parametrize("left", [False, True], ids=["read-through", "left-early"])
@pytest.mark.parametrize(
    ("program", "fails", "line"),
    [
        *((program, "nothing", None) for program in (FIRST, SECOND)),
        *((program, "close", None) for program in (FIRST, SECOND)),
        *((program, "feed", "reading the usage of an answer failed: RuntimeError") for program in (FIRST, SECOND)),
        *((program, "finish", "reading the usage of an answer failed: RuntimeError") for program in (FIRST, SECOND)),
        (FIRST, "charge", "charging the usage of an answer failed: RuntimeError"),
        *((program, "journal", "journal usage failed: RuntimeError") for program in (FIRST, SECOND)),
        *((program, "journal-refuses", "journal usage failed: journal_full") for program in (FIRST, SECOND)),
        *((program, "journal-and-its-line", None) for program in (FIRST, SECOND)),
    ],
)
def test_whatever_fails_at_the_end_of_a_request_costs_neither_answer_nor_slot(
    monkeypatch: pytest.MonkeyPatch, *, program: str, fails: str, line: str | None, left: bool
) -> None:
    """Every byte arrives, the slot is free again, the record is written unless the journal is what fails, and a line
    without any content says what failed; one that cannot be written fails nothing either."""
    monkeypatch.setattr(gateway_module, "MAX_MODEL_REQUESTS", 1)
    errors = io.StringIO()
    if fails == "journal-and-its-line":
        errors.close()
    monkeypatch.setattr(sys, "stderr", errors)
    failures = {
        "journal": RuntimeError("some of the content"),
        "journal-refuses": ApiSockError("journal_full"),
        "journal-and-its-line": ApiSockError("journal_full"),
    }
    control: Any = Journal(failures.get(fails))
    gateway = Gateway(control)
    pieces = ANSWERS[program]
    body, meter = answered(program, gateway, Upstream(pieces, closes=fails != "close"))
    if fails in ("feed", "finish"):
        monkeypatch.setattr(meter, fails, broken)
    if fails == "charge":
        monkeypatch.setattr(gateway.store, "charge", broken)
    reading = iter(body)
    assert next(reading) == pieces[0]
    assert not gateway.model_slot().take()  # still held while the answer is read
    if not left:
        assert list(reading) == pieces[1:]
    body.close()
    body.close()  # the end runs once
    assert gateway.model_slot().take()
    assert [record["status"] for record in control.records] == ([] if fails in failures else [200])
    if fails in ("nothing", "close", "charge", "finish"):
        first_event = 1 if program == FIRST else 0  # only the first program's wire names a count at the start
        assert control.records[0]["output_tokens"] == (first_event if left else 9)
    if fails == "journal-and-its-line":
        return
    said = [text for text in errors.getvalue().splitlines() if "named no usage" not in text]
    # an answer left before its cost is not charged
    assert said[:1] == ([] if line is None or (fails == "charge" and left) else [f"agent-guest-api: {line}"])
    assert "content" not in errors.getvalue().replace("content_type", "")
