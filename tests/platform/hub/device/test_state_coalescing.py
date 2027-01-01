"""U-HUB-device: the reads of one device's state in a process share a read only with requests that arrived before it
started (`agent_hub.device.routes._coalesced_state`, ADR-1191 V1).

The read itself (`state.active_state` in its repeatable-read transaction) is covered by the device-state tests; here
`routes._read` is replaced by a read that waits until the test lets it finish, so the order of arrivals and reads is
the test's: a request never gets an answer of a read that started before it arrived, the requests of a batch get the
one body their read encoded, in its worker thread, a failure reaches the requests of its batch alike, a cancelled
request leaves the read for the others, other devices never share, and nothing is kept once the reads end."""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.device import routes, state

DEVICE = UUID("01a29966-0000-7000-8000-000000000001")
OTHER = UUID("01a29966-0000-7000-8000-000000000002")


class Reads:
    """A stand-in for `routes._read`: every read records its start and waits until `finish` releases it."""

    def __init__(self) -> None:
        self.started: list[int] = []
        self.gates: list[asyncio.Future[Any]] = []

    async def __call__(self, _context: Any, _work: Any, _begin: str) -> bytes:
        number = len(self.started)
        self.started.append(number)
        gate: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.gates.append(gate)
        outcome = await gate
        if isinstance(outcome, Exception):
            raise outcome
        return routes._encoded({"read": number, "nested": {"items": [number]}})

    def finish(self, number: int, outcome: Any = None) -> None:
        self.gates[number].set_result(outcome)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> Reads:
    found = Reads()
    monkeypatch.setattr(routes, "_read", found)
    return found


CONTEXT = SimpleNamespace(clock=lambda: None, config=None)


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _number(body: bytes) -> int:
    """The read a body is of."""
    return int(json.loads(body)["read"])


def test_requests_during_a_read_share_the_next_read_never_the_running_one(reads: Reads) -> None:
    async def scene() -> None:
        first = asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE))  # type: ignore[arg-type]
        await _settle()
        assert reads.started == [0]
        later = [asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE)) for _ in range(3)]  # type: ignore[arg-type]
        await _settle()
        assert reads.started == [0]  # the later ones wait: no delay of the first, no second read beside it
        reads.finish(0)
        assert _number(await first) == 0
        await _settle()
        assert reads.started == [0, 1]  # one new read for every request that arrived while 0 ran
        reads.finish(1)
        answers = [await task for task in later]
        assert [_number(answer) for answer in answers] == [1, 1, 1]
        # the one body of their read, which nothing can change: no copy and no encoding per request
        assert all(type(answer) is bytes and answer is answers[0] for answer in answers)
        assert routes._FLIGHTS == {}

    asyncio.run(scene())


