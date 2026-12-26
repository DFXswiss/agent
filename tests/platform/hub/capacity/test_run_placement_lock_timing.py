"""U-HUB-capacity (timing, ADR-1191 sections 2 and 6; V23 and V66 of docs/platform/hub-call-inventory/): the calls of a
placed test run that judge nothing answer within 100 ms while another transaction holds the global audit lock, also
when each of them writes the first write log row of its key.

The write log (`agent_hub.http.readlog`, a window of 300 s per key) writes one row for the first request of a key and
counts the repeats, so in production the first report, cancel and poll of a device in every window wrote a row. It
waited for the global audit lock before the answer left, behind every writer of the chain; since migration
`20261226103900_audit_wait_work_start` it is stored to wait for its place (`agent_hub.audit.readwait.ROUTES`).

A writer holds the lock `HOLD_S` at a time; each request is sent while it is held and timed at the hub (`HubTime`),
`TRIES` per path, on the small scene of `test_run_placement.py`. Before each request the open windows of the three
routes end (`_first_rows`), so every measured request writes the first row of its key. The placing polls between them
run without a held lock and are not measured: a judgement takes the lock (V23).
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import CANCEL, REPORT, _target_of, operation, poll, run, scene
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

__all__ = ["scene"]

pytestmark = [pytest.mark.timing]
HOLD_S = 0.3
"""How long the writer holds the audit lock per request."""
TRIES = 10
BOUND = 0.1
MEASURED = (PATH, REPORT, CANCEL)


def _first_rows(read_log: Any) -> None:
    """End the open windows of the three routes, so the next request writes the first row of its key."""
    with read_log._lock:
        for key, window in list(read_log._open.items()):
            if window.first.detail.get("route") in MEASURED:
                read_log._end(key, window)


def _stored(moves: Moves) -> int:
    """The write log rows of the three routes ever stored to wait for their place (never deleted)."""
    ((found,),) = moves.desk.rows(
        "SELECT count(*) FROM hub.audit_read_wait WHERE detail->>'method' = 'POST' AND detail->>'route' = ANY(%s)",
        list(MEASURED),
    )
    return int(found)


def test_no_call_of_a_placed_run_waits_for_the_audit_lock_with_the_first_row_of_its_key(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = scene.desk.hub
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    figures: dict[str, list[float]] = {}
    stored: dict[str, int] = {}
    source = scene.fleet.client(scene.short)
    _, session = scene.task(state="working")

    def held(name: str, client: Any, path: str, body: dict[str, Any], *, status: int = 200) -> dict[str, Any]:
        """One request sent while a writer holds the audit lock `HOLD_S`, writing the first row of its key, which is
        stored to wait for its place. Counted per request: an unmeasured poll beside a pass of the sweeper may store
        its row as well."""
        _first_rows(hub.app.state.hub.read_log)
        before, rows = len(hub_time.seconds), _stored(scene)
        with ThreadPoolExecutor(max_workers=1) as worker, hub.pool.connection() as writer:
            with writer.transaction():
                writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                started = time.monotonic()
                sent = worker.submit(client.post, path, json=body)
                time.sleep(max(HOLD_S - (time.monotonic() - started), 0))
            answer = sent.result(timeout=20)
        assert answer.status_code == status, (name, answer.text)
        assert len(hub_time.seconds) == before + 1
        stored[name] = stored.get(name, 0) + _stored(scene) - rows
        figures.setdefault(name, []).append(hub_time.seconds[-1])
        return dict(answer.json())

    def placement(ticket: int) -> tuple[str, dict[str, Any], Any]:
        """A run of the session placed without a held lock: its operation, its attempt's answer and its target."""
        op = operation(scene, session)
        answer = poll(scene, session, op, ticket).json()
        assert answer["state"] == "placed", answer
        return op, answer, scene.fleet.client(_target_of(scene, answer))

    for index in range(TRIES):
        op, answer, target = placement(2 * index + 1)
        pid = answer["placement_id"]
        report = {"placement_id": pid, "event": "alive"}
        assert held("poll, live attempt", source, PATH, run(session, op, 2 * index + 1))["state"] == "placed"
        assert held("report accepted", target, REPORT, {**report, "event": "accepted"})["state"] == "accepted"
        assert held("report alive", target, REPORT, report)["state"] == "accepted"
        held("report refused as invalid", target, REPORT, {**report, "event": "ended"}, status=400)  # no outcome
        started = {**report, "event": "started", "token": "c" * 32}
        assert held("report started", target, REPORT, started)["state"] == "running"
        ended = {**report, "event": "ended", "outcome": "passed"}
        assert held("report ended", target, REPORT, ended)["state"] == "ended"
        _op, answer, _target = placement(2 * index + 2)
        cancel = {"placement_id": answer["placement_id"], "reason": "operation_ended"}
        assert held("cancel", source, CANCEL, cancel)["state"] == "cancelled"
    for name, found in figures.items():
        print(
            f"PLACED RUN under a held audit lock, first write log row, {name}: slowest {max(found) * 1000:.1f} ms at"
            f" the hub, every call ms {[round(value * 1000, 1) for value in found]}"
        )
    assert all(len(found) == TRIES and max(found) < BOUND for found in figures.values()), figures
    assert stored == dict.fromkeys(figures, TRIES)  # each of them stored its row instead of waiting for the lock
    readwait.chain_all(hub.pool)
    with hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection).ok
