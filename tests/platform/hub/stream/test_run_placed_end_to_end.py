"""Placed test runs end to end (rule E-92, ADR-1774 section 6, ADR-1776): the real hub with PostgreSQL and the
production runner code of every device, each device a process of its own.

Real in each test:

- the hub: the app of the test harness (for the scene) and the same hub served by uvicorn on a loopback port, one
  database; every device reaches it only over that port;
- every device in its own process (`runplace_side.run_device`, multiprocessing `spawn`): its own runner home, its own
  store of task keys below it, its own runner database, its registered device keys, the production `HubClient`
  (signed requests, answers verified with the hub's key), the production device socket `WsClient` with the channel
  that carries the run's stream, and the production runner code - `Target` following its real desired state, and on
  the session's device `TestRuns` with `Source`.
  Nothing passes between two devices' processes but through the hub; no key, file or store is shared.

Stubbed, because a work VM cannot run them: Lima, the VMs' job helper and the session's guest, per device (the fakes of
`tests/platform/runner/workvm/kit.py`: the guest exports the workspace below with its executable bit, the helper
applies the mirror and runs the scripted command). Everything above them is the production code.

The scene of #4234, controlled: `A` reports a work VM disk quota of 100 GiB taken by two VMs of 50 GiB (no room for a
new work VM now). Fresh runs of 1 and 2 cores go to `B`; `A` and its session stay. The same run on `A` (one device:
`B` busier, `A` with room) gives the same result and the same workspace in the VM. A handoff: `B`, the least occupied,
refuses the VM physically, and the hub gives the run to `C`, which runs it. The switch goes off while `B` holds a run,
before and after its command started: the command never runs twice. Every hub request of these runs is
recorded by the hub's own timing, its figures printed and judged by no test (ADR-3753); no call carries the stream,
which passes on the devices' sockets.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_cli.pg import create_database, drop_database
from agent_hub.capacity import disk
from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.http import timing
from agent_hub.runplace import jobs
from agent_runner.runplace.source import MAY_HAVE_RUN
from agent_runner.store.migrate import migrate
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import ROOMY, busy, operation, placed
from tests.platform.hub.capacity.test_run_placement_switched_off import OFF, _context
from tests.platform.hub.capacity.test_run_placement_vault import item_of, only_writer, own
from tests.platform.hub.conftest import TEST_HUB_SEED, TEST_POSTGRES, TEST_PUBLIC_URL
from tests.platform.hub.credentials.support import CANARY
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.runplace_side import DELETIONS_KEY, run_device
from tests.platform.hub.stream.support import LiveHub, wait_for
from tests.platform.hub.tasks.conftest import fleet
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.vault.test_vault import KEY

__all__ = ["fleet"]

pytestmark = pytest.mark.usefixtures("work_starts_left")
"""The hub judges each start after its answer, as in production, and the runner's next poll reads the result."""

GIB = 1024
QUOTA_TAKEN = {**ROOMY, disk.ROOM: 0, disk.RECLAIM: 0, disk.MAX: 100 * GIB}
"""`A` of #4234: a work VM disk quota of 100 GiB, taken by two work VMs of 50 GiB - no room for a new work VM now."""
PYTEST_PASS = b"collected 3 items\n...\n==== 3 passed in 0.10s ====\n"
WORKSPACE = {
    "repos/o/r/test_calc.py": b"assert 1 + 1 == 2\n",
    "repos/o/r/run.sh": b"#!/bin/sh\npytest -q\n",
    "repos/o/r/uncommitted.txt": b"not committed, not pushed\n",
    # dotfiles travel like every file, also one whose name starts like the mirror's own metadata
    "repos/o/r/.env.example": b"MODE=test\n",
    "repos/o/r/.github/workflows/ci.yml": b"on: push\n",
    ".workvm-notes.txt": b"a file of the session, not of the mirror\n",
    ".workvm/screenshots/shot.png": b"\x89PNG\r\n",
}
EXECUTABLE = {"repos/o/r/run.sh"}
EXPECTED = {
    **{name: [0o755 if name in EXECUTABLE else 0o644, data.hex()] for name, data in WORKSPACE.items()},
    # the mirror's own first member, the deletion list of `agent_runner.workvm.sync`: a fresh VM deletes nothing
    DELETIONS_KEY: [[]],
}
ROUTES = {
    ("POST", "/v1/device/work-start"),
    ("POST", "/v1/device/run-placements/report"),
    ("POST", "/v1/device/run-placements/cancel"),
    ("GET", "/v1/device/state"),
    ("POST", "/v1/device/vault/items/{id}/use"),
}
"""The short calls of a placed run, each timed whole (the stream itself passes on the device sockets, no call)."""


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM (ADR-2054), which refuses the run of two cores at once
    (`tests/platform/hub/capacity/test_work_start_cap.py` tests it for a placed run), as in the capacity suites."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    placed(moves, moves.short, moves.room)
    return moves


