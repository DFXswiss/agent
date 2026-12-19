"""The runner's end of a placed run's stream (`agent_runner.runplace.stream`), its production wiring
(`agent_runner.runplace.wiring`) and its reconcile step (`agent_runner.runplace.reconcile`)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.runplace import reconcile, stream, wiring
from agent_runner.runplace.source import Keys, Source
from agent_runner.runplace.target import Target

CLIENT = SimpleNamespace(
    signer=SimpleNamespace(sign=lambda *_args: SimpleNamespace(headers={"Agent-Key": "k"})),
    origin=SimpleNamespace(ws_base_url="ws://hub"),
)


class Socket:
    def __init__(self, incoming: list[Any], *, fail_send: Exception | None = None) -> None:
        self.incoming, self.fail_send = list(incoming), fail_send
        self.sent: list[bytes | str] = []

    async def send(self, message: bytes | str) -> None:
        if self.fail_send is not None:
            raise self.fail_send
        self.sent.append(message)

    async def recv(self) -> bytes | str:
        if not self.incoming:
            await asyncio.sleep(10)
        item = self.incoming.pop(0)
        if isinstance(item, Exception):
            raise item
        return cast(bytes | str, item)


def connect_to(socket: Socket | Exception, seen: list[tuple[str, dict[str, str]]] | None = None) -> Any:
    def connect(url: str, headers: Any) -> Any:
        if seen is not None:
            seen.append((url, dict(headers)))

        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Socket]:
            if isinstance(socket, Exception):
                raise socket
            yield socket

        return opened()

    return connect


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_a_paired_stream_names_its_role_in_the_signed_path() -> None:
    seen: list[tuple[str, dict[str, str]]] = []
    socket = Socket([stream.PAIRED, stream.STORED])

    async def body() -> tuple[bytes, bytes]:
        async with stream.opened(CLIENT, "p1", "workspace", "source", connect=connect_to(socket, seen)) as opened:
            await opened.send(stream.part_record(3, b"sealed"))
            return await stream.receive(opened, 1)

    assert run(body()) == (stream.STORED, b"")
    assert seen == [("ws://hub/v1/device/run-placements/p1/stream/workspace/source", {"Agent-Key": "k"})]
    assert socket.sent == [stream.PART + (3).to_bytes(4, "big") + b"sealed"]


@pytest.mark.parametrize(
    "socket",
    [
        OSError("refused"),
        Socket(["not paired"]),
        Socket([ConnectionError("closed")]),
    ],
    ids=["no-socket", "not-paired", "closed-before-pairing"],
)
def test_a_stream_that_cannot_pair_is_broken(socket: Any) -> None:
    async def body() -> None:
        async with stream.opened(CLIENT, "p1", "result", "target", connect=connect_to(socket)):
            pass

    with pytest.raises(stream.StreamBroken):
        run(body())


def test_a_silent_peer_before_pairing_is_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "PAIR_SECONDS", 0.01)

    async def body() -> None:
        async with stream.opened(CLIENT, "p1", "result", "target", connect=connect_to(Socket([]))):
            pass

    with pytest.raises(stream.StreamBroken):
        run(body())


def test_a_cancel_while_waiting_for_the_pairing_closes_the_socket() -> None:
    closed: list[bool] = []

    def connect(url: str, headers: Any) -> Any:
        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Socket]:
            try:
                yield Socket([])
            finally:
                closed.append(True)

        return opened()

    async def body() -> None:
        async with stream.opened(CLIENT, "p1", "result", "target", connect=connect):
            pass

    async def cancelled() -> None:
        task = asyncio.ensure_future(body())
        await asyncio.sleep(0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    run(cancelled())
    assert closed == [True]


def test_the_callers_own_error_passes_unchanged() -> None:
    async def body() -> None:
        async with stream.opened(CLIENT, "p1", "result", "target", connect=connect_to(Socket([stream.PAIRED]))):
            raise KeyError("mine")

    with pytest.raises(KeyError):
        run(body())


def test_transport_failures_of_a_paired_stream_are_broken() -> None:
    async def body(socket: Socket, *, send: bool) -> None:
        async with stream.opened(CLIENT, "p1", "result", "target", connect=connect_to(socket)) as opened:
            if send:
                await opened.send(b"T")
            else:
                await stream.receive(opened)

    with pytest.raises(stream.StreamBroken):
        run(body(Socket([stream.PAIRED], fail_send=ConnectionError("gone")), send=True))
    with pytest.raises(stream.StreamBroken):
        run(body(Socket([stream.PAIRED, ConnectionError("gone")]), send=False))


@pytest.mark.parametrize("message", ["text", b""], ids=["text", "empty"])
def test_a_record_of_another_form_is_broken(message: Any) -> None:
    with pytest.raises(stream.StreamBroken):
        run(stream.receive(Socket([message])))


def test_a_silent_peer_is_broken() -> None:
    with pytest.raises(stream.StreamBroken):
        run(stream.receive(Socket([]), 0.01))


def test_the_bodies_of_the_records() -> None:
    record = stream.sealed_record(stream.RESULT, b"sealed", "sig")
    assert stream.sealed_body(record[1:]) == (b"sealed", "sig")
    for body in (b"{", json.dumps({"sealed": "AA", "sig": 7}).encode(), json.dumps({"sig": "x"}).encode()):
        with pytest.raises(stream.StreamBroken):
            stream.sealed_body(body)
    assert stream.part_body((5).to_bytes(4, "big") + b"x") == (5, b"x")
    with pytest.raises(stream.StreamBroken):
        stream.part_body(b"\x00\x00\x00\x05")


def test_the_device_websocket_options() -> None:
    manager = stream.websocket_connect("ws://127.0.0.1:9/x", {"Agent-Key": "k"})
    assert manager is not None


# -- wiring and the reconcile step ---------------------------------------------------------------------------------


def context(monkeypatch: pytest.MonkeyPatch, *, enrolled: bool = True, runs: Any = None) -> Any:
    from agent_runner.central import operations  # noqa: PLC0415
    from agent_runner.sync import runtime as runtime_module  # noqa: PLC0415
    from agent_runner.workvm import service  # noqa: PLC0415

    sync = SimpleNamespace(client=CLIENT) if enrolled else None
    monkeypatch.setattr(runtime_module, "runtime", lambda _context: sync)
    peer = SimpleNamespace(kem=b"k" * 32, sig=b"s" * 32)
    monkeypatch.setattr(operations, "device_keys", lambda _context: lambda device: peer if device == "known" else None)
    monkeypatch.setattr(service, "testruns_for", lambda _context: runs)
    keys = SimpleNamespace(kem_key=lambda: "kem", signing_key=lambda: "sig")
    return SimpleNamespace(
        identity=SimpleNamespace(keys=keys, device=SimpleNamespace(device_id="device-a")),
        config=SimpleNamespace(workvm_queue_seconds=900),
        log=io.StringIO(),
    )


def test_the_source_is_built_from_the_devices_own_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    found = wiring.source_for(context(monkeypatch))
    assert isinstance(found, Source)
    assert (found.device, found.kem, found.signing, found.queue_seconds) == ("device-a", "kem", "sig", 900.0)
    assert found.peer_keys("known") == Keys(kem=b"k" * 32, sig=b"s" * 32)
    assert found.peer_keys("stranger") is None
    found.log("runner.runplace test")
    assert wiring.source_for(context(monkeypatch, enrolled=False)) is None
    no_identity = context(monkeypatch)
    no_identity.identity = None
    assert wiring.source_for(no_identity) is None


def test_the_target_is_built_once_and_only_with_work_vms(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = SimpleNamespace(workvms=SimpleNamespace(deps=SimpleNamespace(scratch="/tmp/s")))
    ctx = context(monkeypatch, runs=runs)
    target = wiring.target_for(ctx)
    assert isinstance(target, Target)
    assert wiring.target_for(ctx) is target
    assert wiring.target_for(context(monkeypatch, runs=None)) is None


def test_the_reconcile_step_follows_the_listed_orders(monkeypatch: pytest.MonkeyPatch) -> None:
    followed: list[list[Any]] = []
    target = SimpleNamespace(follow=followed.append)
    found: dict[str, Any] = {"target": target}
    monkeypatch.setattr(reconcile, "target_for", lambda _context: found["target"])
    run(reconcile.step(cast(Any, SimpleNamespace(desired=None, context=None))))
    run(reconcile.step(cast(Any, SimpleNamespace(desired={}, context=None))))
    run(reconcile.step(cast(Any, SimpleNamespace(desired={"run_placements": [{"placement_id": "p"}]}, context=None))))
    found["target"] = None
    run(reconcile.step(cast(Any, SimpleNamespace(desired={"run_placements": []}, context=None))))
    assert followed == [[{"placement_id": "p"}]]
    assert [step.name for step in reconcile.STEPS] == ["run_placements"]


def test_the_work_vm_service_wires_the_source_and_the_restart_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    """`agent_runner.workvm.service`: the session's side comes from `wiring.source_for`, and a placed run that ended in
    a restart asks the hub to cancel its attempt with the reason `restart`."""
    from agent_runner.workvm import service  # noqa: PLC0415

    marker = object()
    monkeypatch.setattr(wiring, "source_for", lambda found: (marker, found))
    assert service._placed_source("ctx") == (marker, "ctx")
    posted: list[tuple[Any, str, Any]] = []

    class Link:
        def __init__(self, context: Any) -> None:
            self.context = context

        async def post(self, path: str, body: Any) -> Any:
            posted.append((self.context, path, body))
            return {}

    monkeypatch.setattr(service, "HubLink", Link)
    run(service._placement_cancel("ctx")("p1"))
    assert posted == [("ctx", "/v1/device/run-placements/cancel", {"placement_id": "p1", "reason": "restart"})]
