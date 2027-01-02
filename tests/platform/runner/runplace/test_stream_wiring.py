"""The runner's end of a placed run's stream over its device socket (`agent_runner.runplace.stream.Channel`), its
production wiring (`agent_runner.runplace.wiring`), its reconcile step (`agent_runner.runplace.reconcile`) and the work
VM service's hooks.

The channel is driven as `agent_runner.sync.ws` drives it: `attach` with the socket's send, `deliver` with the hub's
frames. A `Hub` here answers like `agent_hub.runplace.stream`: it pairs the two ends of a phase and hands every
`run.data` and `run.credit` frame of one end to the other (as frames to the other end's channel), counting credit.
"""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.runplace import reconcile, stream, wiring
from agent_runner.runplace.source import Keys, Source
from agent_runner.runplace.target import Target
from agent_runner.workvm import runremains

PLACEMENT = "0193002d-0000-7000-8000-0000000000d1"


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


class Hub:
    """Two channels (one device each, or one channel holding both roles) joined like the hub joins two sockets."""

    def __init__(self, *, same: bool = False, refuse: str | None = None, hold: bool = False) -> None:
        self.source = stream.Channel()
        self.target = self.source if same else stream.Channel()
        self.refuse, self.hold = refuse, hold
        self.frames: list[dict[str, Any]] = []
        self.joined: dict[str, stream.Channel] = {}
        self.held: list[tuple[stream.Channel, dict[str, Any]]] = []
        self.source.attach(lambda text: self._take(self.source, text))
        if not same:
            self.target.attach(lambda text: self._take(self.target, text))

    async def _take(self, channel: stream.Channel, text: str) -> None:
        frame = json.loads(text)
        assert text.startswith(stream.RUN_FRAME)
        self.frames.append(frame)
        role, kind = frame["role"], frame["type"]
        if kind == "run.open":
            if self.refuse is not None:
                channel.deliver({**frame, "type": "run.closed", "reason": self.refuse})
                return
            self.joined[role] = channel
            if len(self.joined) == 2:
                for name, end in self.joined.items():
                    end.deliver({**frame, "type": "run.paired", "role": name})
            return
        if kind in ("run.data", "run.credit"):
            peer = "target" if role == "source" else "source"
            delivered = {**frame, "role": peer}
            if self.hold and kind == "run.data":
                self.held.append((self.joined[peer], delivered))
                return
            self.joined[peer].deliver(delivered)