@pytest.fixture
def databases() -> Iterator[list[str]]:
    """Runner databases on the test server, one per device a test asks for (`take`)."""
    admin = os.environ[TEST_POSTGRES]
    names: list[str] = []
    yield names
    for name in names:
        drop_database(admin, name)


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, float]]:
    """Every request the hub times (`Timings.request`: a WebSocket up to its accept), as the hub measures it."""
    found: list[tuple[str, str, str, float]] = []
    request = timing.TIMINGS.request

    def record(method: str, route: str, kind: str, seconds: float) -> None:
        found.append((method, route, kind, seconds))
        request(method, route, kind, seconds)

    monkeypatch.setattr(timing.TIMINGS, "request", record)
    return found


def _database(names: list[str]) -> str:
    name = "t_run_" + uuid.uuid4().hex[:12]
    dsn = create_database(os.environ[TEST_POSTGRES], name)
    names.append(name)
    assert migrate(dsn).status == "applied"
    return dsn


def _keys(actor: Actor) -> tuple[str, str]:
    identity = actor.identity
    return identity.kem_public().hex(), identity.sig_public().hex()


def _spec(  # noqa: PLR0917 - one device of the scene
    scene: Moves, live: LiveHub, actor: Actor, home: Path, dsn: str, peers: list[Actor]
) -> dict[str, Any]:
    key = scene.fleet.client(actor).key
    assert key is not None
    ((features, capacity),) = scene.desk.rows("SELECT features, capacity FROM hub.device WHERE id = %s", actor.id)
    hub_key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(TEST_HUB_SEED)).public_key().public_bytes_raw()
    home.mkdir(parents=True)
    return {
        "role": "target",
        "device": actor.id,
        "home": str(home),
        "dsn": dsn,
        "kem": actor.identity.kem.private_bytes_raw().hex(),
        "sig": actor.identity.sig.private_bytes_raw().hex(),
        "key_id": key.key_id,
        "hub_url": TEST_PUBLIC_URL,
        "hub_key": hub_key.hex(),
        "port": live.port,
        "wall": live.clock().timestamp(),
        "peers": {peer.id: _keys(peer) for peer in peers},
        "output": PYTEST_PASS.hex(),
        "out": str(home / "out.json"),
        "stop": str(home / "stop"),
        # what this device announces and reports on its socket: its row at the hub, as the scene set it
        "features": list(features),
        "capacity": dict(capacity),
    }


