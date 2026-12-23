"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6; V23 of docs/platform/hub-call-inventory/): how long
the placing admission of a work VM (ML-18, `agent_hub.workplace.store.dispatch` with the switch `work_vm_anywhere` on)
waits for the global placement lock (`agent_hub.scheduler.occupancy.lock`) under load - the figure V23 names as not
measured ("Not measured under a held lock for the placing admission"). `test_work_start_lock_wait_timing.py` holds the
paths without the placement lock while a writer holds it; a judgement waits for such a writer over 100 ms by
construction, which no test of the suite may show, so here the lock is held only by the other placing admission.

The estate is the one of `test_work_start_placed_timing.py` (`_seeded` of `test_work_start_timing.py`: 300 devices
online with a fresh load score, a million closed tickets and the waiting ones; every device a certified platform device
of the class sold that announced `work.placed`, the caller with 8 GiB of disk now and every other device with 1 TiB).
`CONCURRENT` new tickets of as many idle main sessions of the caller poll at the same moment, `ROUNDS` times; each is
placed on a device of the estate, and the tickets are closed unmeasured between the rounds.

Measured per call, in the thread that runs it: the whole admission (`starts.dispatch`, without the route's commit) and
its wait for the placement lock (the first `occupancy.lock` of its transaction; `occupancy.counts` takes it again at
once); at the hub, every call (`HubTime`). The figures are printed: the slowest and the median wait, the slowest and the
median admission less its own wait, and the calls at the hub at or over `BOUND`.

Asserted: every call is answered `placed` and waited for the lock once; the statement budget of the hub's tests
(`tests/platform/hub/statement_budget.py`) fails the test on every statement over 100 ms, the wait for the lock
(`pg_advisory_xact_lock`) included. So the load is two admissions at once: the second waits for the first one's work
under the lock, one admission at production volume. Every judgement of a work start takes the one global lock, so each
further admission at the same moment adds one admission to the wait of the last - the open violation V23, which this
test measures for two and does not repair. ML-15 adds no statement under the lock to this path (a placed start has no
`_beside`).
"""

from __future__ import annotations

import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest

from agent_hub.capacity import starts
from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.scheduler import occupancy
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_work_start_placed_timing import _ANNOUNCED
from tests.platform.hub.capacity.test_work_start_timing import BOUND, PATH, _seeded, body
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

CONCURRENT = 2
"""Placing admissions of the same device at the same moment (module docstring): a device's sessions start their work
VMs together."""
ROUNDS = 20
"""Rounds of `CONCURRENT` calls each."""


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM: `work_vm_anywhere` on."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


class Waits:
    """The admission and its wait for the placement lock, per call, paired in the thread that runs the call."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[float, float | None]] = []
        self._local = threading.local()
        self._guard = threading.Lock()
        lock, dispatch = occupancy.lock, starts.dispatch

        def timed_lock(connection: Any) -> None:
            started = time.perf_counter()
            lock(connection)
            if getattr(self._local, "wait", None) is None:
                self._local.wait = time.perf_counter() - started

        def timed_dispatch(*args: Any, **options: Any) -> dict[str, Any]:
            self._local.wait = None
            started = time.perf_counter()
            try:
                return dispatch(*args, **options)
            finally:
                with self._guard:
                    self.calls.append((time.perf_counter() - started, self._local.wait))

        monkeypatch.setattr(occupancy, "lock", timed_lock)
        monkeypatch.setattr(starts, "dispatch", timed_dispatch)


def _ms(values: list[float]) -> str:
    return f"{max(values) * 1000:.1f} ms, median {statistics.median(values) * 1000:.1f} ms"


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_wait_of_the_placing_admission_for_its_lock_under_load(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    mains = _seeded(desk, migrated_db)
    assert len(mains) > CONCURRENT * ROUNDS
    values = {"now": hub.clock(), "caller": scene.device.id, "other": scene.other_device.id}
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_ANNOUNCED, values)
        connection.execute("ANALYZE hub.device")
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    waits = Waits(monkeypatch)
    clients = [fleet.client(scene.device) for _ in range(CONCURRENT)]

    def round_of(first: int) -> list[str]:
        barrier = Barrier(CONCURRENT)

        def start(index: int) -> str:
            barrier.wait(timeout=5)
            answer = clients[index].post(PATH, json=body(mains[first + index], first + index)).json()
            return str(answer["state"])

        with ThreadPoolExecutor(max_workers=CONCURRENT) as workers:
            return list(workers.map(start, range(CONCURRENT)))

    answers: list[str] = []
    at_hub: list[float] = []
    for number in range(ROUNDS):
        first = 1 + number * CONCURRENT
        before = len(hub_time.seconds)
        answers.extend(round_of(first))
        at_hub.extend(hub_time.seconds[before:])
        for index in range(CONCURRENT):  # unmeasured: the grants go back before the next round
            clients[0].post(PATH, json=body(mains[first + index], first + index, "close"))
    # a close takes no placement lock: only the judgements waited
    judged = [(total, wait) for total, wait in waits.calls if wait is not None]
    assert len(judged) >= CONCURRENT * ROUNDS, waits.calls
    assert len(at_hub) == CONCURRENT * ROUNDS, len(at_hub)
    lock_waits = [wait for _total, wait in judged]
    own = [total - wait for total, wait in judged]
    print(
        f"V23 placing admission under load ({CONCURRENT} at once, {ROUNDS} rounds): wait for the placement lock"
        f" {_ms(lock_waits)}; admission less its wait {_ms(own)}; calls at the hub {_ms(at_hub)},"
        f" {sum(1 for seconds in at_hub if seconds >= BOUND)} of {len(at_hub)} at or over {BOUND * 1000:.0f} ms"
    )
    assert answers == ["placed"] * (CONCURRENT * ROUNDS), answers
