"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6): the paths of a placed work VM (ML-18 of
docs/platform/runner-host-inventory.md, second part; `agent_hub.workplace`), each single call at a volume like
production's; every call answers within 100 ms, and every path that takes no placement lock answers within 100 ms also
while another writer holds the global audit lock.

The estate is the one of `test_work_start_timing.py` (`_seeded`: 300 devices online with a fresh load score, the tasks
and sessions of `test_runner_version_timing.py`, a million closed tickets and the waiting ones), every device a
certified platform device of the class sold that announced `work.placed`, the caller with 8 GiB of disk now and every
other device with 1 TiB; plus `PLACEMENTS` ended placements in `hub.work_placement` (the hub keeps every row, E-66).
The hub runs with the switch `work_vm_anywhere` on.

Measured, `TRIES` calls each, at the hub (`HubTime`), every figure asserted below `BOUND`:

- `admission, placed over the estate`: a new ticket of an idle main session judged in full - the workgroup's
  candidates, the eligible targets of `work.placed` in one statement, their occupancy under the placement lock and the
  bookings of every ranked device in three statements (`store.booked`) - placed on the first device with room;
- `admission, placed on the scene's other device`: the same where only the scene's other device may take it (the one
  device of the estate whose requests the harness can sign), so the following paths are its own;
