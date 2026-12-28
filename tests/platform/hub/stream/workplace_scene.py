"""The scene of the end-to-end tests of placed work VMs (`test_work_call_stream.py`): two devices, each a process of its
own (`workplace_side.py`), on the real hub with PostgreSQL; the tests set the switch `work_vm_anywhere` on themselves.

Real in each test, as in `test_run_placed_end_to_end.py`: the hub (the harness's app for the scene and the same hub
served by uvicorn, one database), and on every device the signed `HubClient`, the device socket with its channel, the
work VMs with both placed sides, their stores and keys (`workplace_side.py`). Nothing passes between the two devices but
through the hub. Stubbed per device: Lima, the VMs' job and browser helpers, the session's guest and the opening of a
vault item.

The scene of `tests/platform/hub/capacity/test_work_start_placed.py`: `A`, the session's device, has no room for a work
VM, `B` has. Every test ends with the same question (`Scene.nothing_left`): no placement lives at the hub, `B` holds no
instance and no VM, `A` no VM and no end the hub was not told.
"""

from __future__ import annotations

import multiprocessing
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start_placed import FULL, ROOMY, owned, switched_off
from tests.platform.hub.capacity.test_work_start_placed_switched_off import OFF
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.stream.support import LiveHub
from tests.platform.hub.stream.test_run_placed_end_to_end import _database, _spec
from tests.platform.hub.stream.workplace_side import run_device

BOUND = 0.1
ROUTES = {
    ("POST", "/v1/device/work-start"),
    ("POST", "/v1/device/work-placements/report"),
    ("POST", "/v1/device/work-placements/cancel"),
    ("GET", "/v1/device/state"),
}
"""The short calls of a placed work VM (its stream passes on the device sockets, no call)."""
WORKSPACE = {"repos/o/r/Makefile": b"all:\n\ttrue\n", "notes.txt": b"not committed\n"}
SCRIPTS = {
    "make": (b"built\n".hex(), "exited", 0),
    "make again": (b"built again\n".hex(), "exited", 0),
    "ssh host true": (b"".hex(), "exited", 0),
    "./serve": (b"one\n".hex(), "running", None),
}
LIVE = "SELECT count(*) FROM hub.work_placement WHERE state IN ('placed', 'accepted', 'running', 'stopped')"


class Refused(Exception):
    """A tool or an operation of the device answered its session with an error."""


