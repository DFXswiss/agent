"""A WebSocket of the hosted orchestrator's tool through the relay, in the guest (`relaystream`, the ops `stream.*` on
`orch.sock` and the runner's routes `POST /v1/relay/{id}/stream/down|up`; 05-runner.md section 17.2a, ADR-5546).

The stream is opened by one journaled relay record with `upgrade` and only by the claimed orchestrator; its messages
pass in memory and in order, never through the journal; only the one who opened it knows its name, and the API process
of the sessions has no op for it; a hub that was not reached is told as that, never as a refusal; it ends with either
side, with a side that stopped asking and with the orchestrator.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from agent_guest import orchestrator, relaystream
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.config import GuestConfig
from agent_guest.control import ControlContext
from agent_guest.control_routes import orchestrator as routes
from agent_guest.orchestrator import Orchestrator, OrchestratorError, Record
from agent_guest.relaystream import StreamError, Streams
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, ControlClient
from tests.platform.guest.orchestrator.conftest import KEYS, OTHER_ID, set_state
from tests.platform.guest.orchestrator.test_orchestrator import answer_next, claimed, code
from tests.platform.guest.orchestrator.test_routes import claim, wait_relay

TARGET = "/v1/vnc/0193000a-0000-7000-8000-0000000000aa"
HEADERS = {
    "Agent-Key": "agent.0193000a00007000800000000000000b",
    "Agent-Time": "2026-11-25T10:00:00Z",
    "Agent-Nonce": "AAECAwQFBgcICQoLDA0ODw",
    "Agent-Signature": "A" * 86,
}
OPEN: dict[str, Any] = {"target": TARGET, "headers": HEADERS}
OPENED = {"status": 101, "headers": {}, "body": ""}
ONE, TWO = {"b": "AAEC"}, {"t": '{"type":"paired"}'}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def stream_of(streams: Streams, name: str = "s1") -> str:
    return streams.create(SESSION_ID, lambda: name)


# -- the store ---------------------------------------------------------------------------------------------------


def test_messages_pass_in_order_in_both_directions() -> None:
    streams = Streams()
    stream = stream_of(streams)
    streams.down(stream, [TWO, ONE])
    streams.down(stream, [ONE])
    assert streams.recv(stream, 0) == {"messages": [TWO, ONE, ONE], "end": None}
    assert streams.recv(stream, 0) == {"messages": [], "end": None}
    streams.send(stream, [ONE])
    streams.send(stream, [TWO])
    assert streams.up(stream, 0) == {"messages": [ONE, TWO], "end": None}


def test_a_long_poll_wakes_with_the_first_message() -> None:
    streams = Streams()
    stream = stream_of(streams)
    found: dict[str, Any] = {}
    thread = threading.Thread(target=lambda: found.update(streams.recv(stream, 10)), daemon=True)
    thread.start()
    streams.down(stream, [ONE])
    thread.join(5)
    assert found == {"messages": [ONE], "end": None}


def test_one_call_takes_one_batch_and_names_the_end_after_the_last_message() -> None:
    streams = Streams()
    stream = stream_of(streams)
    for _ in range(2):
        streams.down(stream, [ONE] * relaystream.MAX_BATCH)
    streams.down(stream, [TWO], "closed")
    first = streams.recv(stream, 0)
    assert (len(first["messages"]), first["end"]) == (relaystream.MAX_BATCH, None)
    assert streams.recv(stream, 0)["end"] is None
    assert streams.recv(stream, 0) == {"messages": [TWO], "end": "closed"}


@pytest.mark.parametrize("closer", ["tool", "runner"])
def test_a_stream_either_side_closed_is_gone_for_both(closer: str) -> None:
    streams = Streams()
    stream = stream_of(streams)
    if closer == "tool":
        streams.send(stream, [ONE], "closed")
        assert streams.up(stream, 0) == {"messages": [ONE], "end": "closed"}  # the runner learns it with the rest
    else:
        streams.down(stream, [ONE], "unreachable")
        assert streams.recv(stream, 0) == {"messages": [ONE], "end": "unreachable"}
    for call in (
        lambda: streams.send(stream, [ONE]),
        lambda: streams.down(stream, [ONE]),
        lambda: streams.recv(stream, 0),
        lambda: streams.up(stream, 0),
    ):
        with pytest.raises(StreamError) as error:
            call()
        assert error.value.code == "not_found"
    assert streams.count() == 0


def test_a_side_that_stops_asking_ends_the_stream() -> None:
    clock = Clock()
    streams = Streams(clock)
    abandoned, lost = stream_of(streams, "s1"), stream_of(streams, "s2")
    clock.now += relaystream.IDLE_SECONDS - 1
    streams.recv(lost, 0)  # the tool still asks for this one, the runner for the other
    streams.up(abandoned, 0)
    clock.now += 2
    assert streams.up(abandoned, 0) == {"messages": [], "end": "abandoned"}
    assert streams.recv(lost, 0) == {"messages": [], "end": "unreachable"}  # the runner is gone: nobody refused
    clock.now += relaystream.IDLE_SECONDS + 1
    assert streams.count() == 0  # an end nobody fetched is forgotten


def test_no_more_streams_than_the_bound_and_none_of_an_unknown_name() -> None:
    streams = Streams()
    for index in range(relaystream.MAX_STREAMS):
        stream_of(streams, f"s{index}")
    made: list[str] = []

    def make() -> str:
        made.append("more")
        return "more"

    with pytest.raises(StreamError) as error:
        streams.create(SESSION_ID, make)
    assert (error.value.code, made) == ("busy", [])  # nothing is journaled for a stream that does not open
    streams.drop("s0")
    assert stream_of(streams, "again") == "again"
    for call in (lambda: streams.recv("other", 0), lambda: streams.send("other", [ONE])):
        with pytest.raises(StreamError) as error:
            call()
        assert error.value.code == "not_found"


def test_a_reader_that_does_not_keep_up_ends_the_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relaystream, "MAX_QUEUE", 2)
    monkeypatch.setattr(relaystream, "WAIT_SECONDS", 0.05)
    streams = Streams()
    stream = stream_of(streams)
    streams.down(stream, [ONE, ONE])
    with pytest.raises(StreamError):
        streams.down(stream, [ONE])
    assert streams.recv(stream, 0) == {"messages": [ONE, ONE], "end": "overflow"}


@pytest.mark.parametrize(
    "messages",
    [
        [{"b": "AA", "t": "x"}],
        [{"x": "AA"}],
        [{"b": 1}],
        ["AA"],
        [{"t": "x" * (relaystream.MAX_MESSAGE_CHARS + 1)}],
        [ONE] * (relaystream.MAX_BATCH + 1),
    ],
    ids=["two-forms", "unknown-form", "no-text", "no-object", "too-long", "too-many"],
)
def test_a_batch_of_another_form_is_refused(messages: list[Any]) -> None:
    streams = Streams()
    stream = stream_of(streams)
    with pytest.raises(StreamError) as error:
        streams.send(stream, messages)
    assert error.value.code == "request_invalid"
    with pytest.raises(StreamError):
        streams.down(stream, [ONE], "abandoned")  # an end a side may not name


# -- the orchestrator's ops ------------------------------------------------------------------------------------------


def hub_relays(context: ControlContext) -> list[dict[str, Any]]:
    records, _ = context.journal.read(after=0, limit=1000)
    return [record for record in records if record["kind"] == "hub.relay"]


def test_the_claimed_orchestrator_opens_a_stream_with_one_journaled_upgrade(
    orch: Orchestrator, context: ControlContext, session: Session
) -> None:
    claimed(orch, context, session)
    thread = answer_next(context, OPENED)
    opened = orch.stream_open(OPEN)
    thread.join(5)
    [record] = hub_relays(context)
    assert record["session_id"] == SESSION_ID
    assert record["body"] == {
        "pending_id": opened["stream"],
        "method": "GET",
        "target": TARGET,
        "headers": HEADERS,
        "body": "",
        "upgrade": "websocket",
    }
    assert opened == {"status": 101, "stream": record["body"]["pending_id"]}
    stream = opened["stream"]
    orch.streams.down(stream, [TWO, ONE])
    assert orch.stream_recv({"stream": stream, "wait": 0}) == {"messages": [TWO, ONE], "end": None}
    assert orch.stream_send({"stream": stream, "messages": [ONE]}) == {}
    assert orch.streams.up(stream, 0) == {"messages": [ONE], "end": None}
    assert len(hub_relays(context)) == 1  # no message of a stream is ever journaled
    assert orch.stream_send({"stream": stream, "messages": [], "end": "closed"}) == {}
    assert orch.streams.up(stream, 0) == {"messages": [], "end": "closed"}


def test_the_hubs_own_status_is_the_answer_and_leaves_no_stream(
    orch: Orchestrator, context: ControlContext, session: Session
) -> None:
    claimed(orch, context, session)
    thread = answer_next(context, {"status": 403, "headers": {}, "body": ""})
    assert orch.stream_open(OPEN) == {"status": 403}
    thread.join(5)
    assert orch.streams.count() == 0


@pytest.mark.parametrize(
    "case",
    [({"error": "hub_unreachable"}, "hub_unreachable"), ({"error": "refused"}, "refused"), (None, "timeout")],
    ids=["hub_unreachable", "refused", "timeout"],
)
def test_a_hub_that_was_not_reached_is_told_as_that_never_as_a_refusal(
    orch: Orchestrator,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[dict[str, Any] | None, str],
) -> None:
    answer, expected = case
    claimed(orch, context, session)
    monkeypatch.setattr(orchestrator, "RELAY_WAIT_SECONDS", 0.05 if answer is None else 5.0)
    thread = None if answer is None else answer_next(context, answer)
    with pytest.raises(OrchestratorError) as error:
        orch.stream_open(OPEN)
    if thread is not None:
        thread.join(5)
    assert code(error) == expected
    assert orch.streams.count() == 0


def test_no_stream_without_the_claim_or_for_an_ended_session(
    orch: Orchestrator, context: ControlContext, session: Session
) -> None:
    for record in (None, Record(SESSION_ID, "keys", KEYS), Record(SESSION_ID, "handover", KEYS, "x")):
        orch._save(record)
        with pytest.raises(OrchestratorError) as error:
            orch.stream_open(OPEN)
        assert code(error) == "refused"
    orch._save(Record(SESSION_ID, "claimed", KEYS, "x"))
    set_state(context, "failed")
    with pytest.raises(OrchestratorError) as error:
        orch.stream_open(OPEN)
    assert code(error) == "refused"
    orch._save(Record(OTHER_ID, "claimed", KEYS, "x"))  # a record of a session the VM does not know
    with pytest.raises(OrchestratorError) as error:
        orch.stream_open(OPEN)
    assert code(error) == "refused"
    assert hub_relays(context) == []


@pytest.mark.parametrize(
    "args",
    [
        {"target": TARGET},
        {**OPEN, "upgrade": "websocket"},
        {**OPEN, "target": "https://other.example" + TARGET},
        {**OPEN, "headers": {**HEADERS, "Cookie": "a=b"}},
    ],
)
def test_a_malformed_open_is_refused_before_it_is_journaled(
    orch: Orchestrator, context: ControlContext, session: Session, args: dict[str, Any]
) -> None:
    claimed(orch, context, session)
    with pytest.raises(OrchestratorError) as error:
        orch.stream_open(args)
    assert code(error) == "request_invalid"
    assert hub_relays(context) == []
    assert orch.streams.count() == 0


def test_the_calls_of_a_stream_take_only_its_own_form(
    orch: Orchestrator, context: ControlContext, session: Session
) -> None:
    claimed(orch, context, session)
    stream = orch.streams.create(SESSION_ID, lambda: "s1")
    for call, args in (
        (orch.stream_send, {"stream": stream}),
        (orch.stream_send, {"stream": stream, "messages": [ONE], "end": "unreachable"}),  # only the runner says that
        (orch.stream_send, {"stream": stream, "messages": [ONE], "more": 1}),
        (orch.stream_recv, {"stream": stream}),
        (orch.stream_recv, {"stream": stream, "wait": "1"}),
        (orch.stream_recv, {"stream": 1, "wait": 1}),
    ):
        with pytest.raises(OrchestratorError) as error:
            call(args)
        assert code(error) == "request_invalid"
    with pytest.raises(OrchestratorError) as error:
        orch.stream_recv({"stream": "another", "wait": 0})
    assert code(error) == "not_found"


def test_the_streams_end_with_the_orchestrator(orch: Orchestrator, context: ControlContext, session: Session) -> None:
    claimed(orch, context, session)
    thread = answer_next(context, OPENED)
    stream = orch.stream_open(OPEN)["stream"]
    thread.join(5)
    orch.end_pairing(SESSION_ID, str(KEYS["pairing_id"]))  # revoked at the hub: the runner ends the orchestrator
    assert orch.stream_recv({"stream": stream, "wait": 0}) == {"messages": [], "end": "ended"}
    with pytest.raises(StreamError):
        orch.streams.down(stream, [ONE])


# -- over the two sockets ----------------------------------------------------------------------------------------


@pytest.mark.usefixtures("orch", "session")
def test_a_stream_over_orch_sock_and_the_runners_routes(
    guest_config: GuestConfig, control_client: ControlClient, context: ControlContext, api_client: ApiClient
) -> None:
    claim(control_client, context)
    tool = ApiClient(guest_config.orch_socket, timeout=10.0)
    try:
        found: dict[str, Any] = {}
        thread = threading.Thread(target=lambda: found.update(tool.call("stream.open", dict(OPEN))), daemon=True)
        thread.start()
        pending = wait_relay(context)
        assert control_client.request("POST", f"/v1/relay/{pending}/answer", OPENED).status == 200
        thread.join(5)
        assert found == {"status": 101, "stream": pending}
        down = f"/v1/relay/{pending}/stream/down"
        reply = control_client.request("POST", down, {"messages": [TWO, ONE]})
        assert (reply.status, reply.json()) == (200, {})
        assert tool.call("stream.recv", {"stream": pending, "wait": 5}) == {"messages": [TWO, ONE], "end": None}
        assert tool.call("stream.send", {"stream": pending, "messages": [ONE]}) == {}
        reply = control_client.request("POST", f"/v1/relay/{pending}/stream/up", {"wait": 5})
        assert (reply.status, reply.json()) == (200, {"messages": [ONE], "end": None})
        # the routes take only the contract's form
        assert control_client.request("POST", down, {"messages": [{"b": "not base64!"}]}).status == 400
        assert control_client.request("POST", down, {"messages": [], "end": "abandoned"}).status == 400
        assert control_client.request("POST", f"/v1/relay/{pending}/stream/up", {"wait": 26}).status == 400
        # a stream nobody opened is unknown to both sides, and the sessions' API process has no op for a stream
        reply = control_client.request("POST", f"/v1/relay/{OTHER_ID}/stream/down", {"messages": [ONE]})
        assert (reply.status, reply.json()) == (404, {"error": "not_found"})
        with pytest.raises(ApiSockError) as error:
            tool.call("stream.recv", {"stream": OTHER_ID, "wait": 0})
        assert error.value.code == "not_found"
        for op in ("stream.open", "stream.send", "stream.recv"):
            assert op in routes.OPS
            assert op not in routes.API_OPS
            with pytest.raises(ApiSockError) as error:
                api_client.call(op, {"stream": pending, "wait": 0})
            assert error.value.code == "not_found"
        # the hub closes: the tool reads the rest and the end, then the stream is gone
        assert control_client.request("POST", down, {"messages": [ONE], "end": "closed"}).status == 200
        assert tool.call("stream.recv", {"stream": pending, "wait": 5}) == {"messages": [ONE], "end": "closed"}
        assert control_client.request("POST", f"/v1/relay/{pending}/stream/up", {"wait": 0}).status == 404
    finally:
        tool.close()
