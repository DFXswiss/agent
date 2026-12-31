"""The calls stream of a placed work VM over the devices' own sockets (ML-18 of docs/platform/runner-host-inventory.md,
"Stream"; `agent_hub.runplace.stream`, phase `calls`, and `agent_hub.workplace.stream`).

The real hub on a uvicorn server with device sockets of `websockets` clients (`GET /v1/device/ws`) and the scene of
`tests/platform/hub/capacity/test_work_start_placed.py`: the session's device `A` is full, the hub places its work VM on
`B`, which accepts and boots it. Then `A` opens the source's end of the phase `calls`, the hub hints `B` (`work.call`
with the placement's ID only), `B` joins, and the frames pass between the two sockets; the audit names the work
placement. An end of a device the placement does not name in that role, of a placement that does not run (before its
start, after its cancel, past its lease) and of the phase of a run is `not_found`. An open stream lasts as long as the
placement runs: the hub repeats the check of the target's end and ends the stream `expired` after a cancel or a lease
that ran out. The phase exists only while the
switch `work_vm_anywhere` is on: off, a frame of it closes the socket as an invalid frame, as before the phase existed,
without a statement or a hint - also for a running placement, whose calls the switch thus ends. Every HTTP call made
while the ends wait is answered; its time is printed and judged by no test (ADR-3753).

The last five tests make these calls end to end: the production runner code of both devices, each a process of its own,
on the same hub (`workplace_scene.py`, ADR-2020 D-2020-13).
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection

from agent_hub.errors import HubError
from agent_hub.features import WORK_VM_ANYWHERE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.runplace import store as runplace
from agent_hub.runplace import stream
from agent_hub.workplace import jobs
from agent_hub.workplace import stream as workstream
from agent_hub.workplace.store import ATTEMPT_LEASE
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start_placed import CANCEL, FULL, ROOMY, announced, poll, report
from tests.platform.hub.capacity.test_work_start_placed_switched_off import OFF, _context
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.stream.support import LiveHub
from tests.platform.hub.stream.test_run_placed_end_to_end import databases, recorded
from tests.platform.hub.stream.test_run_relay import _device, relay
from tests.platform.hub.stream.test_run_stream import _key, _send, _socket, _timed_calls
from tests.platform.hub.stream.workplace_scene import (
    WORKSPACE,
    Refused,
    Scene,
    hub_switched_off,
    living,
    placed,
    short_calls_reported,
)
from tests.platform.hub.stream.workplace_side import VALUE
from tests.platform.hub.tasks.conftest import fleet
from tests.platform.hub.tasks.support import Desk

__all__ = ["databases", "fleet", "placed", "recorded", "relay"]

PHASE = stream.CALLS
ITEM = "0193000c-0000-7000-8000-0000000000a1"
OPERATION = "0193000a-0000-7000-8000-0000000000f1"


@pytest.fixture
def switches(request: pytest.FixtureRequest) -> Switches | None:
    """Every feature on but the one-core rule of every work VM, `work_vm_anywhere` on (as the capacity suite of the
    placed work VMs); a test parametrized with `switches` True runs with it off."""
    off = getattr(request, "param", False)
    return feature_switches.without(WORK_VM_ONE_CORE_ALL, *([WORK_VM_ANYWHERE] if off else []))


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    announced(moves, moves.short, moves.room)
    return moves


def _placed(scene: Moves) -> str:
    """A work VM of a working session on the full `A`, placed on `B` (not started yet)."""
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    answer = poll(scene, session)
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id), answer
    return str(answer["placement_id"])


def _running(scene: Moves) -> str:
    placement = _placed(scene)
    assert report(scene, scene.room, placement, "accepted").json()["state"] == "accepted"
    assert report(scene, scene.room, placement, "started").json()["state"] == "running"
    return placement


def _next(socket: ClientConnection, kind: str, timeout: float = 10) -> dict[str, Any]:
    """The next frame of `kind` (`run.` for any frame of a stream); other frames in between are skipped."""
    deadline = time.monotonic() + timeout
    while True:
        frame: dict[str, Any] = json.loads(socket.recv(timeout=max(deadline - time.monotonic(), 0.01)))
        found = str(frame.get("type", ""))
        if found == kind or (kind == "run." and found.startswith("run.")):
            return frame


def _audited(scene: Moves, placement: str, count: int) -> list[tuple[Any, ...]]:
    """The audit rows of the placement's stream, once `count` of them were written (in a worker thread)."""
    deadline = time.monotonic() + 10
    while True:
        rows = scene.desk.rows(
            "SELECT action, target_kind, detail->>'phase' FROM hub.audit WHERE target_id = %s ORDER BY seq", placement
        )
        if len(rows) >= count or time.monotonic() > deadline:
            return rows
        time.sleep(0.05)


