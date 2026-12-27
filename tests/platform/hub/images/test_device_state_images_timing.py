"""U-HUB-images (timing, ML-05 second part, step 1; rule E-87, ADR-1191 sections 2 and 6): `GET /v1/device/state` with
the field `vm_images` (`agent_hub.images.device_state`), every single request and every statement behind it within
100 ms, at a production volume, and no statement more for a device that announced neither feature.

The scene is the one of V1's own timing test (`tests/platform/hub/sessions/test_device_state_timing.py`, scene
`original`, as `tests/platform/hub/guestlink/test_guestlink_state_timing.py` takes it): the estate of
`test_runner_version_timing.py` (300 online devices of one workgroup, 100,000 tasks, 500,000 ended and 20,000 resting
main sessions, all resting on the measured device), the measured device's VMs with their occupying sessions and the
checkpoints of every task. On top of it the volume of the images of `test_images_timing.py` (`SEED`): `ENDED` ended
builds, `PUBLISHED` images of each kind (all but the two newest retired), a launcher report of the 16 newest retired
images on every platform device, `PLACED` builds placed on the measured device with the bench's serving executor (as
many as a device holds work VMs) and `WAITING` waiting ones, and `CERTIFICATES` stored central certificates. Every
device of the workgroup is a platform device that announced `vm.image_build`, whose runner meets the minimum version.

Measured at the hub (`HubTime`, the first request cold, then `TRIES` more), each run with the hub's own timing of every
statement of the route (`agent_hub.http.timing.TIMINGS`, per statement shape: this run's executions and those over
100 ms):

- `build device`: the measured device, which announced `vm.image_build`; its answer names its `PLACED` builds;
- `executor`: the bench's serving executor (`central.images`); its answer names the `PLACED` builds whose image it
  keeps;
- `neither`: the measured device with `vm.image_build` taken back; its answer has no field;
- `before`: the same device as `neither` on the sections of the hub before the field (without
  `agent_hub.images.device_state.SECTION`).

Asserted: every request of every run within 100 ms and no statement over 100 ms; `neither` and `before` answer the same
bytes and ran the same statements the same number of times. Printed: every figure of every run, and the statements the
field adds for the build device and the executor. Marked `timing`, it runs in the heavy test run `hub/deploy and
release` (`tests/platform/heavy-suites.json`).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.device import runner_version, state
from agent_hub.http import limits
from agent_hub.images import device_state, store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.images.occupancy_switch import ENDED
from tests.platform.hub.images.support import PLATFORM, Bench
from tests.platform.hub.images.test_images_timing import (
    CERTIFICATES,
    PLACED,
    PUBLISHED,
    SEED,
    WAITING,
    WORKGROUP,
)
from tests.platform.hub.images.test_images_timing import SEEDED as IMAGES_SEEDED
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime, _estate
from tests.platform.hub.sessions.test_device_state_timing import (
    BOUND,
    CHECKPOINT_TABLES,
    ROUTE,
    TABLES,
    TRIES,
    _checkpoints,
    _route_statements,
    _vms,
)
from tests.platform.hub.tasks.support import Desk

CURRENT = "UPDATE hub.device SET runner_version = %s WHERE id = ANY(%s::uuid[])"
"""The runners of the workgroup meet the minimum version: a placed build is named only to a device that may take it."""
TAKE_BACK = "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s"


class Run:
    """One run of the module docstring: the seconds of its requests, the statements it ran (and those over 100 ms) per
    statement shape, and its last answer."""

    def __init__(self, seconds: list[float], ran: dict[str, tuple[int, int, float]], answer: Any) -> None:
        self.seconds, self.ran, self.answer = seconds, ran, answer

    def counts(self) -> dict[str, int]:
        return {shape: count for shape, (count, _, _) in self.ran.items()}

    def over(self) -> int:
        return sum(over for _, over, _ in self.ran.values())

    def lines(self, name: str) -> list[str]:
        found = [
            f"{name}: slowest {max(self.seconds) * 1000:.1f} ms, cold {self.seconds[0] * 1000:.1f} ms,"
            f" {sum(value > BOUND for value in self.seconds)} over 100 ms, every request ms"
            f" {[round(value * 1000, 1) for value in self.seconds]}, {sum(self.counts().values())} statements,"
            f" {self.over()} over 100 ms"
        ]
        found.extend(
            f"{name} statement: {count} runs, {over} over 100 ms, slowest in the process {largest * 1000:.1f} ms:"
            f" {shape[:160]}"
            for shape, (count, over, largest) in sorted(self.ran.items(), key=lambda item: -item[1][2])
        )
        return found


def _run(client: Any, hub: Any, monkeypatch: pytest.MonkeyPatch) -> Run:
    """`1 + TRIES` requests of the device state of `client`'s device at the hub (the first one cold)."""
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    before = _route_statements()
    for _ in range(1 + TRIES):
        response = client.get(ROUTE)
        assert response.status_code == 200, response.text
    monkeypatch.setattr(hub.app, "middleware_stack", stack)
    ran: dict[str, tuple[int, int, float]] = {}
    for shape, (count, over, largest) in _route_statements().items():
        earlier = before.get(shape, (0, 0, 0.0))
        if count > earlier[0]:
            ran[shape] = (count - earlier[0], over - earlier[1], largest)
    return Run(hub_time.seconds, ran, response)