class Device:
    """One device's process (`workplace_side.run_device`): `do` sends it an order and returns the answer."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        context = multiprocessing.get_context("spawn")
        self.pipe, theirs = context.Pipe()
        self.process = context.Process(target=run_device, args=(spec, theirs))
        self.process.start()
        theirs.close()
        try:
            self._answer()
        except BaseException:  # no scene knows this device yet, so nobody else ends its process
            self.process.kill()
            self.process.join(30)
            raise

    def _answer(self) -> Any:
        assert self.pipe.poll(90), "the device does not answer"
        kind, found = self.pipe.recv()
        if kind == "failed":
            raise Refused(*found)
        assert kind != "broken", found
        return found

    def do(self, order: str, **options: Any) -> Any:
        self.pipe.send((order, options))
        return self._answer()

    def look(self) -> dict[str, Any]:
        found: dict[str, Any] = self.do("look")
        return found

    def exec(self, session: str, command: str, **more: Any) -> dict[str, Any]:
        arguments = {"command": command, "sync": "none", "wait_seconds": 5, **more}
        found: dict[str, Any] = self.do("tool", session=session, name="workvm_exec", arguments=arguments)
        return found

    def output(self, session: str, job: str) -> dict[str, Any]:
        arguments = {"job_id": job, "wait_seconds": 0}
        found: dict[str, Any] = self.do("tool", session=session, name="workvm_output", arguments=arguments)
        return found

    def sync(self, session: str, **arguments: Any) -> dict[str, Any]:
        found: dict[str, Any] = self.do("tool", session=session, name="workvm_sync", arguments=arguments)
        return found

    def kill(self) -> dict[str, Any]:
        """The runner is gone at once; what it held until then."""
        before = self.look()
        self.process.kill()
        self.process.join(30)
        return before

    def stop(self) -> None:
        self.do("stop")
        self.process.join(60)
        assert self.process.exitcode == 0


class Scene:
    """`A` with a work VM for its sessions only elsewhere, and `B` with room; each a process."""

    def __init__(self, moves: Moves, live: LiveHub, home: Path, names: list[str]) -> None:
        self.moves, self.live, self.home, self.names = moves, live, home, names
        self.a_actor, self.b_actor = moves.short, moves.room
        self.devices: list[Device] = []
        self.sessions: list[str] = []

    def start(self, sessions: int = 1, *, own: bool = False) -> None:
        """`sessions` working sessions of tasks of their own on `A`, which is full from then on; both runners run.
        `own`: both are own devices of the sessions' organization instead of platform devices, at the hub and in each
        other's verified logs."""
        for _ in range(sessions):
            self.moves.desk.online(self.a_actor, ROOMY)  # the session itself starts on `A`, full only for its work VM
            task, session = self.moves.task(state="working")
            self.sessions.append(session)
            if own:
                owned(self.moves, task, self.a_actor, self.b_actor)
        self.own = own
        self.a = self._device(self.a_actor, FULL, workspace={name: data.hex() for name, data in WORKSPACE.items()})
        self.b = self._device(self.b_actor, ROOMY, scripts=SCRIPTS)
        for session in self.sessions:
            ((task, org, wg, device),) = self.moves.desk.rows(
                "SELECT task_id::text, org_id::text, wg_id::text, device_id::text FROM hub.session WHERE id = %s",
                session,
            )
            assert device == self.a_actor.id
            self.a.do("session", session=session, task=task, org=org, wg=wg)

    def _device(self, actor: Actor, capacity: dict[str, int], **more: Any) -> Device:
        self.moves.desk.online(actor, capacity)
        home = self.home / f"{actor.id}-{len(self.devices)}"
        spec = _spec(self.moves, self.live, actor, home, _database(self.names), [self.a_actor, self.b_actor])
        return self._run(actor, spec | {"capacity": dict(capacity), "own": self.own} | more)

    def _run(self, actor: Actor, spec: dict[str, Any]) -> Device:
        device = Device(spec)
        self.devices.append(device)
        self.moves.desk.online(actor, spec["capacity"])
        return device

    def restart_b(self) -> dict[str, Any]:
        """`B`'s runner is killed; returns what it held until then."""
        before = self.b.kill()
        self.b_returns(before)
        return before

    def b_returns(self, before: dict[str, Any]) -> None:
        """A runner of `B` starts on the same home and database; Lima still holds its instances."""
        self.b = self._run(
            self.b_actor, self.b.spec | {"machine": before["machine"], "wall": self.live.clock().timestamp()}
        )

    def pass_time(self, seconds: float) -> None:
        self.moves.desk.hub.clock.advance(seconds)
        self.a.do("clock", wall=self.live.clock().timestamp())
        self.moves.desk.online(self.a_actor, FULL)

    def placements(self, session: str) -> list[tuple[Any, ...]]:
        return self.moves.desk.rows(
            "SELECT target::text, state, reason FROM hub.work_placement WHERE session_id = %s ORDER BY created_at, id",
            session,
        )

    def until(self, what: str, holds: Callable[[], Any], seconds: float = 30.0) -> None:
        deadline = time.monotonic() + seconds
        while not holds():
            if time.monotonic() > deadline:
                alive = [device for device in (self.a, self.b) if device.process.is_alive()]
                raise AssertionError((what, *(device.look()["logs"][-15:] for device in alive)))
            time.sleep(0.05)

    def settled(self) -> None:
        """`A`'s pass of the placed VMs, again and again, until none of its VMs lives."""

        def over() -> bool:
            self.a.do("settle")
            return living(self.a) == []

        self.until("A ends its VMs", over)

    def nothing_left(self) -> None:
        """Every placement ended or is settled, and nothing of a VM stays on either device (module docstring)."""
        self.until("B deletes every VM", lambda: living(self.b) == [] and self.b.look()["machine"] == {})
        self.settled()
        assert self.moves.desk.rows(LIVE) == [(0,)]
        found = self.a.look()
        assert (found["ends"], found["clones"], found["machine"], found["started"]) == (0, 0, {}, [])
        for session in self.sessions:  # the work went, the session never did
            assert self.moves.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [
                (self.a_actor.id,)
            ]
        self.a.stop()
        self.b.stop()


def living(device: Device) -> list[list[Any]]:
    return [row for row in device.look()["vms"] if row[2] != "deleted"]


@pytest.fixture
def placed(hub: Any, live: LiveHub, scene: Moves, databases: list[str], tmp_path: Path) -> Iterator[Scene]:
    """The scene, and no process of it after the test."""
    made = Scene(scene, live, tmp_path, databases)
    try:
        yield made
    finally:
        for device in made.devices:
            if device.process.is_alive():  # only after a failure: what the device logged says why
                with suppress(Exception):
                    print(f"device {device.spec['device']}", *device.look()["logs"][-40:], sep="\n")
                device.process.kill()
            device.process.join(30)


def in_the_time(recorded: list[tuple[str, str, str, float]]) -> None:
    """Every short call of the placed VMs, as the hub measures it, within the bound of a request."""
    timed: dict[str, list[float]] = {}
    for method, route, _kind, seconds in recorded:
        if (method, route) in ROUTES:
            timed.setdefault(f"{method} {route}", []).append(seconds)
    print("\n".join(f"E2E {name}: slowest {max(v) * 1000:.1f} ms of {len(v)}" for name, v in sorted(timed.items())))
    assert len(timed) == len(ROUTES), timed
    assert all(max(values) < BOUND for values in timed.values()), timed


@contextmanager
def hub_switched_off(placed: Scene) -> Iterator[None]:
    """Both apps of the hub with `work_vm_anywhere` off, as every process of a hub whose file switched it off."""
    state = placed.live.app.state
    original = state.hub
    with switched_off(placed.moves):
        state.hub = replace(original, config=replace(original.config, features=OFF))
        try:
            yield
        finally:
            state.hub = original
