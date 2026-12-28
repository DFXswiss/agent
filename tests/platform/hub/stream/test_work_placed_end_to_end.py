"""Placed work VMs end to end (ML-18, rule E-92, ADR-2020 D-2020-13): the real hub with PostgreSQL and the production
runner code of two devices, each a process of its own, with the switch `work_vm_anywhere` on in this test only.

Real in each test, as in `test_run_placed_end_to_end.py`: the hub (the harness's app for the scene and the same hub
served by uvicorn, one database), and on every device the signed `HubClient`, the device socket with its channel, the
work VMs with both placed sides, their stores and keys (`workplace_side.py`). Nothing passes between the two devices but
through the hub. Stubbed per device: Lima, the VMs' job and browser helpers, the session's guest and the opening of a
vault item.

The scene of `tests/platform/hub/capacity/test_work_start_placed.py`: `A`, the session's device, has no room for a work
VM, `B` has. Every test ends with the same question (`_nothing_left`): no placement lives at the hub, `B` holds no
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

from agent_hub.workplace import jobs
from agent_hub.workplace.store import ATTEMPT_LEASE
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start_placed import FULL, ROOMY, scene, switched_off, switches
from tests.platform.hub.capacity.test_work_start_placed_switched_off import OFF, _context
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.stream.support import LiveHub
from tests.platform.hub.stream.test_run_placed_end_to_end import _database, _spec, databases, recorded
from tests.platform.hub.stream.workplace_side import run_device
from tests.platform.hub.tasks.conftest import fleet

__all__ = ["databases", "fleet", "recorded", "scene", "switches"]

BOUND = 0.1
ROUTES = {
    ("POST", "/v1/device/work-start"),
    ("POST", "/v1/device/work-placements/report"),
    ("POST", "/v1/device/work-placements/cancel"),
    ("GET", "/v1/device/state"),
}
"""The short calls of a placed work VM (its stream passes on the device sockets, no call)."""
ITEM = "0193000c-0000-7000-8000-0000000000a1"
OPERATION = "0193000a-0000-7000-8000-0000000000f1"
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

    def start(self, sessions: int = 1) -> None:
        """`sessions` working sessions of tasks of their own on `A`, which is full from then on; both runners run."""
        for _ in range(sessions):
            self.moves.desk.online(self.a_actor, ROOMY)  # the session itself starts on `A`, full only for its work VM
            _task, session = self.moves.task(state="working")
            self.sessions.append(session)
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
        return self._run(actor, spec | {"capacity": dict(capacity)} | more)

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
            return _living(self.a) == []

        self.until("A ends its VMs", over)

    def nothing_left(self) -> None:
        """Every placement ended or is settled, and nothing of a VM stays on either device (module docstring)."""
        self.until("B deletes every VM", lambda: _living(self.b) == [] and self.b.look()["machine"] == {})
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


def _living(device: Device) -> list[list[Any]]:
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


def _in_the_time(recorded: list[tuple[str, str, str, float]]) -> None:
    """Every short call of the placed VMs, as the hub measures it, within the bound of a request."""
    timed: dict[str, list[float]] = {}
    for method, route, _kind, seconds in recorded:
        if (method, route) in ROUTES:
            timed.setdefault(f"{method} {route}", []).append(seconds)
    print("\n".join(f"E2E {name}: slowest {max(v) * 1000:.1f} ms of {len(v)}" for name, v in sorted(timed.items())))
    assert len(timed) == len(ROUTES), timed
    assert all(max(values) < BOUND for values in timed.values()), timed


def test_a_session_works_in_a_vm_of_another_device_as_in_its_own(
    placed: Scene, recorded: list[tuple[str, str, str, float]]
) -> None:
    """Start, command with the mirror, long job and its output, sync both ways, SSH agent, browser and release: the
    session of `A` gets the answers of a VM of its own device, and everything ran on `B`, once."""
    placed.start()
    a, b, [session] = placed.a, placed.b, placed.sessions
    vm = a.do("request", session=session)
    assert placed.placements(session) == [(placed.b_actor.id, "running", None)]
    assert [row[:3] + row[4:] for row in a.look()["vms"]] == [[vm, "task", "running", placed.b_actor.id]]

    made = a.exec(session, "make", sync="to_vm")
    assert (made["state"], made["exit_code"], made["output"]) == ("exited", 0, "built\n")
    assert made["synced"]["files"] == len(WORKSPACE)
    [mirrored] = b.look()["applied"]
    assert all(name.encode() in mirrored and data in mirrored for name, data in WORKSPACE.items())

    serving = a.exec(session, "./serve", wait_seconds=0)
    assert (serving["state"], a.output(session, serving["job_id"])["output"]) == ("running", "one\n")
    b.do("job", command="./serve", output=b"one\ntwo\n", state="exited", code=0)
    ended = a.output(session, serving["job_id"])
    assert (ended["state"], ended["exit_code"], ended["output"]) == ("exited", 0, "one\ntwo\n")

    a.do("workspace", files=WORKSPACE | {"new.txt": b"changed since\n"})
    assert a.sync(session, direction="to_vm")["files"] == 1
    assert b"changed since\n" in b.look()["applied"][1]
    b.do("pack", files={"result.txt": b"42\n"})
    assert a.sync(session, direction="from_vm", path="out")["files"] == 1
    [(directory, brought)] = a.look()["imports"]
    assert (directory, b"result.txt" in brought, b"42\n" in brought) == ("out", True, True)

    signed = a.exec(session, "ssh host true", ssh_keys=[ITEM])
    assert (signed["state"], signed["exit_code"]) == ("exited", 0)
    placed.until("the key's end is recorded", lambda: a.look()["audited"])
    assert f"vault:{ITEM}".encode() in b.look()["relayed"]  # the socket in `B`'s VM listed the key `A` opened
    [row] = a.look()["audited"]
    assert (row["action"], row["target_id"], row["detail"]["connections"]) == ("vault.ssh", ITEM, 1)

    browsed = a.do("browse", session=session, operation=OPERATION)
    assert (browsed["opened"], browsed["url"], browsed["closed"]) == ("open", "https://example.test/", True)
    assert browsed["vm"] != vm
    assert b.look()["browsed"] >= 1
    assert sorted(state for _target, state, _reason in placed.placements(session)) == ["cancelled", "running"]

    assert b.look()["started"] == ["make", "./serve", "ssh host true"]
    assert a.do("release", session=session) == {"released": True, "workvm_id": vm}
    assert (placed.b_actor.id, "cancelled", "released") in placed.placements(session)
    placed.nothing_left()
    _in_the_time(recorded)


def test_a_stopped_vm_goes_on_with_its_disk_and_a_running_one_ends_when_its_runner_restarts(
    placed: Scene, recorded: list[tuple[str, str, str, float]]
) -> None:
    """A paused session's VM stops on `B` and keeps its disk, also over a restart of `B`'s runner: the next command
    runs in the same instance. A running VM whose runner restarts ends: the session hears it, no command runs a second
    time, and the next one gets a new VM."""
    placed.start()
    a, [session] = placed.a, placed.sessions
    vm = a.do("request", session=session)
    assert a.exec(session, "make")["output"] == "built\n"
    [(instance, (state, slot))] = placed.b.look()["machine"].items()
    assert state == "Running"

    assert a.do("pause", session=session) == [vm]
    assert placed.placements(session) == [(placed.b_actor.id, "stopped", None)]
    placed.until("B stops the VM", lambda: placed.b.look()["machine"] == {instance: ("Stopped", slot)})
    assert placed.restart_b()["started"] == ["make"]
    assert a.exec(session, "make again")["output"] == "built again\n"
    found = placed.b.look()
    assert (found["machine"], found["clones"], found["started"]) == ({instance: ("Running", slot)}, 0, ["make again"])
    assert [row[0] for row in _living(a)] == [vm]
    assert placed.placements(session) == [(placed.b_actor.id, "running", None)]

    serving = a.exec(session, "./serve", wait_seconds=0)
    assert placed.restart_b()["started"] == ["make again", "./serve"]
    placed.settled()
    assert placed.placements(session) == [(placed.b_actor.id, "ended", "restart")]
    with pytest.raises(Refused, match="not_found"):
        a.output(session, serving["job_id"])
    assert placed.b.look()["started"] == []
    fresh = a.do("request", session=session)
    assert fresh != vm
    assert a.exec(session, "make")["output"] == "built\n"
    assert (placed.b.look()["started"], placed.b.look()["clones"]) == (["make"], 1)
    assert a.do("release", session=session)["released"]
    placed.nothing_left()
    _in_the_time(recorded)


def test_the_vm_of_a_lost_device_ends_and_is_deleted_there_when_it_comes_back(
    placed: Scene, recorded: list[tuple[str, str, str, float]]
) -> None:
    """`B` falls silent with a job in the VM: once its lease ran out the hub ends the placement, and `A` its VM. When
    `B` comes back its orders list the placement no more, so it deletes the instance Lima still runs."""
    placed.start()
    a, [session] = placed.a, placed.sessions
    a.do("request", session=session)
    serving = a.exec(session, "./serve", wait_seconds=0)
    before = placed.b.kill()
    assert [state for state, _slot in before["machine"].values()] == ["Running"]
    assert placed.placements(session) == [(placed.b_actor.id, "running", None)]  # its lease still runs
    placed.moves.desk.offline(placed.b_actor)
    placed.pass_time(ATTEMPT_LEASE.total_seconds() + 1)

    placed.settled()
    assert [state for _target, state, _reason in placed.placements(session)] == ["lost"]
    with pytest.raises(Refused, match="not_found"):
        a.output(session, serving["job_id"])
    placed.b_returns(before)
    placed.nothing_left()
    _in_the_time(recorded)


@contextmanager
def _switched_off(placed: Scene) -> Iterator[None]:
    """Both apps of the hub with `work_vm_anywhere` off, as every process of a hub whose file switched it off."""
    state = placed.live.app.state
    original = state.hub
    with switched_off(placed.moves):
        state.hub = replace(original, config=replace(original.config, features=OFF))
        try:
            yield
        finally:
            state.hub = original


def test_switching_off_ends_the_running_and_the_stopped_vms_on_both_devices(
    placed: Scene, recorded: list[tuple[str, str, str, float]]
) -> None:
    """One session's VM runs with a job, another's is stopped with its disk: the hub ends both, `B` deletes both
    instances and `A` both records."""
    placed.start(sessions=2)
    a, (working, paused) = placed.a, placed.sessions
    for session in placed.sessions:
        a.do("request", session=session)
    a.exec(working, "./serve", wait_seconds=0)
    assert len(a.do("pause", session=paused)) == 1
    placed.until(
        "B runs one VM and keeps the other's disk",
        lambda: sorted(state for state, _slot in placed.b.look()["machine"].values()) == ["Running", "Stopped"],
    )
    with _switched_off(placed):
        assert jobs.switched_off(_context(placed.moves, OFF)) == 2
        placed.nothing_left()
    for session in placed.sessions:
        assert placed.placements(session) == [(placed.b_actor.id, "cancelled", "switched_off")]
    _in_the_time(recorded)