- the paths that take no placement lock, each without a held lock and again under `, audit lock held` while another
  connection holds the global audit lock (`agent_hub.scheduler.occupancy.lock`) for the whole sequence: `report
  accepted`, `poll of a placed ticket`, `report started`, `report alive`, `poll of a closed ticket` (the source's polls
  without the placement lock), `cancel` (the source's end of a running VM) and `close` (the source's close of a ticket
  that waits behind the placement's grant);
- `orders` (`store.orders`, the section `work_placements` of `GET /v1/device/state`), the statement alone over every
  live placement of the target; the whole device state is printed beside it (violation V1 of the hub call inventory).

The admission that places a work VM takes the placement lock and waits for it while another writer holds it: it is
measured only without a held lock, and the wait stays open in V23 of the hub call inventory.

The write log's first row of a route in its window (`agent_hub.http.readlog`, 300 s) is appended to the audit chain and
waits for the audit lock, as for every write route outside `agent_hub.audit.readwait.ROUTES`; the test keeps the windows
open for its whole run, so each call under the held lock is a repeat of a row the unlocked sequence stored, as a target
that reports every 30 s is in production. That first row is no path of this change and is not held here.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.scheduler import occupancy
from agent_hub.workplace import store
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_work_start_timing import BOUND, PATH, TRIES, _report, _seeded, body
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

REPORT = "/v1/device/work-placements/report"
CANCEL = "/v1/device/work-placements/cancel"
PLACEMENTS = 200_000
"""Ended placements: months of work VMs of the whole fleet."""
HELD = ", audit lock held"
"""The suffix of a path measured while another connection holds the global audit lock."""
_ANNOUNCED = (
    "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6',"
    " features = array_append(array_remove(features, 'work.placed'), 'work.placed'),"
    " capacity = capacity || jsonb_build_object('workvm_disk_room_mib',"
    " CASE WHEN id = %(caller)s THEN 8192 ELSE 1048576 END, 'workvm_disk_pool_mib', 0, 'workvm_disk_max_mib', 192512)"
)
"""Every device takes part in placements; the caller cannot hold a work VM's disk now, every other device can."""
_ONLY_OTHER = (
    "UPDATE hub.device SET features = array_remove(features, 'work.placed') WHERE id <> %(caller)s AND id <> %(other)s"
)
"""Only the caller and the scene's other device announce `work.placed`: the placements go to the other device."""
_HISTORY = """
WITH t AS (SELECT array_agg(s.id) AS s, array_agg(s.task_id) AS t FROM hub.session s WHERE s.state = 'stopped'),
  d AS (SELECT array_agg(id) AS a FROM hub.device),
  w AS (SELECT array_agg(seq) AS a FROM hub.work_start WHERE closed_at IS NOT NULL AND kind = 'work')
INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,
  created_at, expires_at, accepted_at, started_at, ended_at)
SELECT gen_random_uuid(), w.a[1 + i %% cardinality(w.a)], t.s[1 + i %% cardinality(t.s)],
  t.t[1 + i %% cardinality(t.t)], d.a[1 + i %% cardinality(d.a)], d.a[1 + (i * 7) %% cardinality(d.a)], 2, 4096,
  30720, 'ended', %(now)s - interval '2 days', %(now)s - interval '2 days', %(now)s - interval '2 days',
  %(now)s - interval '2 days', %(now)s - interval '1 day'
FROM t, d, w, generate_series(1, %(count)s) i
"""
LOCK_FREE = (
    "report accepted",
    "poll of a placed ticket",
    "report started",
    "report alive",
    "poll of a closed ticket",
    "cancel",
    "close",
)
"""The paths that take no placement lock, measured with and without a held audit lock."""


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM: `work_vm_anywhere` on."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_paths_of_a_placed_work_vm_answer_within_100_ms_at_production_volume(  # noqa: PLR0915 - one path per block
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    mains = _seeded(desk, migrated_db)
    values = {"now": hub.clock(), "caller": scene.device.id, "other": scene.other_device.id}
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_ANNOUNCED, values)
        connection.execute(_HISTORY, {**values, "count": PLACEMENTS})
        connection.execute("ANALYZE hub.work_placement, hub.device")
    quiet(migrated_db, "hub.work_placement", "hub.device")
    # the write log's windows stay open for the whole run (module docstring): every call under the held lock repeats a
    # row the unlocked sequence stored
    monkeypatch.setattr(hub.app.state.hub.read_log, "window", 24 * 3600.0)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    source, target = fleet.client(scene.device), fleet.client(scene.other_device)
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}

    def measured(name: str, call: Callable[[], tuple[int, dict[str, Any]]], expected: frozenset[str]) -> dict[str, Any]:
        """One measured request of a path: its status 200, its state among `expected`, its figure at the hub."""
        before = len(hub_time.seconds)
        started = time.perf_counter()
        status, answer = call()
        client.setdefault(name, []).append(time.perf_counter() - started)
        assert status == 200, (name, answer)
        assert answer["state"] in expected, (name, answer)
        assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        figures.setdefault(name, []).append(hub_time.seconds[-1])
        answers.setdefault(name, []).append(str(answer.get("placement_state") or answer["state"]))
        return answer

    def post(who: Any, path: str, json: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        response = who.post(path, json=json)
        return response.status_code, response.json()

    placed, closed = frozenset({"placed"}), frozenset({"closed"})
    # over the whole estate: each placement holds its target's one grant until its close (unmeasured), so every try
    # goes to another device of the 300
    for index in range(TRIES):
        first = functools.partial(post, source, PATH, body(mains[1 + index], 100 + index))
        measured("admission, placed over the estate", first, placed)
    for index in range(TRIES):
        post(source, PATH, body(mains[1 + index], 100 + index, "close"))
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_ONLY_OTHER, values)

    def sequence(index: int, offset: int, suffix: str) -> None:
        """A placement on the other device and a ticket that waits behind its grant (both placed without a held lock),
        then every path of `LOCK_FREE` once, each named with `suffix`; with `suffix` `HELD` another connection holds the
        global audit lock from the first of them to the last."""
        main, waiting = mains[1 + TRIES + 2 * index + offset], mains[1 + 3 * TRIES + 2 * index + offset]
        ticket = 200 + 2 * index + offset
        poll = functools.partial(post, source, PATH, body(main, ticket))
        answer = measured("admission, placed on the scene's other device", poll, placed)
        assert answer["device_id"] == scene.other_device.id
        placement = str(answer["placement_id"])
        # the other device holds one grant at a time: this ticket waits behind the placement until it is accepted
        assert post(source, PATH, body(waiting, ticket + 1000))[1] == {"state": "waiting"}

        def report(event: str) -> tuple[int, dict[str, Any]]:
            return post(target, REPORT, {"placement_id": placement, "event": event, "reason": None})

        release = {"placement_id": placement, "reason": "released"}
        steps: list[tuple[str, Callable[[], tuple[int, dict[str, Any]]], frozenset[str]]] = [
            ("report accepted", functools.partial(report, "accepted"), frozenset({"accepted"})),
            ("poll of a placed ticket", poll, placed),
            ("report started", functools.partial(report, "started"), frozenset({"running"})),
            ("report alive", functools.partial(report, "alive"), frozenset({"running"})),
            ("poll of a closed ticket", poll, placed),
            ("cancel", functools.partial(post, source, CANCEL, release), frozenset({"cancelled"})),
            ("close", functools.partial(post, source, PATH, body(waiting, ticket + 1000, "close")), closed),
        ]
        assert tuple(name for name, _call, _expected in steps) == LOCK_FREE
        if suffix != HELD:
            for name, call, expected in steps:
                measured(name, call, expected)
            return
        with hub.pool.connection() as holder, holder.transaction():
            occupancy.lock(holder)  # another writer holds the global audit lock for the whole sequence
            for name, call, expected in steps:
                measured(name + suffix, call, expected)

    for index in range(TRIES):
        sequence(index, 0, "")
        sequence(index, 1, HELD)
        if index == TRIES - 1:
            _orders(hub, scene.other_device.id, target)
    _report(figures, client, answers)
    assert {name for name in figures if name.endswith(HELD)} == {name + HELD for name in LOCK_FREE}
    counts = {name: len(found) for name, found in figures.items()}
    assert all(counts[name] == counts[name + HELD] == TRIES for name in LOCK_FREE), counts
    assert all(max(found) < BOUND for found in figures.values()), figures


def _orders(hub: Any, device: str, target: Any) -> None:
    """`orders` of the module docstring: the statement over every live placement of the target within `BOUND`, by the
    index of the live placements of a target; the whole device state printed beside it (V1)."""
    with hub.pool.connection() as connection:
        plan = "\n".join(
            str(row[0]) for row in connection.execute("EXPLAIN " + store.ORDERS_SQL, (device, "work.placed"))
        )
        seconds = []
        for _ in range(TRIES):
            started = time.perf_counter()
            found = store.orders(connection, UUID(device))
            seconds.append(time.perf_counter() - started)
    started = time.perf_counter()
    state = target.get("/v1/device/state")
    whole = time.perf_counter() - started
    assert state.status_code == 200
    print(
        f"ML-18 orders: {max(seconds) * 1000:.1f} ms for {len(found or [])} live placements;"
        f" GET /v1/device/state at the client {whole * 1000:.1f} ms; plan\n{plan}"
    )
    assert "Seq Scan on work_placement" not in plan, plan
    assert max(seconds) < BOUND, seconds
