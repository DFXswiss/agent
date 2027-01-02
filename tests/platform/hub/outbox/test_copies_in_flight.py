"""U-HUB-outbox (copies of a running push, ADR-050, ADR-1191 section 7): a copy of a push that this process still runs
waits for the end of its transaction before it hands over any work (`agent_hub.outbox.copies.run_push`), so it holds no
second connection of the device pool and never waits for the `device_stream` row.

Held without a database, with work that waits until the test lets it finish: only a push of the same items of the same
device and event loop waits; a push that fails or is cancelled leaves its copy to run on its own; a cancelled request
leaves its transaction running and its copy waiting for the real end; the copy of a push that answered every item waits
for no turn at the audit lock; nothing is kept once the pushes end. Held through
the route: the copy is answered from the committed receipts, or stores the items itself when the first push failed.

The measurement (`timing`): a device pushes a runner's mix and sends its copy as soon as the first push's transaction
runs, on an idle hub and beside a thread that holds the interpreter most of the time. Per copy: how long its own
transaction held a connection, how long it waited for the `device_stream` row, and the hub's time of both requests
(`Server-Timing`). The figures are printed (`pytest -s`)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.audit import turns
from agent_hub.errors import HubError
from agent_hub.outbox import copies, process, routes
from agent_hub.outbox.bodies import RawItem
from agent_hub.outbox.process import Outcome, Result
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_early_items import Device, Runtime, _figures, busy  # noqa: F401 - busy: a fixture

DEVICE = UUID("01a29966-0000-7000-8000-000000000001")
OTHER = UUID("01a29966-0000-7000-8000-000000000002")
ROUNDS = 12
"""Pushes, each with its copy, per cell of the measurement."""
RUNTIMES = 16
"""The `runtime` items of a measured push beside the runner's mix: a device with 16 VMs."""


def items(*seqs: int, kind: str = "usage") -> list[RawItem]:
    """The items of a push, new objects each time, as two requests have them."""
    return [RawItem.model_validate({"origin_seq": seq, "item_kind": kind, "body": {"n": [seq]}}) for seq in seqs]


class Work:
    """The transaction of one push: says when it runs and waits until the test lets it end."""

    def __init__(self, position: int, error: Exception | None = None) -> None:
        self.outcome = Outcome(acked_through=position, results=[])
        self.error = error
        self.started, self.release = threading.Event(), threading.Event()

    def __call__(self) -> Outcome:
        self.started.set()
        assert self.release.wait(30)
        if self.error is not None:
            raise self.error
        return self.outcome


async def _begun(work: Work) -> None:
    assert await asyncio.to_thread(work.started.wait, 30)


async def _settle() -> None:
    """Let every request go as far as it gets without the running transactions."""
    for _ in range(5):
        await asyncio.sleep(0.01)


def _start(work: Work, pushed: list[RawItem], device: UUID = DEVICE) -> asyncio.Task[Outcome]:
    return asyncio.create_task(copies.run_push(device, pushed, work))


def test_copies_run_one_after_the_other_and_after_their_original() -> None:
    async def scene() -> None:
        works = [Work(number) for number in range(3)]
        first = _start(works[0], items(1, 2))
        await _begun(works[0])
        later = [_start(work, items(1, 2)) for work in works[1:]]
        await _settle()
        assert [work.started.is_set() for work in works] == [True, False, False]
        works[0].release.set()
        assert await first is works[0].outcome
        await _begun(works[1])
        await _settle()
        assert not works[2].started.is_set()  # the second copy waits for the first one now
        works[1].release.set()
        works[2].release.set()
        assert [await task for task in later] == [works[1].outcome, works[2].outcome]  # each runs its own work
        assert copies._RUNNING == {}

    asyncio.run(scene())


def test_only_the_same_items_of_the_same_device_wait() -> None:
    async def scene() -> None:
        pushes = [
            (items(1, 2), DEVICE),
            (items(1, 2), OTHER),
            (items(1), DEVICE),
            (items(1, 2, 3), DEVICE),
            (items(1, 2, kind="audit"), DEVICE),
        ]
        works = [Work(number) for number in range(len(pushes))]
        tasks = []
        for work, (pushed, device) in zip(works, pushes, strict=True):
            tasks.append(_start(work, pushed, device))
            await _begun(work)  # it runs beside every push before it
        for work in works:
            work.release.set()
        assert await asyncio.gather(*tasks) == [work.outcome for work in works]
        assert copies._RUNNING == {}

    asyncio.run(scene())


def test_a_copy_in_another_event_loop_runs_beside_its_original() -> None:
    """As a copy that reaches another process of the hub: the row lock serialises the two (`test_late_copies.py`)."""
    original, copy = Work(1), Work(2)
    found: list[Outcome] = []

    def elsewhere() -> None:
        found.append(asyncio.run(copies.run_push(DEVICE, items(1), copy)))

    async def scene() -> None:
        task = _start(original, items(1))
        await _begun(original)
        thread = threading.Thread(target=elsewhere)
        thread.start()
        await _begun(copy)
        copy.release.set()
        await asyncio.to_thread(thread.join, 30)
        original.release.set()
        assert await task is original.outcome

    asyncio.run(scene())
    assert found == [copy.outcome]
    assert copies._RUNNING == {}


