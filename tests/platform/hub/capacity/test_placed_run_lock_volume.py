"""U-HUB-capacity (timing, ADR-1191 section 6; V23 and V66 of docs/platform/hub-call-inventory/): the calls of a placed
test run that judge nothing, measured at a volume like production's while another transaction holds the global audit
lock and each of them writes the first write log row of its key.

The volume is the fixture `estate` of `test_run_placement_timing.py`. Before each measured request the open windows of
the three routes end (`_first_rows`), and the lock is held until the request is answered: a request that waited for it
would never be answered. The placing polls between them run without a held lock and are not measured here.

The test asserts what the calls answer and store, and no time (ADR-3753): it hands the slowest request (at the hub,
`HubTime`) and the slowest statement of each path to `measured`, for the row `WORK run_placements.beside_audit_lock`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.http import timing
from tests.platform.hub.capacity.test_run_placement_timing import _PLATFORM, CANCEL, PATH, REPORT, TRIES, estate
from tests.platform.hub.capacity.test_work_start_timing import ROOMY
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measured import measured
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

__all__ = ["estate"]

ROUTES = (PATH, REPORT, CANCEL)
ANSWER_S = 20
"""How long the lock is held at most for a request that is not answered: the test then fails instead of hanging."""


def _first_rows(read_log: Any) -> None:
    """End the open windows of the three routes, so the next request writes the first row of its key."""
    with read_log._lock:
        for key, window in list(read_log._open.items()):
            if window.first.detail.get("route") in ROUTES:
                read_log._end(key, window)


def _stored(desk: Desk) -> int:
    """The first rows of the three routes ever stored to wait for their place (never deleted)."""
    ((found,),) = desk.rows(
        "SELECT count(*) FROM hub.audit_read_wait WHERE action IN ('request.write', 'request.refused')"
        " AND detail->>'method' = 'POST' AND detail->>'route' = ANY(%s)",
        list(ROUTES),
    )
    return int(found)


def _targets(world: World, desk: Desk) -> dict[str, Any]:
    """The only two devices that take runs from now on, by ID: a target signs its reports, and the copies of the estate
    hold no keys of the test."""
    reporter = world.device()
    world.join(desk.scene.draft, reporter, wgs={desk.wg: "device"})
    devices = {reporter.id: reporter, desk.scene.device.id: desk.scene.device}
    desk.online(reporter, ROOMY)
    desk.execute(_PLATFORM + " WHERE id = %s", reporter.id)
    desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'run.placed') WHERE id <> ALL(%s::uuid[])",
        list(devices),
    )
    return devices


def _statements(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, str, str]]:
    """Every statement from now on as the hub's own measurement takes it: its seconds, its owner and its text."""
    found: list[tuple[float, str, str]] = []
    kept = timing.TIMINGS.statement

    def statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
        found.append((seconds, owner, shape.text))
        kept(owner, shape, seconds, *limit)

    monkeypatch.setattr(timing.TIMINGS, "statement", statement)
    return found


def _ticket(session: str, operation: str, number: int) -> dict[str, Any]:
    return {
        "session_id": session,
        "ticket": f"{number:016x}",
        "cpus": 2,
        "kind": "run",
        "action": "poll",
        "operation_id": operation,
        "declared": None,
    }


def _figures(requests: dict[str, list[float]], slowest: dict[str, tuple[float, str, str]]) -> None:
    """Print every call of each path, and hand its slowest request and slowest statement to the list."""
    for name, found in requests.items():
        median = sorted(found)[len(found) // 2]
        print(f"{name}: median {median * 1000:.1f} ms, every call ms {[round(value * 1000, 1) for value in found]}")
        measured("run_placements.beside_audit_lock", max(found), name)
        seconds, _owner, text = slowest[name]
        measured("run_placements.beside_audit_lock", seconds, f"slowest statement of {name}: {text}")


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_no_call_of_a_placed_run_waits_for_the_audit_lock_at_production_volume(
    world: World,
    fleet: Fleet,
    estate: tuple[Desk, list[str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk, mains, operations = estate
    hub, devices = desk.hub, _targets(world, desk)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    statements = _statements(monkeypatch)
    source = fleet.client(desk.scene.device)
    requests: dict[str, list[float]] = {}
    slowest: dict[str, tuple[float, str, str]] = {}

    def placed(body: dict[str, Any]) -> dict[str, Any]:
        """The attempt of a new ticket, placed without a held lock."""
        hub.clock.advance(4)
        for device in devices.values():
            desk.online(device, ROOMY)
        response = source.post(PATH, json=body)
        assert response.status_code == 200, response.text
        answer = dict(response.json())
        assert answer["state"] == "placed", answer
        return answer

    def held(name: str, client: Any, path: str, body: dict[str, Any], status: int = 200) -> str | None:
        """One request answered while another transaction holds the audit lock; the state it answers."""
        _first_rows(hub.app.state.hub.read_log)
        rows, before = _stored(desk), len(hub_time.seconds)
        statements.clear()
        with (
            ThreadPoolExecutor(max_workers=1) as worker,
            hub.pool.connection() as writer,
            writer.transaction(),
        ):
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            answer = worker.submit(client.post, path, json=body).result(timeout=ANSWER_S)
        assert answer.status_code == status, (name, answer.text)
        assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        own = max(found for found in list(statements) if found[1].startswith(f"POST {path}"))
        assert _stored(desk) == rows + 1, name  # its first row, stored to wait for its place
        requests.setdefault(name, []).append(hub_time.seconds[-1])
        slowest[name] = max(slowest.get(name, own), own)
        state = answer.json().get("state")
        return None if state is None else str(state)

    for index in range(TRIES):
        run = _ticket(mains[index], operations[mains[index]], 1000 + index)
        answer = placed(run)
        target = fleet.client(devices[answer["device_id"]])
        report = {"placement_id": answer["placement_id"], "event": "alive"}
        assert held("poll of a live attempt", source, PATH, run) == "placed"
        assert held("report accepted", target, REPORT, {**report, "event": "accepted"}) == "accepted"
        assert held("report alive", target, REPORT, report) == "accepted"
        held("report refused as invalid", target, REPORT, {**report, "event": "ended"}, 400)  # it names no outcome
        started = {**report, "event": "started", "token": "c" * 32}
        assert held("report started", target, REPORT, started) == "running"
        assert held("report ended", target, REPORT, {**report, "event": "ended", "outcome": "passed"}) == "ended"
        other = mains[TRIES + index]
        answer = placed(_ticket(other, operations[other], 2000 + index))
        cancel = {"placement_id": answer["placement_id"], "reason": "operation_ended"}
        assert held("cancel", source, CANCEL, cancel) == "cancelled"
    _figures(requests, slowest)