def test_the_source_opens_the_target_is_hinted_and_the_frames_pass(
    hub: HubHarness, live: LiveHub, scene: Moves
) -> None:
    placement = _running(scene)
    source = _socket(live, _key(scene, scene.short))
    target = _socket(live, _key(scene, scene.room))
    _send(source, "run.open", placement, "source", phase=PHASE)
    assert _next(target, workstream.HINT) == {"type": workstream.HINT, "placement_id": placement}
    _send(target, "run.open", placement, "target", phase=PHASE)
    paired = [_next(source, "run."), _next(target, "run.")]
    assert [(frame["type"], frame["phase"], frame["role"]) for frame in paired] == [
        ("run.paired", PHASE, "source"),
        ("run.paired", PHASE, "target"),
    ]
    _send(target, "run.credit", placement, "target", phase=PHASE, n=stream.WINDOW)
    credit = _next(source, "run.")
    found = (credit["type"], credit["role"], credit.get("n"), credit.get("reason"))
    assert found == ("run.credit", "source", stream.WINDOW, None)
    _send(source, "run.data", placement, "source", phase=PHASE, data="c2VhbGVk", more=False)
    received = _next(target, "run.")
    assert (received["type"], received["role"], received["data"]) == ("run.data", "target", "c2VhbGVk")
    _send(target, "run.data", placement, "target", phase=PHASE, data="YW5zd2Vy", more=False)  # without credit
    assert _next(target, "run.")["reason"] == "flow"
    assert _next(source, "run.")["reason"] == "flow"
    assert _audited(scene, placement, 2) == [
        ("run_stream.connect", "work_placement", PHASE),
        ("run_stream.close", "work_placement", PHASE),
    ]


def test_an_end_the_placement_does_not_name_is_not_found(hub: HubHarness, live: LiveHub, scene: Moves) -> None:
    """Before the start there is no VM to call; afterwards only `A` as the source and `B` as the target join, never in
    the other role, and the phase of a run does not take a work placement."""
    placement = _placed(scene)
    source = _socket(live, _key(scene, scene.short))
    target = _socket(live, _key(scene, scene.room))
    _send(source, "run.open", placement, "source", phase=PHASE)  # placed, not running
    assert _next(source, "run.")["reason"] == "not_found"
    report(scene, scene.room, placement, "accepted")
    report(scene, scene.room, placement, "started")
    _send(target, "run.open", placement, "source", phase=PHASE)  # B is the target, never the source
    assert _next(target, "run.")["reason"] == "not_found"
    _send(source, "run.open", placement, "target", phase=PHASE)  # A is the source, never the target
    assert _next(source, "run.")["reason"] == "not_found"
    _send(source, "run.open", placement, "source", phase="workspace")  # no run of that ID
    assert _next(source, "run.")["reason"] == "not_found"
    _send(source, "run.open", placement, "source", phase=PHASE)  # now admitted: the target is hinted
    assert _next(target, workstream.HINT)["placement_id"] == placement
    _send(source, "run.close", placement, "source", phase=PHASE)


def test_a_placement_whose_lease_ran_out_takes_no_end(hub: HubHarness, live: LiveHub, scene: Moves) -> None:
    placement = _running(scene)
    source = _socket(live, _key(scene, scene.short))
    hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    _send(source, "run.open", placement, "source", phase=PHASE)
    assert _next(source, "run.")["reason"] == "not_found"


def test_a_placement_that_ended_takes_no_end(hub: HubHarness, live: LiveHub, scene: Moves) -> None:
    """A cancelled placement: its source's end is `not_found` (one placement per scene: the session's device `A` is
    full after the first, so a second working session of the scene would not run on `A`)."""
    placement = _running(scene)
    source = _socket(live, _key(scene, scene.short))
    cancelled = scene.fleet.client(scene.short).post(CANCEL, json={"placement_id": placement, "reason": "released"})
    assert cancelled.json()["state"] == "cancelled"
    _send(source, "run.open", placement, "source", phase=PHASE)
    assert _next(source, "run.")["reason"] == "not_found"