def test_a_failed_push_fails_alone_and_its_copy_runs() -> None:
    async def scene() -> None:
        original, copy = Work(1, RuntimeError("database gone")), Work(2)
        first = _start(original, items(1))
        await _begun(original)
        second = _start(copy, items(1))
        await _settle()
        assert not copy.started.is_set()
        original.release.set()
        with pytest.raises(RuntimeError, match="database gone"):
            await first
        copy.release.set()
        assert await second is copy.outcome
        assert copies._RUNNING == {}

    asyncio.run(scene())


@pytest.mark.parametrize("answered", [True, False])
def test_the_copy_of_an_answered_push_waits_for_no_turn(answered: bool) -> None:
    """Both turns are taken when the original ends. Its copy reads the receipts beside them; one whose original left an
    item without an answer may have to store it and waits."""

    async def scene() -> None:
        pushed = items(1, 2, kind="audit")
        assert copies.announced(pushed)
        original, copy = Work(2), Work(2)
        original.outcome.results = [Result(seq, "ok") for seq in ((1, 2) if answered else (1,))]
        holding = [Work(number) for number in range(turns.PUSHES.most)]
        first = _start(original, pushed)
        await _begun(original)
        others = [_start(work, items(1, kind="audit"), UUID(int=number)) for number, work in enumerate(holding, 1)]
        second = _start(copy, items(1, 2, kind="audit"))
        await _settle()
        original.release.set()
        await first
        for work in holding:  # the waiting one got the original's turn
            await _begun(work)
        await _settle()
        assert copy.started.is_set() is answered
        for work in (*holding, copy):
            work.release.set()
        assert await second is copy.outcome
        await asyncio.gather(*others)
        assert copies._RUNNING == {}

    asyncio.run(scene())


def test_a_cancelled_request_leaves_its_transaction_and_the_copy_waits_for_the_real_end() -> None:
    async def scene() -> None:
        original, given_up, copy = Work(1), Work(2), Work(3)
        first = _start(original, items(1))
        await _begun(original)
        abandoned, second = _start(given_up, items(1)), _start(copy, items(1))
        await _settle()
        first.cancel()
        abandoned.cancel()
        await _settle()
        assert first.cancelled()
        assert abandoned.cancelled()
        assert not copy.started.is_set()  # the transaction of the first push still runs
        original.release.set()
        copy.release.set()
        assert await second is copy.outcome
        assert not given_up.started.is_set()
        assert copies._RUNNING == {}

    asyncio.run(scene())


def test_a_cancelled_transaction_leaves_its_copy_to_run() -> None:
    """The hub stops, or the work was cancelled before a thread took it: the copy never waits for it any longer."""

    async def scene() -> None:
        original, copy = Work(1), Work(2)
        first = _start(original, items(1))
        await _begun(original)
        second = _start(copy, items(1))
        await _settle()
        copies._RUNNING[(id(asyncio.get_running_loop()), DEVICE)][0].work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        copy.release.set()
        assert await second is copy.outcome
        original.release.set()
        assert copies._RUNNING == {}

    asyncio.run(scene())


# --- through the route ---


class Pushes:
    """The push transactions of the route, in the order they begin: when each began and ended (`perf_counter`) and its
    waits for the `device_stream` row; `running` is set once the first one of a round runs. With `hold` the first one
    ends only when `release` is set, by `error` when there is one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.spans: list[tuple[float, float]] = []
        self.position_waits: list[float] = []
        self.running, self.release, self.waiting = threading.Event(), threading.Event(), threading.Event()
        self.hold = False
        self.error: HubError | None = None
        self._mutex, self._begun = threading.Lock(), 0
        position, same = process._position, copies._same

        def measured_position(*args: Any, **kwargs: Any) -> int:
            begun = time.perf_counter()
            found = position(*args, **kwargs)
            self.position_waits.append(time.perf_counter() - begun)
            return found

        def seen_waiting(*args: Any) -> Any:
            found = same(*args)
            if found is not None:
                self.waiting.set()
            return found

        monkeypatch.setattr(process, "_position", measured_position)
        monkeypatch.setattr(copies, "_same", seen_waiting)
        monkeypatch.setattr(routes, "process", self._process)

    def _process(self, *args: Any, **kwargs: Any) -> Outcome:
        begun = time.perf_counter()
        with self._mutex:
            first = self._begun == 0
            self._begun += 1
        if first:
            self.running.set()
        try:
            outcome = process.process(*args, **kwargs)
            if first and self.hold:
                assert self.release.wait(30)
                if self.error is not None:
                    raise self.error
            return outcome
        finally:
            with self._mutex:
                self.spans.append((begun, time.perf_counter()))

    @property
    def begun(self) -> int:
        return self._begun

    def next_round(self) -> None:
        self.spans, self.position_waits, self._begun = [], [], 0
        self.running.clear()


def _both(outbox: Outbox, pushes: Pushes, pushed: list[Json], meanwhile: Callable[[], None]) -> list[httpx.Response]:
    """The answers of a push and of its copy, sent as soon as the push's transaction runs; `meanwhile` runs after."""
    outbox.hub.clock.advance(0.3)  # the pacer's refill
    answers: dict[str, httpx.Response] = {}

    def send(name: str) -> None:
        answers[name] = outbox.push(*pushed, pace=False)

    threads = [threading.Thread(target=send, args=(name,)) for name in ("original", "copy")]
    threads[0].start()
    assert pushes.running.wait(30)
    threads[1].start()
    meanwhile()
    for thread in threads:
        thread.join(60)
    return [answers["original"], answers["copy"]]