def _play(
    scene: Moves,
    live: LiveHub,
    tmp: Path,
    names: list[str],
    devices: list[Actor],
    *,
    session: str,
    op: str,
    cpus: int,
    refusing: frozenset[str] = frozenset(),
    quota_vms: int = 0,
    changes: Mapping[str, Mapping[str, Any]] | None = None,
    meanwhile: Callable[[Path], None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Every device a process of its own (module docstring); the first one is the session's and runs the `test.run`.
    The outputs of every device, by device ID, the source's result under `result`. `changes` adds to the
    specifications by device ID; `meanwhile` is called with the run's directory while the devices work."""
    ((task, org, wg),) = scene.desk.rows(
        "SELECT task_id::text, org_id::text, wg_id::text FROM hub.session WHERE id = %s", session
    )
    run = tmp / op
    specs = []
    for index, actor in enumerate(devices):
        spec = _spec(scene, live, actor, run / actor.id, _database(names), devices)
        if actor.id in refusing:
            spec["free_mib"] = 1  # the runner finds no room for the VM and refuses it physically
        if index == 0:
            spec.update(
                role="source",
                session=session,
                task=task,
                org=org,
                wg=wg,
                operation=op,
                cpus=cpus,
                queue_seconds=30,
                result=str(run / actor.id / "result.json"),
                quota_vms=quota_vms,
                workspace={name: data.hex() for name, data in WORKSPACE.items()},
                executable=sorted(EXECUTABLE),
            )
        specs.append({**spec, **(changes or {}).get(actor.id, {})})
    context = multiprocessing.get_context("spawn")
    processes = [context.Process(target=run_device, args=(spec,)) for spec in specs]
    for process in processes:
        process.start()
    try:
        if meanwhile is not None:
            meanwhile(run)
    except BaseException:  # no device outlives the test
        for process in processes:
            process.kill()
            process.join(30)
        raise
    result = Path(specs[0]["result"])
    deadline = time.monotonic() + 150
    while not result.exists() and time.monotonic() < deadline and processes[0].is_alive():
        time.sleep(0.1)
    for spec in specs:
        Path(spec["stop"]).touch()
    for process in processes:
        process.join(60)
        assert process.exitcode == 0, process.exitcode
    # the audit rows of the streams follow their frames (`agent_hub.stream.backlog.Rows`)
    assert wait_for(lambda: live.service._rows._task is None)
    outs = {spec["device"]: json.loads(Path(spec["out"]).read_text()) for spec in specs}
    outs[devices[0].id]["result_file"] = json.loads(result.read_text())
    # the devices' sockets ended with their processes (the hub counts them offline); like a daemon that reconnects,
    # each is online again with the capacity it reported, for the next run of the scene
    for actor, spec in zip(devices, specs, strict=True):
        scene.desk.online(actor, spec["capacity"])
    return outs


def _timed(recorded: list[tuple[str, str, str, float]]) -> dict[str, list[float]]:
    found: dict[str, list[float]] = {}
    for method, route, kind, seconds in recorded:
        if (method, route) in ROUTES:
            found.setdefault(f"{method} {route} ({kind})", []).append(seconds)
    return found


def _same(result: dict[str, Any]) -> dict[str, Any]:
    return {key: result[key] for key in ("state", "exit_code", "summary", "log", "tail", "reason")}


def _records(scene: Moves, op: str) -> dict[str, Any]:
    """What the hub records of one run, apart from the devices it ran on (ADR-1774 section 6: the same records with one
    device or two): the attempt's end, the stream's audit rows by action, phase and result, and whether every actor of
    them is the attempt's source or target (its authorization); no refused request of the run's devices."""
    ((placement, state, reason, outcome, source, target),) = scene.desk.rows(
        "SELECT id::text, state, reason, outcome, source::text, target::text FROM hub.run_placement"
        " WHERE operation_id = %s",
        op,
    )
    audit = scene.desk.rows(
        "SELECT action, detail->>'phase', result, actor_id::text FROM hub.audit"
        " WHERE target_kind = 'run_placement' AND target_id = %s",
        placement,
    )
    refused = scene.desk.rows(
        "SELECT count(*) FROM hub.audit WHERE action = 'request.refused' AND actor_id::text = ANY(%s)",
        [source, target],
    )
    return {
        "attempt": (state, reason, outcome),
        "stream": sorted((action, phase, result) for action, phase, result, _actor in audit),
        "authorized": all(actor in (source, target) for *_rest, actor in audit),
        "refused": refused[0][0],
    }


@pytest.mark.parametrize("cpus", [1, 2])
def test_issue_4234_runs_on_b_and_gives_the_same_result_as_on_a(  # noqa: PLR0917 - the scene's fixtures
    hub: Any,
    live: LiveHub,
    scene: Moves,
    databases: list[str],
    recorded: list[tuple[str, str, str, float]],
    tmp_path: Path,
    cpus: int,
) -> None:
    a, b = scene.short, scene.room

    # two devices: A's quota is taken, B has room - the run goes to B, A and its session stay
    _, session = scene.task(state="working")
    scene.desk.online(a, QUOTA_TAKEN)
    op = operation(scene, session)
    outs = _play(scene, live, tmp_path, databases, [a, b], session=session, op=op, cpus=cpus, quota_vms=2)
    two = outs[a.id]["result"]
    assert two["state"] == "passed"
    assert two["resources"]["cpus"] == cpus
    ((target, state),) = scene.desk.rows(
        "SELECT target::text, state FROM hub.run_placement WHERE operation_id = %s", op
    )
    assert (target, state) == (b.id, "ended")
    assert scene.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(a.id,)]
    assert scene.mark(session).target is None
    assert (outs[b.id]["started"], outs[a.id]["started"]) == (1, 0)
    assert outs[b.id]["members"] == EXPECTED
    ((task,),) = scene.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    # B holds no session row and made its own task key through its own store; A's is another key: nothing was copied
    assert outs[b.id]["sessions"] == 0
    assert outs[b.id]["workvms"] == [["run", session, task, "deleted", "run_ended"]]
    # A's two work VMs of 50 GiB that take its quota kept running throughout, and A started or deleted no VM
    assert [(scope, state, reason) for scope, _s, _t, state, reason in outs[a.id]["workvms"]] == [
        ("task", "running", None)
    ] * 2
    assert task in outs[b.id]["task_keys"]
    assert task in outs[a.id]["task_keys"]
    assert outs[a.id]["task_keys"][task] != outs[b.id]["task_keys"][task]

    # one device: B carries more work, A has room again - the same run on A, by the same path
    _, session_one = scene.task(state="working")
    ((task_one,),) = scene.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session_one)
    busy(scene, b, 3)
    scene.desk.online(a, ROOMY)
    op_one = operation(scene, session_one)
    outs_one = _play(scene, live, tmp_path, databases, [a, b], session=session_one, op=op_one, cpus=cpus)
    ((target_one,),) = scene.desk.rows("SELECT target::text FROM hub.run_placement WHERE operation_id = %s", op_one)
    assert target_one == a.id
    assert _same(outs_one[a.id]["result"]) == _same(two)
    assert outs_one[a.id]["members"] == EXPECTED
    assert (outs_one[a.id]["started"], outs_one[b.id]["started"]) == (1, 0)
    # the same records, authorization and lifecycle with one device as with two (ADR-1774 section 6): the attempt's end,
    # the stream's audit rows, every stream end by the attempt's own devices, no refused request, and the run's VM
    # created and deleted `run_ended` on the device it ran on, none on the other
    records_two, records_one = _records(scene, op), _records(scene, op_one)
    assert records_one == records_two
    assert records_two["attempt"] == ("ended", None, "passed")
    assert records_two["stream"] == sorted(
        [
            (action, phase, "ok")
            for action in ("run_stream.connect", "run_stream.close")
            for phase in ("workspace", "result")
        ]
    )
    assert records_two["authorized"]
    assert records_two["refused"] == 0
    assert outs_one[a.id]["workvms"] == [["run", session_one, task_one, "deleted", "run_ended"]]
    assert outs_one[b.id]["workvms"] == []
    assert outs_one[a.id]["sessions"] == outs[a.id]["sessions"]

    timed = _timed(recorded)
    print("\n".join(f"E2E {name}: slowest {max(v) * 1000:.1f} ms of {len(v)}" for name, v in sorted(timed.items())))
    assert any("work-start" in name for name in timed), timed