def test_two_ends_pair_and_a_record_larger_than_a_fragment_arrives_whole() -> None:
    hub = Hub()
    record = bytes(range(256)) * 600  # 150 KiB: four fragments

    async def body() -> bytes:
        async def source() -> None:
            async with stream.opened(hub.source, PLACEMENT, "workspace", "source") as end:
                await end.send(record)
                assert await stream.receive(end, 5) == (stream.STORED, b"")

        async def target() -> bytes:
            async with stream.opened(hub.target, PLACEMENT, "workspace", "target") as end:
                found = await end.recv()
                await end.send(stream.STORED)
                return cast(bytes, found)

        got, _ = await asyncio.gather(target(), source())
        return got

    assert run(body()) == record
    data = [frame for frame in hub.frames if frame["type"] == "run.data" and frame["role"] == "source"]
    assert [frame["more"] for frame in data] == [True, True, True, False]
    assert all(len(frame["data"]) <= 4 * stream.FRAGMENT_BYTES // 3 + 4 for frame in data)
    assert "run.close" in [frame["type"] for frame in hub.frames if frame["role"] == "source"]


def test_one_device_holds_both_roles_on_one_channel() -> None:
    hub = Hub(same=True)

    async def body() -> bytes:
        async def source() -> None:
            async with stream.opened(hub.source, PLACEMENT, "result", "source") as end:
                await end.send(stream.TAKEN)

        async def target() -> bytes:
            async with stream.opened(hub.source, PLACEMENT, "result", "target") as end:
                return cast(bytes, await end.recv())

        got, _ = await asyncio.gather(target(), source())
        return got

    assert run(body()) == stream.TAKEN


def test_a_sender_without_credit_waits_and_a_reader_that_lags_grants_none() -> None:
    """The receiver grants `WINDOW` fragments, then one per fragment it took while fewer than `HELD_RECORDS` whole
    records wait for its reader: a sender facing a reader that does not read stops there - nothing piles up."""
    hub = Hub()
    piece = b"x" * stream.FRAGMENT_BYTES

    async def body() -> int:
        sent = 0

        async def source() -> None:
            nonlocal sent
            async with stream.opened(hub.source, PLACEMENT, "workspace", "source") as end:
                for _ in range(100):
                    await end.send(piece)
                    sent += 1

        async def target() -> None:
            async with stream.opened(hub.target, PLACEMENT, "workspace", "target"):
                await asyncio.sleep(0.2)  # the reader never reads

        task = asyncio.ensure_future(source())
        await target()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return sent

    # the window, and one more credit for each record taken while fewer than `HELD_RECORDS` waited
    assert run(body()) == stream.WINDOW + stream.HELD_RECORDS - 1


def test_credit_held_at_the_hub_stops_the_sender_at_its_window() -> None:
    """While the hub does not hand the data on (a slow receiver socket), the sender spends its window and waits."""
    hub = Hub(hold=True)

    async def body() -> int:
        sent = 0

        async def source() -> None:
            nonlocal sent
            async with stream.opened(hub.source, PLACEMENT, "workspace", "source") as end:
                while True:
                    await end.send(b"y")
                    sent += 1

        async def target() -> None:
            async with stream.opened(hub.target, PLACEMENT, "workspace", "target"):
                await asyncio.sleep(0.2)

        task = asyncio.ensure_future(source())
        await target()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return sent

    assert run(body()) == stream.WINDOW
    assert len(hub.held) == stream.WINDOW


@pytest.mark.parametrize("reason", ["not_found", "role_taken"])
def test_an_end_the_hub_refuses_is_broken(reason: str) -> None:
    hub = Hub(refuse=reason)

    async def body() -> None:
        async with stream.opened(hub.source, PLACEMENT, "workspace", "source"):
            pass

    with pytest.raises(stream.StreamBroken, match=reason):
        run(body())


def test_an_end_whose_peer_never_joins_is_unpaired(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "PAIR_SECONDS", 0.01)

    async def body() -> None:
        async with stream.opened(Hub().source, PLACEMENT, "workspace", "source"):
            pass

    with pytest.raises(stream.StreamBroken, match="unpaired"):
        run(body())


def test_no_socket_and_a_second_end_of_a_role_are_broken() -> None:
    async def body() -> None:
        async with stream.opened(stream.Channel(), PLACEMENT, "workspace", "source"):
            pass

    with pytest.raises(stream.StreamBroken, match="socket_closed"):
        run(body())
    hub = Hub()

    async def twice() -> None:
        hub.source.ends[(PLACEMENT, "workspace", "source")] = stream.End(hub.source, PLACEMENT, "workspace", "source")
        async with stream.opened(hub.source, PLACEMENT, "workspace", "source"):
            pass

    with pytest.raises(stream.StreamBroken, match="busy"):
        run(twice())


def test_the_end_of_the_socket_breaks_every_open_end() -> None:
    hub = Hub()

    async def body() -> None:
        async def source() -> None:
            async with stream.opened(hub.source, PLACEMENT, "workspace", "source") as end:
                await end.recv()

        async def target() -> None:
            async with stream.opened(hub.target, PLACEMENT, "workspace", "target"):
                await asyncio.sleep(0.05)
                hub.source.detach()
                await asyncio.sleep(0.05)

        await asyncio.gather(source(), target())

    with pytest.raises(stream.StreamBroken, match="socket_closed"):
        run(body())


def test_a_fragment_of_another_form_or_beyond_the_record_bound_breaks_the_end() -> None:
    channel = stream.Channel()

    def paired() -> stream.End:
        made = stream.End(channel, PLACEMENT, "workspace", "target")
        made.take({"type": "run.paired"})
        return made

    end = paired()
    end.take({"type": "run.data", "data": "!!", "more": False})
    assert end.broken == "record_invalid"
    big = paired()
    big.partial = bytearray(stream.RECORD_MAX)
    big.take({"type": "run.data", "data": b64u_encode(b"z"), "more": True})
    assert big.broken == "record_too_large"
    wide = paired()
    wide.take({"type": "run.credit", "n": stream.WINDOW})
    assert (wide.credit, wide.broken) == (stream.WINDOW, None)
    wide.take({"type": "run.credit", "n": 1})
    assert (wide.credit, wide.broken) == (stream.WINDOW, "flow")
    for amount in (0, -1, stream.WINDOW + 1, True, "4", None):
        other = paired()
        other.take({"type": "run.credit", "n": amount})
        assert (other.credit, other.broken) == (0, "flow")
    channel.deliver({"type": "run.data", "placement": "other", "phase": "workspace", "role": "target"})


def test_an_end_ignores_the_frames_of_the_transfer_before_it_until_it_is_paired() -> None:
    """Frames of the transfer this device left arrive under the key of the end that opened the phase again: before its
    own `run.paired` it takes no fragment, no credit and no end of a paired transfer; afterwards it takes each."""
    end = stream.End(stream.Channel(), PLACEMENT, "calls", "source")
    end.take({"type": "run.data", "data": b64u_encode(b"late"), "more": False})
    end.take({"type": "run.credit", "n": stream.WINDOW})
    for reason in ("source_left", "target_left", "flow", "expired"):
        end.take({"type": "run.closed", "reason": reason})
    assert (end.paired.is_set(), end.hub_closed, end.broken) == (False, False, None)
    assert (end.credit, end.owed, list(end.records)) == (0, 0, [])
    end.take({"type": "run.paired"})
    end.take({"type": "run.credit", "n": 2})
    assert (end.paired.is_set(), end.broken, end.credit) == (True, None, 2)
    end.take({"type": "run.closed", "reason": "target_left"})
    assert (end.hub_closed, end.broken) == (True, "target_left")


def test_a_credit_of_an_end_that_left_is_not_sent() -> None:
    """An end leaves with a credit not sent yet and opens the phase again at once: the credit does not follow the new
    `run.open`, where the hub would end the unpaired transfer (`flow`)."""
    sent: list[str] = []

    async def body() -> None:
        channel = stream.Channel()

        async def send(text: str) -> None:
            frame = json.loads(text)
            sent.append(frame["type"])
            if frame["type"] == "run.open":
                channel.deliver({**frame, "type": "run.paired"})

        channel.attach(send)
        for _ in range(2):
            async with channel.connect(PLACEMENT, "calls", "source"):
                pass  # left before the first grant was sent
        async with channel.connect(PLACEMENT, "calls", "source"):
            await asyncio.sleep(0.01)

    run(body())
    assert sent == ["run.open", "run.close"] * 2 + ["run.open", "run.credit", "run.close"]


@pytest.mark.parametrize("credit", [0, 5], ids=["waiting-for-credit", "with-credit"])
def test_an_end_that_left_sends_no_data_behind_the_next_opening(credit: int) -> None:
    """A sender still holds an end that left while the phase is opened again: it breaks at once, also while it waits
    for credit, and none of its data follows the new `run.open`, where the hub would end the transfer (`flow`)."""
    sent: list[str] = []

    async def body() -> None:
        channel = stream.Channel()

        async def send(text: str) -> None:
            frame = json.loads(text)
            sent.append(frame["type"])
            if frame["type"] == "run.open":
                channel.deliver({**frame, "type": "run.paired"})

        channel.attach(send)
        async with channel.connect(PLACEMENT, "calls", "source") as old:
            waiting = asyncio.ensure_future(old.send(b"waits"))
            await asyncio.sleep(0.01)
            assert not waiting.done()
            if credit:
                waiting.cancel()
                channel.deliver(
                    {"type": "run.credit", "placement": PLACEMENT, "phase": "calls", "role": "source", "n": credit}
                )
        async with channel.connect(PLACEMENT, "calls", "source"):
            if not credit:
                with pytest.raises(stream.StreamBroken, match="left"):
                    await asyncio.wait_for(waiting, 5.0)
            with pytest.raises(stream.StreamBroken, match="left"):
                await asyncio.wait_for(old.send(b"late"), 5.0)

    run(body())
    assert "run.data" not in sent
    assert [kind for kind in sent if kind != "run.credit"] == ["run.open", "run.close"] * 2


@pytest.mark.parametrize("reason", ["busy", "not_found", "role_taken", "unpaired"])
def test_an_end_that_is_not_paired_takes_the_refusal_of_its_opening(reason: str) -> None:
    end = stream.End(stream.Channel(), PLACEMENT, "calls", "source")
    end.take({"type": "run.closed", "reason": reason})
    assert (end.hub_closed, end.broken) == (True, reason)


def test_the_bodies_of_the_records() -> None:
    record = stream.sealed_record(stream.RESULT, b"sealed", "sig")
    assert stream.sealed_body(record[1:]) == (b"sealed", "sig")
    for body in (b"{", json.dumps({"sealed": "AA", "sig": 7}).encode(), json.dumps({"sig": "x"}).encode()):
        with pytest.raises(stream.StreamBroken):
            stream.sealed_body(body)
    assert stream.part_body((5).to_bytes(4, "big") + b"x") == (5, b"x")
    with pytest.raises(stream.StreamBroken):
        stream.part_body(b"\x00\x00\x00\x05")


@pytest.mark.parametrize("message", ["text", b""])
def test_a_record_of_another_form_is_broken(message: Any) -> None:
    class One:
        async def recv(self) -> Any:
            return message

    with pytest.raises(stream.StreamBroken):
        run(stream.receive(cast(Any, One())))


def test_a_silent_peer_is_broken() -> None:
    class Silent:
        async def recv(self) -> Any:
            await asyncio.sleep(10)

    with pytest.raises(stream.StreamBroken):
        run(stream.receive(cast(Any, Silent()), 0.01))


def test_transport_failures_of_an_end_are_broken_and_the_callers_own_error_passes() -> None:
    class Failing:
        async def send(self, message: Any) -> None:
            raise ConnectionError("gone")

        async def recv(self) -> Any:
            raise OSError("reset")

    guarded = stream.Guarded(cast(Any, Failing()))
    with pytest.raises(stream.StreamBroken):
        run(guarded.send(b"x"))
    with pytest.raises(stream.StreamBroken):
        run(guarded.recv())

    async def body() -> None:
        async with stream.opened(Hub(same=True).source, PLACEMENT, "workspace", "source", connect=_paired):
            raise KeyError("own")

    with pytest.raises(KeyError):
        run(body())


def _paired(placement: str, phase: str, role: str) -> Any:
    import contextlib  # noqa: PLC0415

    @contextlib.asynccontextmanager
    async def opened() -> Any:
        yield SimpleNamespace()

    return opened()


def test_the_channel_of_a_daemon_is_built_once() -> None:
    context = SimpleNamespace()
    assert stream.channel_for(context) is stream.channel_for(context)


# -- wiring and the reconcile step ---------------------------------------------------------------------------------


def context(monkeypatch: pytest.MonkeyPatch, *, enrolled: bool = True, runs: Any = None, members: Any = None) -> Any:
    from agent_runner.central import operations  # noqa: PLC0415
    from agent_runner.orgs import book as book_module  # noqa: PLC0415
    from agent_runner.sync import runtime as runtime_module  # noqa: PLC0415
    from agent_runner.workvm import service  # noqa: PLC0415

    sync = SimpleNamespace(client=None) if enrolled else None
    monkeypatch.setattr(runtime_module, "runtime", lambda _context: sync)
    peer = SimpleNamespace(kem=b"k" * 32, sig=b"s" * 32)
    monkeypatch.setattr(operations, "device_keys", lambda _context: lambda device: peer if device == "known" else None)
    found = members or {}
    log = SimpleNamespace(state=SimpleNamespace(member=found.get))
    book = SimpleNamespace(acting_orgs=lambda: ["org-1", "org-2"], log=lambda org: log if org == "org-1" else None)
    monkeypatch.setattr(book_module, "book_for", lambda _context: book)
    monkeypatch.setattr(service, "testruns_for", lambda _context: runs)
    keys = SimpleNamespace(kem_key=lambda: "kem", signing_key=lambda: "sig")
    return SimpleNamespace(
        identity=SimpleNamespace(keys=keys, device=SimpleNamespace(device_id="device-a")),
        config=SimpleNamespace(workvm_queue_seconds=900),
        log=io.StringIO(),
    )


def test_the_source_is_built_from_the_devices_own_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context(monkeypatch)
    found = wiring.source_for(ctx)
    assert isinstance(found, Source)
    assert (found.device, found.kem, found.signing, found.queue_seconds) == ("device-a", "kem", "sig", 900.0)
    assert found.client is stream.channel_for(ctx)
    assert found.peer_keys("known", "org-1") == Keys(kem=b"k" * 32, sig=b"s" * 32)
    assert found.peer_keys("stranger", "org-1") is None
    found.log("runner.runplace test")
    assert wiring.source_for(context(monkeypatch, enrolled=False)) is None
    no_identity = context(monkeypatch)
    no_identity.identity = None
    assert wiring.source_for(no_identity) is None


def test_the_party_of_a_placed_work_vm_is_this_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """ML-18: the calls of a session's VM on another device take the identity, channel and peer keys of a placed run."""
    ctx = context(monkeypatch)
    found = wiring.party_for(ctx)
    assert found is not None
    assert (found.device, cast(object, found.signing)) == ("device-a", "sig")
    assert found.client is stream.channel_for(ctx)
    assert found.peer_keys("known", "org-1") == Keys(kem=b"k" * 32, sig=b"s" * 32)
    assert wiring.party_for(context(monkeypatch, enrolled=False)) is None


def test_an_own_devices_keys_come_from_its_organizations_verified_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """An own device of the run's organization (a device member without a platform certification) is verified by that
    organization's membership log, never another organization's; a platform device named there is
    not (its keys come only from the platform log), and neither is a user."""
    kem, sig = b64u_encode(b"K" * 32), b64u_encode(b"S" * 32)
    members = {
        "own": SimpleNamespace(kind="device", platform_seq=None, kem=kem, sig=sig),
        "platform": SimpleNamespace(kind="device", platform_seq=7, kem=kem, sig=sig),
        "user": SimpleNamespace(kind="user", platform_seq=None, kem=kem, sig=sig),
    }
    found = wiring.source_for(context(monkeypatch, members=members))
    assert found is not None
    assert found.peer_keys("own", "org-1") == Keys(kem=b"K" * 32, sig=b"S" * 32, own=True)
    # a device of the platform log is never an own one, also when an organization's log names it (rule E-62)
    known = {"known": members["own"]}
    party = wiring.party_for(context(monkeypatch, members=known))
    assert party is not None
    assert party.peer_keys("known", "org-1") == Keys(kem=b"k" * 32, sig=b"s" * 32, own=False)
    found = wiring.source_for(context(monkeypatch, members=members))
    assert found is not None
    # only the log of the run's organization counts: the same device named in another organization's log is not taken
    assert found.peer_keys("own", "org-2") is None
    assert found.peer_keys("own", "") is None
    others = (
        found.peer_keys("platform", "org-1"),
        found.peer_keys("user", "org-1"),
        found.peer_keys("nobody", "org-1"),
    )
    assert others == (None, None, None)


def test_the_target_is_built_once_and_only_with_work_vms(monkeypatch: pytest.MonkeyPatch) -> None:
    held = runremains.Held()
    runs = SimpleNamespace(workvms=SimpleNamespace(deps=SimpleNamespace(scratch="/tmp/s")), held=held)
    ctx = context(monkeypatch, runs=runs)
    target = wiring.target_for(ctx)
    assert isinstance(target, Target)
    assert held.placed == target.works_on
    assert target.client is stream.channel_for(ctx)
    assert wiring.target_for(ctx) is target
    assert wiring.target_for(context(monkeypatch, runs=None)) is None


def test_the_reconcile_step_records_the_hubs_word_and_follows_the_listed_orders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    followed: list[list[Any]] = []
    target = SimpleNamespace(follow=followed.append)
    found: dict[str, Any] = {"target": target}
    monkeypatch.setattr(reconcile, "target_for", lambda _context: found["target"])
    ctx = SimpleNamespace()
    assert wiring.served(ctx) is None
    run(reconcile.step(cast(Any, SimpleNamespace(desired=None, context=ctx))))
    assert wiring.served(ctx) is None
    run(reconcile.step(cast(Any, SimpleNamespace(desired={}, context=ctx))))
    assert wiring.served(ctx) is False
    run(reconcile.step(cast(Any, SimpleNamespace(desired={"run_placements": [{"placement_id": "p"}]}, context=ctx))))
    assert wiring.served(ctx) is True
    found["target"] = None
    run(reconcile.step(cast(Any, SimpleNamespace(desired={"run_placements": []}, context=ctx))))
    assert followed == [[{"placement_id": "p"}]]
    assert [step.name for step in reconcile.STEPS] == ["run_placements"]


def test_the_work_vm_service_wires_the_source_the_hubs_word_and_the_restart_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`agent_runner.workvm.service`: the session's side comes from `wiring.source_for`, whether the hub places the
    runs from `wiring.served`, and a placed run that ended in a restart asks the hub to cancel its attempt with the
    reason `restart`."""
    from agent_runner.workvm import service  # noqa: PLC0415

    marker = object()
    monkeypatch.setattr(wiring, "source_for", lambda found: (marker, found))
    assert service._placed_source("ctx") == (marker, "ctx")
    ctx = SimpleNamespace()
    assert service._placed_served(ctx) is None
    wiring.record_served(ctx, True)
    assert service._placed_served(ctx) is True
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


def test_a_sender_whose_credit_never_comes_breaks_stalled(monkeypatch: pytest.MonkeyPatch) -> None:
    """A receiver that stopped reading, or a `run.closed` that never arrived, leaves no sender waiting without end:
    after `CREDIT_SECONDS` without credit its end breaks `stalled` and the caller begins again."""
    monkeypatch.setattr(stream, "CREDIT_SECONDS", 0.05)
    hub = Hub(hold=True)
    piece = b"x" * stream.FRAGMENT_BYTES

    async def body() -> None:
        async def source() -> None:
            async with stream.opened(hub.source, PLACEMENT, "workspace", "source") as end:
                for _ in range(stream.WINDOW + 1):
                    await end.send(piece)

        async def target() -> None:
            async with stream.opened(hub.target, PLACEMENT, "workspace", "target"):
                await asyncio.sleep(1.0)

        waiting = asyncio.ensure_future(target())
        try:
            await source()
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    with pytest.raises(stream.StreamBroken, match="stalled"):
        run(body())
    # the hub hears that the stalled end left, so the role and the socket's place are free for the next try
    # (a break of the device's own sent no `run.close`)
    assert [frame["type"] for frame in hub.frames if frame["role"] == "source"][-1] == "run.close"


def test_an_end_the_hub_closed_sends_no_close_of_its_own() -> None:
    hub = Hub(refuse="not_found")

    async def body() -> None:
        async with stream.opened(hub.source, PLACEMENT, "workspace", "source"):
            pass

    with pytest.raises(stream.StreamBroken, match="not_found"):
        run(body())
    assert [frame["type"] for frame in hub.frames] == ["run.open"]