def _seed(owner: psycopg.Connection[Any], desk: Desk, bench: Bench) -> None:
    """The scene of the module docstring."""
    estate_task, _session = _estate(desk, owner)
    _vms(owner, desk, elsewhere=False)
    _checkpoints(owner, desk)
    now = bench.hub.clock()
    with owner.transaction():
        devices = [str(row[0]) for row in owner.execute(WORKGROUP, (desk.wg,)).fetchall()]
        owner.execute(PLATFORM, (store.DEVICE_FEATURE, store.DEVICE_FEATURE, devices))
        owner.execute(CURRENT, (runner_version.MINIMUM, devices))
        values = {
            "now": now,
            "old": now - timedelta(days=1),
            "task": bench.task,
            "estate_task": estate_task,
            "device": desk.scene.device.id,
            "executor": bench.executor.id,
            "ended": ENDED,
            "published": PUBLISHED,
            "placed": PLACED,
            "waiting": WAITING,
            "certificates": CERTIFICATES,
        }
        for statement in SEED.split(";\n"):
            if statement.strip():
                owner.execute(statement, values)


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_device_state_with_the_images_holds_the_bound_and_adds_nothing_without_the_feature(
    bench: Bench, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the route is measured, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    desk = Desk(org_device_scene(bench.world))
    _seed(owner, desk, bench)
    quiet(migrated_db, *dict.fromkeys((*IMAGES_SEEDED, *TABLES, *CHECKPOINT_TABLES)))
    bench.renew()  # the executor serves images at the hub's clock
    device = bench.central.fleet.client(desk.scene.device)
    assert device.get(ROUTE).status_code == 200  # what a first read writes once falls into no run
    assert bench.executor_client.get(ROUTE).status_code == 200
    runs = {"build device": _run(device, bench.hub, monkeypatch)}
    runs["executor"] = _run(bench.executor_client, bench.hub, monkeypatch)
    owner.execute(TAKE_BACK, (store.DEVICE_FEATURE, desk.scene.device.id))
    runs["neither"] = _run(device, bench.hub, monkeypatch)
    without = tuple(section for section in state.sections() if section is not device_state.SECTION)
    monkeypatch.setitem(state._state, "sections", without)
    runs["before"] = _run(device, bench.hub, monkeypatch)
    lines = [line for name, run in runs.items() for line in run.lines(name)]
    before = runs["before"].counts()
    for name in ("build device", "executor"):
        added = {shape: count for shape, count in runs[name].counts().items() if shape not in before}
        lines.extend(f"{name} adds: {count} runs: {shape[:160]}" for shape, count in added.items())
    print("\n".join(lines))
    named = runs["build device"].answer.json()[device_state.FIELD]
    kept = runs["executor"].answer.json()[device_state.FIELD]
    assert (len(named["builds"]), len(kept["stores"])) == (PLACED, PLACED), "\n".join(lines)
    assert device_state.FIELD not in runs["neither"].answer.json()
    assert runs["neither"].answer.content == runs["before"].answer.content
    assert runs["neither"].counts() == before, "\n".join(lines)
    slowest = max(max(run.seconds) for run in runs.values())
    assert (slowest <= BOUND, sum(run.over() for run in runs.values())) == (True, 0), "\n".join(lines)