def test_a_refusing_target_hands_the_run_to_the_next_eligible_device(  # noqa: PLR0917 - the fixtures
    hub: Any,
    live: LiveHub,
    scene: Moves,
    databases: list[str],
    recorded: list[tuple[str, str, str, float]],
    tmp_path: Path,
) -> None:
    """A's quota is taken; B is the least occupied but its runner finds no room for the VM and refuses it; the hub
    gives the run to C, which runs it - A and B run nothing, and the session stays on A."""
    a, b = scene.short, scene.room
    c = scene.device(ROOMY)
    placed(scene, c)
    _, session = scene.task(state="working", away=(c,))
    busy(scene, c, 1, others=(c,))
    scene.desk.online(a, QUOTA_TAKEN)
    scene.desk.online(b, ROOMY)
    scene.desk.online(c, ROOMY)
    op = operation(scene, session)
    outs = _play(
        scene, live, tmp_path, databases, [a, b, c], session=session, op=op, cpus=1, refusing=frozenset({b.id})
    )
    assert outs[a.id]["result"]["state"] == "passed"
    rows = scene.desk.rows(
        "SELECT target::text, state, reason FROM hub.run_placement WHERE operation_id = %s ORDER BY created_at", op
    )
    assert [(target, state) for target, state, _reason in rows] == [(b.id, "refused"), (c.id, "ended")]
    assert (outs[a.id]["started"], outs[b.id]["started"], outs[c.id]["started"]) == (0, 0, 1)
    assert outs[c.id]["members"] == EXPECTED
    assert outs[b.id]["workvms"] == []
    assert scene.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(a.id,)]
    timed = _timed(recorded)
    print("\n".join(f"E2E {name}: slowest {max(v) * 1000:.1f} ms of {len(v)}" for name, v in sorted(timed.items())))