@pytest.mark.parametrize("ended", ["cancelled", "lease"])
def test_an_open_stream_ends_with_its_placement(
    hub: HubHarness, live: LiveHub, scene: Moves, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    """The hub repeats the check of the target's end while the stream is open (here every 200 ms instead of hourly):
    it survives every check while the placement runs, and the target is hinted only once, by the source's opening. The
    first check after the placement was cancelled, or after its lease ran out, ends it `expired` at both ends."""
    checks: list[str] = []
    admitted = workstream.admitted

    def counted(
        connection: Any, device: UUID, placement: UUID, *, phase: str, role: str, now: datetime
    ) -> tuple[UUID, UUID]:
        checks.append(role)
        return admitted(connection, device, placement, phase=phase, role=role, now=now)

    monkeypatch.setattr(workstream, "admitted", counted)
    monkeypatch.setattr(stream, "STREAM_SECONDS", 0.2)
    placement = _running(scene)
    source = _socket(live, _key(scene, scene.short))
    target = _socket(live, _key(scene, scene.room))
    _send(source, "run.open", placement, "source", phase=PHASE)
    assert _next(target, workstream.HINT)["placement_id"] == placement
    _send(target, "run.open", placement, "target", phase=PHASE)
    assert [_next(socket, "run.")["type"] for socket in (source, target)] == ["run.paired"] * 2
    seen = _types_within(target, 1.5)
    assert workstream.HINT not in seen
    assert "run.closed" not in seen
    assert len(checks) >= 4
    assert checks == ["source"] + ["target"] * (len(checks) - 1)
    if ended == "cancelled":
        body = {"placement_id": placement, "reason": "released"}
        assert scene.fleet.client(scene.short).post(CANCEL, json=body).json()["state"] == "cancelled"
    else:
        hub.clock.advance(int(runplace.ATTEMPT_LEASE.total_seconds()) + 1)
    for socket in (source, target):
        frame = _next(socket, "run.")
        assert (frame["type"], frame["reason"]) == ("run.closed", "expired")
    assert (UUID(placement), PHASE) not in stream.CHANNELS.transfers
    assert [row[0] for row in _audited(scene, placement, 2)][-2:] == ["run_stream.connect", "run_stream.close"]


def _closed_code(socket: ClientConnection, timeout: float = 10) -> int | None:
    """The close code the hub ended `socket` with (frames before the end are skipped)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            socket.recv(timeout=max(deadline - time.monotonic(), 0.01))
        except ConnectionClosed as ended:
            return None if ended.rcvd is None else ended.rcvd.code


def _types_within(socket: ClientConnection, seconds: float) -> list[str]:
    """The types of every frame the socket gets within `seconds`."""
    found: list[str] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            found.append(str(json.loads(socket.recv(timeout=max(deadline - time.monotonic(), 0.01))).get("type")))
        except TimeoutError:
            break
    return found


@pytest.mark.parametrize("switches", [True], indirect=True)
@pytest.mark.parametrize("kind", ["run.open", "run.data"])
def test_with_the_switch_off_the_phase_calls_is_an_invalid_frame_as_before(
    hub: HubHarness, live: LiveHub, scene: Moves, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """`work_vm_anywhere` off: a frame of the phase `calls` is treated exactly as before the phase existed - it breaks
    the form and the hub closes the socket (1008) - without a statement of either check and without a hint, also for a
    running placement made while the switch was on (recorded here directly, as the switch off makes none). So switching
    the switch off ends the calls of every running placed VM; its placement is still served by the existing cancel
    path."""
    checked: list[str] = []
    monkeypatch.setattr(workstream, "admitted", lambda *_args, **_kwargs: checked.append("work"))
    monkeypatch.setattr(stream, "admitted", lambda *_args, **_kwargs: checked.append("run"))
    _, session = scene.task(state="working")
    seq = scene.desk.rows(
        "INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, closed_at) VALUES (%s, %s, %s, 'work', 1, 4096, 20480, %s, %s, %s, %s) RETURNING seq",
        session,
        f"{1:016x}",
        scene.short.id,
        scene.now(),
        scene.now(),
        scene.now(),
        scene.now(),
    )[0][0]
    placement = "0193002d-0000-7000-8000-0000000000d7"
    scene.desk.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, created_at, expires_at, accepted_at, started_at)"
        " SELECT %s, %s, s.id, s.task_id, %s, %s, 1, 4096, 20480, 'running', %s, %s, %s, %s FROM hub.session s"
        " WHERE s.id = %s",
        placement,
        seq,
        scene.short.id,
        scene.room.id,
        scene.now(),
        scene.now() + runplace.ATTEMPT_LEASE,
        scene.now(),
        scene.now(),
        session,
    )
    source = _socket(live, _key(scene, scene.short))
    target = _socket(live, _key(scene, scene.room))
    extra = {"data": "c2VhbGVk", "more": False} if kind == "run.data" else {}
    _send(source, kind, placement, "source", phase=PHASE, **extra)
    assert _closed_code(source) == 1008
    assert workstream.HINT not in _types_within(target, 1.0)
    assert checked == []
    assert (UUID(placement), PHASE) not in stream.CHANNELS.transfers
    cancelled = scene.fleet.client(scene.short).post(CANCEL, json={"placement_id": placement, "reason": "released"})
    assert cancelled.json()["state"] == "cancelled"


@pytest.mark.parametrize("calls", [False, True])
def test_the_phase_calls_parses_only_with_the_switch_on(calls: bool) -> None:
    """`stream.parse` and `Channels.frame` without `calls` refuse the phase like any unknown phase, before any check;
    with it the frame parses and its end is checked."""
    frame = {"type": "run.open", "placement": "0193002d-0000-7000-8000-0000000000d1", "phase": PHASE, "role": "source"}
    checked: list[str] = []

    async def admit(device: UUID, placement: UUID, phase: str, role: str) -> bool:
        checked.append(phase)
        return False

    async def audit(*_args: Any) -> None:
        return None

    class Sink:
        def __init__(self) -> None:
            self.device_id = UUID(int=1)
            self.close_code: int | None = None
            self.frames: list[str] = []

        def drop_refusals(self, start: str) -> None:
            """None waits: every frame is read at once."""

        def offer_data(self, text: str, lane: object = None) -> bool:
            self.frames.append(text)
            return True

    if not calls:
        with pytest.raises(stream.FrameInvalid):
            stream.parse(frame)
        with pytest.raises(stream.FrameInvalid):
            asyncio.run(stream.Channels().frame(Sink(), frame, admit=admit, audit=audit))
        assert checked == []
        return
    assert stream.parse(frame, calls=True)[2] == PHASE
    asyncio.run(stream.Channels().frame(Sink(), frame, admit=admit, audit=audit, calls=True))
    assert checked == [PHASE]


@pytest.mark.parametrize(("phase", "role"), [("workspace", "source"), ("result", "target"), (PHASE, "observer")])
def test_the_check_of_a_work_placement_takes_only_the_phase_calls(phase: str, role: str) -> None:
    """`workstream.admitted` refuses another phase or role before it reads anything, and a run's check
    (`stream.admitted`) refuses the phase `calls` the same way: neither table answers for the other."""
    device, placement, now = UUID(int=1), UUID(int=2), datetime.now(UTC)
    with pytest.raises(HubError) as raised:
        workstream.admitted(None, device, placement, phase=phase, role=role, now=now)
    assert raised.value.code == "not_found"
    with pytest.raises(HubError):
        stream.admitted(None, device, placement, phase=PHASE, role="source", now=now)


def test_waiting_ends_hold_up_no_call_of_the_hub(hub: HubHarness, live: LiveHub, scene: Moves) -> None:
    """The source's end waits for a target that never joins: the hub holds no frame for it, and every HTTP call made
    meanwhile is answered (the admission is one statement over the primary key, in a worker thread)."""
    placement = _running(scene)
    source = _socket(live, _key(scene, scene.short))
    _send(source, "run.open", placement, "source", phase=PHASE)
    timings = _timed_calls(live, _key(scene, scene.short), 20)
    print(f"CALLS-STREAM GET /v1/device/state while an end waits: {max(timings) * 1000:.1f} ms at the client")
    assert (UUID(placement), PHASE) in stream.CHANNELS.transfers
    assert len(timings) == 20


def test_a_session_works_in_a_vm_of_another_device_as_in_its_own(
    placed: Scene, recorded: list[tuple[str, str, str, float]]
) -> None:
    """Start, command with the mirror, long job and its output, sync both ways, browser and release: the session of `A`
    gets the answers of a VM of its own device, and everything ran on `B`, once. A command with a vault item or an SSH
    key is refused before `A` opens one, because `B` is a platform device."""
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

    for credential in ({"ssh_keys": [ITEM]}, {"vault": [{"item": ITEM, "name": "TOKEN"}]}):
        with pytest.raises(Refused, match="forbidden"):  # `B` is a platform device (rule E-62)
            a.exec(session, "ssh host true", **credential)
    assert (a.look()["opened"], b.look()["values"], b.look()["relayed"]) == ([], [], b"")

    browsed = a.do("browse", session=session, operation=OPERATION)
    assert (browsed["opened"], browsed["url"], browsed["closed"]) == ("open", "https://example.test/", True)
    assert browsed["vm"] != vm
    assert b.look()["browsed"] >= 1
    assert sorted(state for _target, state, _reason in placed.placements(session)) == ["cancelled", "running"]

    assert b.look()["started"] == ["make", "./serve"]
    assert a.do("release", session=session) == {"released": True, "workvm_id": vm}
    assert (placed.b_actor.id, "cancelled", "released") in placed.placements(session)
    placed.nothing_left()
    short_calls_reported(recorded)


def test_a_vm_on_an_own_device_of_the_organization_gets_the_items_and_keys_of_its_session(
    placed: Scene, recorded: list[tuple[str, str, str, float]]
) -> None:
    """`A` and `B` are own devices of the session's organization: the hub places the VM on `B`, `A` opens the item and
    the key, the job on `B` gets the value, and its agent socket lists the key, which stays on `A`."""
    placed.start(own=True)
    a, b, [session] = placed.a, placed.b, placed.sessions
    a.do("request", session=session)
    assert placed.placements(session) == [(placed.b_actor.id, "running", None)]

    made = a.exec(session, "make", vault=[{"item": ITEM, "name": "TOKEN"}])
    assert (made["state"], made["output"]) == ("exited", "built\n")
    assert b.look()["values"] == [VALUE]

    signed = a.exec(session, "ssh host true", ssh_keys=[ITEM])
    assert (signed["state"], signed["exit_code"]) == ("exited", 0)
    placed.until("the key's end is recorded", lambda: a.look()["audited"])
    assert f"vault:{ITEM}".encode() in b.look()["relayed"]  # the socket in `B`'s VM listed the key `A` opened
    [row] = a.look()["audited"]
    assert (row["action"], row["target_id"], row["detail"]["connections"]) == ("vault.ssh", ITEM, 1)
    assert (a.look()["opened"], b.look()["opened"]) == ([ITEM, ITEM], [])

    assert a.do("release", session=session)["released"]
    placed.nothing_left()
    short_calls_reported(recorded)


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
    assert [row[0] for row in living(a)] == [vm]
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
    short_calls_reported(recorded)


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
    short_calls_reported(recorded)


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
    with hub_switched_off(placed):
        assert jobs.switched_off(_context(placed.moves, OFF)) == 2
        placed.nothing_left()
    for session in placed.sessions:
        assert placed.placements(session) == [(placed.b_actor.id, "cancelled", "switched_off")]
    short_calls_reported(recorded)


@pytest.mark.parametrize("newer", [True, False], ids=["relay", "device-sockets"])
def test_the_target_of_a_stream_of_calls_is_hinted_once(live: LiveHub, scene: Moves, relay: Any, newer: bool) -> None:
    """A second hint would make the target join once more after the stream, where nobody waits for it."""
    placement = _running(scene)
    source_socket = _device(live, scene, scene.short)
    target_socket = _device(live, scene, scene.room, relayed=newer)
    _send(source_socket, "run.open", placement, "source", phase=PHASE)
    seen = _types_within(target_socket, 1.0)
    assert seen.count(workstream.HINT) == 1
    _send(target_socket, "run.open", placement, "target", phase=PHASE)
    assert _next(target_socket, "run.")["type"] == ("run.relay" if newer else "run.paired")
    _send(source_socket, "run.renew", placement, "source", phase=PHASE)
    assert workstream.HINT not in _types_within(target_socket, 0.5)