def test_the_state_is_encoded_once_per_read_in_its_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Encoded per request on the event loop, the state of a device with many sessions held up every other request of
    the hub (ADR-1191): the read encodes it, in its thread, for all requests that share it."""
    encoded: list[threading.Thread] = []
    encode = routes._encoded
    release = threading.Event()

    def noted(found: dict[str, Any]) -> bytes:
        encoded.append(threading.current_thread())
        return encode(found)

    def read(_connection: Any, _device: Any, _config: Any, _now: Any, **_named: Any) -> dict[str, Any]:
        assert release.wait(30)
        return {"state": "active", "sessions": [{"n": n} for n in range(3)], "text": "Zürich"}

    async def threaded(_context: Any, work: Any, _begin: str) -> Any:
        return await asyncio.to_thread(work, None)

    monkeypatch.setattr(routes, "_encoded", noted)
    monkeypatch.setattr(routes, "_read", threaded)
    monkeypatch.setattr(routes, "prepared_at_first_use", lambda _connection: nullcontext())
    monkeypatch.setattr(state, "active_state", read)

    async def scene() -> list[bytes]:
        first = asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE))  # type: ignore[arg-type]
        await _settle()
        later = [asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE)) for _ in range(4)]  # type: ignore[arg-type]
        await _settle()
        release.set()
        return [await first, *[await task for task in later]]

    answers = asyncio.run(scene())
    assert len(encoded) == 2  # the first request's read and the one read of the four others
    assert threading.main_thread() not in encoded
    assert all(answer is answers[1] for answer in answers[1:])
    assert answers[0] == '{"state":"active","sessions":[{"n":0},{"n":1},{"n":2}],"text":"Zürich"}'.encode()
    assert routes._FLIGHTS == {}


def test_another_device_never_shares_a_read(reads: Reads) -> None:
    async def scene() -> None:
        tasks = [
            asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE)),  # type: ignore[arg-type]
            asyncio.create_task(routes._coalesced_state(CONTEXT, OTHER)),  # type: ignore[arg-type]
        ]
        await _settle()
        assert reads.started == [0, 1]
        reads.finish(0)
        reads.finish(1)
        assert sorted(_number(answer) for answer in await asyncio.gather(*tasks)) == [0, 1]
        assert routes._FLIGHTS == {}

    asyncio.run(scene())


def test_requests_that_name_other_abilities_never_share_a_read(reads: Reads) -> None:
    """After a rollback two runners of one device may ask at the same time: neither gets the other's answer."""

    async def scene() -> None:
        named = (None, frozenset[str](), frozenset({"central.renewal_freshness"}))
        tasks = [
            asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE, "platform", item))  # type: ignore[arg-type]
            for item in (*named, *named)
        ]
        await _settle()
        assert reads.started == [0, 1, 2]
        for number in range(3):
            reads.finish(number)
        await _settle()
        assert reads.started == [0, 1, 2, 3, 4, 5]
        for number in range(3, 6):
            reads.finish(number)
        answers = [_number(answer) for answer in await asyncio.gather(*tasks)]
        assert answers[:3] == [0, 1, 2]
        assert sorted(answers[3:]) == [3, 4, 5]
        assert routes._FLIGHTS == {}

    asyncio.run(scene())


def test_a_failed_read_fails_its_batch_and_the_next_batch_reads_again(reads: Reads) -> None:
    async def scene() -> None:
        first = asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE))  # type: ignore[arg-type]
        await _settle()
        second = asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE))  # type: ignore[arg-type]
        await _settle()
        reads.finish(0, RuntimeError("database gone"))
        with pytest.raises(RuntimeError):
            await first
        await _settle()
        assert reads.started == [0, 1]  # the waiting request gets a read of its own, not the failure
        reads.finish(1)
        assert _number(await second) == 1
        assert routes._FLIGHTS == {}

    asyncio.run(scene())


def test_a_cancelled_read_cancels_its_batch_and_the_next_batch_reads_again(reads: Reads) -> None:
    async def scene() -> None:
        first = asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE))  # type: ignore[arg-type]
        await _settle()
        second = asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE))  # type: ignore[arg-type]
        await _settle()
        flight = routes._FLIGHTS[(id(asyncio.get_running_loop()), DEVICE, None)]
        running = flight.task
        assert running is not None
        running.cancel()  # the read itself is cancelled, as when the hub stops
        await _settle()
        assert first.cancelled()
        assert running.cancelled()
        assert reads.started == [0, 1]  # the waiting request gets a read of its own
        reads.finish(1)
        assert _number(await second) == 1
        assert routes._FLIGHTS == {}

    asyncio.run(scene())


def test_a_cancelled_request_leaves_the_read_to_the_others(reads: Reads) -> None:
    async def scene() -> None:
        first = asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE))  # type: ignore[arg-type]
        await _settle()
        waiting = [asyncio.create_task(routes._coalesced_state(CONTEXT, DEVICE)) for _ in range(2)]  # type: ignore[arg-type]
        await _settle()
        first.cancel()
        waiting[0].cancel()
        await _settle()
        reads.finish(0)
        await _settle()
        assert reads.started == [0, 1]
        reads.finish(1)
        assert _number(await waiting[1]) == 1
        for task in (first, waiting[0]):
            assert task.cancelled()
        assert routes._FLIGHTS == {}

    asyncio.run(scene())