@pytest.mark.parametrize("named", [True, False])
def test_a_vault_item_of_the_run_is_opened_by_its_target(  # noqa: PLR0917 - the scene's fixtures
    hub: Any,
    live: LiveHub,
    scene: Moves,
    databases: list[str],
    recorded: list[tuple[str, str, str, float]],
    tmp_path: Path,
    named: bool,
) -> None:
    """ADR-1776 section 5: A's disk is full, so its run with a released item goes to B, an own device of the same
    organization, which asks the hub with its own signature and opens the item for the run's job. The counter-proof is a
    source of before the amendment of 2026-12-28, whose ticket names no items (`named` False): the hub refuses B as it
    refused every target before, and the command never starts."""
    a, b, writer = scene.short, scene.room, scene.desk.scene.writer
    own(scene, a, b)
    only_writer(scene)
    task, session = scene.task(state="working")
    scene.desk.online(a, QUOTA_TAKEN)
    item, _record = item_of(scene, task)
    op = operation(scene, session)
    vault = {
        "vault": [{"item": item, "name": "TOKEN"}],
        "vault_key": KEY.hex(),
        "vault_author": writer.identity.sig_public().hex(),
    }
    source = vault if named else {**vault, "names_no_items": True}
    outs = _play(
        scene,
        live,
        tmp_path,
        databases,
        [a, b],
        session=session,
        op=op,
        cpus=1,
        changes={a.id: source, b.id: vault},
    )
    result = outs[a.id]["result"]
    assert scene.desk.rows("SELECT target::text, state FROM hub.run_placement WHERE operation_id = %s", op) == [
        (b.id, "ended")
    ]
    assert outs[a.id]["started"] == 0
    asked = scene.desk.rows("SELECT device_id::text, result FROM hub.audit WHERE action = 'vault.use' ORDER BY seq")
    if named:
        assert (result["state"], result["reason"]) == ("passed", None)
        assert outs[b.id]["placed_items"] == [[{"name": "TOKEN", "value": CANARY, "as": "env"}]]
        assert asked == [(a.id, "ok"), (b.id, "ok")]  # A asks before the run is placed and opens nothing
    else:
        assert (result["state"], result["reason"]) == ("error", "vault_refused")
        assert outs[b.id]["started"] == 0
        assert asked == [(a.id, "ok")]
    # the value is in no result, no log line and no row of the run at the hub
    assert CANARY not in json.dumps([result, outs[a.id]["logs"], outs[b.id]["logs"]])
    for table in ("work_start", "run_placement", "audit", "operation"):
        assert CANARY not in str(scene.desk.rows(f"SELECT to_jsonb(t)::text FROM hub.{table} t"))
    timed = _timed(recorded)
    print("\n".join(f"E2E {name}: slowest {max(v) * 1000:.1f} ms of {len(v)}" for name, v in sorted(timed.items())))


def _until(what: str, true: Callable[[], object]) -> None:
    deadline = time.monotonic() + 60
    while not true():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