def test_a_copy_holds_no_connection_while_its_original_runs(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, session = outbox.session()
    outbox.ok(outbox.usage(1, session))
    pushes = Pushes(monkeypatch)
    pushes.hold = True

    def meanwhile() -> None:
        assert pushes.waiting.wait(30)  # the copy arrived and waits
        time.sleep(0.05)
        assert pushes.begun == 1  # no transaction, so no connection, of its own
        pushes.release.set()

    original, copy = _both(outbox, pushes, [outbox.usage(seq, session) for seq in (2, 3)], meanwhile)
    assert original.json() == {
        "acked_through": 3,
        "results": [{"origin_seq": 2, "status": "ok"}, {"origin_seq": 3, "status": "ok"}],
    }
    assert copy.json() == {
        "acked_through": 3,
        "results": [{"origin_seq": 2, "status": "replayed"}, {"origin_seq": 3, "status": "replayed"}],
    }
    assert len(pushes.position_waits) == 1  # the copy took no row lock: it read the committed receipts
    assert [row[0] for row in outbox.receipts()] == [1, 2, 3]
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(3,)]
    assert copies._RUNNING == {}


def test_the_copy_of_a_failed_push_stores_the_items_once(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, session = outbox.session()
    outbox.ok(outbox.usage(1, session))
    pushes = Pushes(monkeypatch)
    pushes.hold, pushes.error = True, HubError("unavailable")

    def meanwhile() -> None:
        assert pushes.waiting.wait(30)
        pushes.release.set()

    original, copy = _both(outbox, pushes, [outbox.usage(2, session)], meanwhile)
    assert original.status_code == 503, original.text  # rolled back: the hub holds nothing of it
    assert copy.json() == {"acked_through": 2, "results": [{"origin_seq": 2, "status": "ok"}]}
    assert outbox.position() == 2
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(2,)]
    assert copies._RUNNING == {}


# --- measurement ---


def _hub_seconds(answer: httpx.Response) -> float:
    return float(answer.headers["server-timing"].removeprefix("hub;dur=")) / 1000


@pytest.mark.timing
def test_a_copy_beside_its_running_original_holds_a_connection_only_for_its_read(
    outbox: Outbox,
    busy: Callable[[bool], None],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = Device(outbox, outbox.device, "vm-0000e101")
    outbox.ok(*device.mix())  # warm: the device's stream row, the hub's caches
    pushes = Pushes(monkeypatch)
    lines: list[str] = []
    beside = 0
    for loaded in (False, True):
        held: list[float] = []
        waits: list[float] = []
        hub: dict[str, list[float]] = {"original": [], "copy": []}
        busy(loaded)
        try:
            for _ in range(ROUNDS):
                pushed = device.mix()
                runtime = Runtime(outbox)
                pushed += [
                    runtime(device.seq + number, device.session, vm_id=f"vm-0000e2{number:02d}")
                    for number in range(1, RUNTIMES + 1)
                ]
                device.seq += RUNTIMES
                pushes.next_round()
                original, copy = _both(outbox, pushes, pushed, lambda: None)
                assert {result["status"] for result in original.json()["results"]} == {"ok"}
                assert {result["status"] for result in copy.json()["results"]} == {"replayed"}
                first, second = sorted(pushes.spans)
                beside += second[0] < first[1]
                held.append(second[1] - second[0])
                waits += pushes.position_waits[1:]
                hub["original"].append(_hub_seconds(original))
                hub["copy"].append(_hub_seconds(copy))
        finally:
            busy(False)
        lines.append(
            f"outbox-copy gil_busy={loaded} pushes={ROUNDS} copy_connection_ms {_figures(held)}"
            f" copy_row_waits={len(waits)} copy_row_wait_ms {_figures(waits or [0.0])}"
            f" hub_original_ms {_figures(hub['original'])} hub_copy_ms {_figures(hub['copy'])}"
        )
    print("\n" + "\n".join(lines) + f"\noutbox-copy transactions beside their original: {beside} of {2 * ROUNDS}")
    assert beside == 0  # one transaction, so one connection, per device and push at any moment