@pytest.mark.parametrize("first", ["job", "ask"])
@pytest.mark.parametrize("started", [False, True])
def test_switching_off_with_a_live_run_never_runs_its_command_twice(  # noqa: PLR0917 - the scene's fixtures
    hub: Any,
    live: LiveHub,
    scene: Moves,
    databases: list[str],
    recorded: list[tuple[str, str, str, float]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: bool,
    first: str,
) -> None:
    """The switch goes off while B holds the run of A's session: with its command running (`started`), or while B still
    waits for the workspace, which A cannot send because it does not know B's keys. The hub ends the attempt, B deletes
    its VM, in the second case once its wait for the workspace is over (`PAIR_SECONDS`, shortened here). A command that
    started is not run again (red before: A ran it a second time), one that did not runs on A; the session's next run
    is A's own.

    Two things can end the attempt (`agent_hub.runplace.jobs`): the hub's job (`first` is `job`), or A, whose next ask
    is refused, so it closes its ticket before the job looks (`ask`). A's ask waits at its gate (`hold`) until the test
    let the one or the other go first; the outcome of the run is the same."""
    a, b = scene.short, scene.room
    _, session = scene.task(state="working")
    scene.desk.online(a, QUOTA_TAKEN)
    op = operation(scene, session)

    def attempts() -> list[tuple[Any, ...]]:
        return scene.desk.rows("SELECT target::text, state, reason FROM hub.run_placement WHERE operation_id = %s", op)

    def switch_off(run: Path) -> None:
        state = "running" if started else "accepted"
        _until(f"the attempt is {state}", lambda: [found[1] for found in attempts()] == [state])
        if started:
            _until("B runs the command", (run / b.id / "started").exists)
        hold = run / a.id / "hold"
        hold.touch()
        _until("A's next ask waits", hold.with_name("held").exists)
        served = live.app.state.hub
        monkeypatch.setattr(live.app.state, "hub", replace(served, config=replace(served.config, features=OFF)))
        if first == "job":
            # a report of B may hold the ticket's row for a moment: the job leaves it to its next pass
            _until("the hub ends the attempt", lambda: jobs.switched_off(_context(scene, OFF)) > 0)
        hold.unlink()
        if first == "ask":
            _until("A ends the attempt", lambda: [found[1] for found in attempts()] == ["cancelled"])
            assert jobs.switched_off(_context(scene, OFF)) == 0

    source: dict[str, Any] = {"next_operation": str(uuid.uuid4())}
    target: dict[str, Any] = {"never_ends": True}
    if not started:
        source["peers"] = {}
        target["pair_seconds"] = 5
    outs = _play(
        scene,
        live,
        tmp_path,
        databases,
        [a, b],
        session=session,
        op=op,
        cpus=1,
        changes={a.id: source, b.id: target},
        meanwhile=switch_off,
    )
    assert attempts() == [(b.id, "cancelled", jobs.REASON if first == "job" else "operation_ended")]
    assert scene.desk.rows(
        "SELECT closed_at IS NOT NULL, target FROM hub.work_start WHERE session_id = %s AND kind = 'run'", session
    ) == [(True, None)]
    result = outs[a.id]["result"]
    if started:
        assert (result["state"], result["reason"], result["tail"]) == ("error", "vm_lost", MAY_HAVE_RUN)
        assert outs[a.id]["retried"] == []
    else:
        assert (result["state"], result["reason"]) == ("passed", None)
        assert outs[a.id]["retried"] == ["workvm_unavailable"]
    assert outs[a.id]["next"]["state"] == "passed"
    # one start of the run's command, on B or on A, and one of the next run's, on A
    assert (outs[a.id]["started"], outs[b.id]["started"]) == ((1, 1) if started else (2, 0))
    assert [vm[3] for vm in outs[b.id]["workvms"]] == ["deleted"]
    assert [vm[3] for vm in outs[a.id]["workvms"]] == ["deleted"] * outs[a.id]["started"]
    timed = _timed(recorded)
    print("\n".join(f"E2E {name}: slowest {max(v) * 1000:.1f} ms of {len(v)}" for name, v in sorted(timed.items())))
