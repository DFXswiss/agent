"""ML-20 (timing, ADR-1191 sections 2, 3 and 6, rule E-87, the owner's rule that every request and every statement
answers within the maximum): every request of the five routes of `agent_hub.ciplace` and every statement under them and
under the job `ciplace.place` answers within the maximum while another transaction holds the global audit lock
(`AUDIT_LOCK`) `HOLD_SECONDS` at a time, again and again - as every writer of the audit chain does, in production up
to 3.6 s (2026-12-18).

No route takes the placement lock (`store` "Time"): `place` only stores the request, `poll` reads, `report` and
`cancel` lock only their own row, and the routes' write log rows wait for their place in the chain instead of waiting
for the lock (`readwait.CI_PLACEMENT_ROUTES`, migration `20261222210500_audit_wait_ci_placement`). The job runs again
and again in a thread beside the requests and only tries the lock (`try_audit_lock`): a step that finds it held is
rolled back and tried again, so the job places the checks in the gaps between two holds, and none of its statements
waits.

Measured at the hub (`agent_hub.http.timing`), each route with its own figures and every statement of the routes and
of the job: `room`; `place` (new requests); `place` again with the same tickets; `poll` (until the job placed them);
`report` `running`, `ended` and `refused` (a refused check is placed anew by the job); `cancel` of placed checks and
of new requests; new requests the job cannot place within its bound (`store.UNPLACED_AFTER`, here zero), which its step
without the placement lock ends `gone` `unplaced` (Review 2 defect 1); and new requests while the switch
`ci_check_anywhere` is off for the job, which it ends `unplaced` at once (Review 2 defect 3). Afterwards, without a
holder, the read log's passes (`readwait.chain_all`) append every waiting row and the chain verifies. `under_the_lock`
takes the scene, so a measurement at production volume runs it on the estate of `test_routes_timing.py`
(docs/platform/hub-call-inventory.md M71); this test runs it on the small scene of `test_routes.py`. Synthetic data
only.

The hold and the gap are those of `tests/platform/hub/github/test_head_read_installation_lock_timing.py` (500 ms,
20 ms apart), so the routes are measured alike.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.ciplace import jobs, store
from agent_hub.features import CI_CHECK_ANYWHERE
from agent_hub.http import limits, maximum, timing
from agent_hub.scheduler import load
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.ciplace.test_routes import FULL, linked, scene
from tests.platform.hub.ciplace.test_routes_timing import FIGURES
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.test_head_read_installation_lock_timing import HOLD_SECONDS, Holder, _while_held
from tests.platform.hub.tasks.support import Desk

__all__ = ["scene"]

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request and every statement within the maximum, each single one."""
CALLS = 10
BASE = "/v1/device/ci-placements"
JOB = "job ciplace.place"
ORDER = "c2VhbGVkLW9yZGVy"
RESULT = "c2VhbGVkLXJlc3VsdA"
SETTLE_SECONDS = 60.0
"""How long the measurement waits at most for the job to decide the requests beside the holds."""
POLL_PAUSE_SECONDS = 0.05


@dataclass
class Background:
    """The job's rounds, again and again in a thread while the requests run (module docstring)."""

    context: Any
    done: threading.Event = field(default_factory=threading.Event)
    failures: list[BaseException] = field(default_factory=list)
    rounds: int = 0
    decided: int = 0

    def run(self) -> None:
        while not self.done.is_set():
            try:
                with timing.attributed("ciplace.place", "job"):
                    self.decided += jobs.run(self.context)
            except Exception as exc:  # reported by the measurement
                self.failures.append(exc)
                return
            self.rounds += 1


@dataclass
class Measured:
    """The figures of one measurement: lines to print, the number over the bound and the slowest, in ms."""

    lines: list[str] = field(default_factory=list)
    over: int = 0
    slowest: float = 0.0
    waited: int = 0


def _figures(found: timing.Timings, measured: Measured) -> None:
    """Every route of `BASE` and every statement under them and under the job, added to `measured`."""
    snapshot = found.snapshot()
    owners = {JOB}
    for route in sorted(snapshot.routes, key=lambda found: found.route):
        if route.method != "POST" or not route.route.startswith(BASE):
            continue
        owners.add(f"POST {route.route}")
        measured.lines.append(
            f"{route.route}: {route.count} requests, slowest {route.largest * 1000:.1f} ms,"
            f" {route.over} over the maximum"
        )
        measured.over += route.over
        measured.slowest = max(measured.slowest, route.largest * 1000)
    for statement in sorted(snapshot.statements, key=lambda found: -found.largest):
        if statement.owner in owners:
            measured.lines.append(
                f"{statement.owner} {statement.shape.text[:70]!r} x{statement.count},"
                f" slowest {statement.largest * 1000:.1f} ms, {statement.over} over"
            )
            measured.over += statement.over
            measured.slowest = max(measured.slowest, statement.largest * 1000)


def under_the_lock(  # noqa: PLR0915 - every path in turn, each sent into a hold
    desk: Desk,
    fleet: Any,
    database: HubDatabase,
    *,
    sessions: list[str],
    devices: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    first_ticket: int = 1,
) -> Measured:
    """The measurement of the module docstring on a scene whose caller (the scene's device) has no room and whose
    `devices` (by ID) have; `sessions` are linked sessions of the caller's workgroup. Each request is sent into a hold
    of the audit lock (`_while_held`)."""
    for key in list(limits.PER_MINUTE):
        monkeypatch.setitem(limits.PER_MINUTE, key, 100_000)
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    caller = fleet.client(desk.scene.device)
    tickets = iter(range(first_ticket, first_ticket + 10_000))
    measured = Measured()
    background = Background(desk.hub.app.state.hub)
    worker = threading.Thread(target=background.run, name="ciplace-job-background")
    holder = Holder(database, AUDIT_LOCK)
    with psycopg.connect(database.writer_url, autocommit=True) as probe, holder:

        def post(path: str, body: dict[str, Any], device: Any = None) -> dict[str, Any]:
            _while_held(probe)
            response = (caller if device is None else fleet.client(device)).post(BASE + path, json=body)
            assert response.status_code == 200, response.text
            return dict(response.json())

        def requested(count: int) -> list[str]:
            made = []
            for index in range(count):
                body = {
                    "session_id": sessions[index % len(sessions)],
                    "ticket": f"{next(tickets):032x}",
                    "cpus": 2,
                    "epoch": 1,
                    "order_sealed": ORDER,
                }
                answer = post("", body)
                assert answer["state"] == "requested", answer
                made.append(str(answer["id"]))
            return made

        def settled(ids: list[str], done: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
            until = time.monotonic() + SETTLE_SECONDS
            while True:
                answers = post("/poll", {"ids": ids})["placements"]
                if all(done(item) for item in answers):
                    return list(answers)
                if time.monotonic() > until:
                    break
                time.sleep(POLL_PAUSE_SECONDS)  # as a source polls: every few seconds, here faster
            raise AssertionError(
                f"the job did not decide the requests beside the holds: {answers}, {background.rounds} rounds,"
                f" failures {background.failures}"
            )

        worker.start()
        try:
            for index in range(CALLS):
                assert post("/room", {"session_id": sessions[index % len(sessions)], "cpus": 2}) == {"room": True}
            first = requested(CALLS)
            for index, ident in enumerate(first):  # the same tickets again: their rows, nothing written
                body = {
                    "session_id": sessions[index % len(sessions)],
                    "ticket": f"{first_ticket + index:032x}",
                    "cpus": 2,
                    "epoch": 1,
                    "order_sealed": ORDER,
                }
                assert post("", body)["id"] == ident
            placed = settled(first, lambda item: item["state"] == "placed")
            assert all(item["target_id"] in devices for item in placed)
            for item in placed:
                assert post("/report", {"id": item["id"], "state": "running"}, devices[item["target_id"]]) == {
                    "state": "running",
                    "cancel": None,
                    "claimed": True,
                }
            for item in placed:
                body = {"id": item["id"], "state": "ended", "result_sealed": RESULT}
                assert post("/report", body, devices[item["target_id"]])["state"] == "ended"
            # claimed checks whose results their targets cannot seal (Review 2 pass 2, defect 1): ended `gone`
            for item in settled(requested(CALLS), lambda item: item["state"] == "placed"):
                post("/report", {"id": item["id"], "state": "running"}, devices[item["target_id"]])
                answer = post("/report", {"id": item["id"], "state": "gone"}, devices[item["target_id"]])
                assert answer == {"state": "gone", "cancel": None, "claimed": False}
            second = settled(requested(CALLS), lambda item: item["state"] == "placed")
            refusing = {item["id"]: item["target_id"] for item in second}
            for item in second:
                answer = post("/report", {"id": item["id"], "state": "refused"}, devices[item["target_id"]])
                assert answer == {"state": "requested", "cancel": None, "claimed": False}
            again = settled(list(refusing), lambda item: item["state"] in ("placed", "gone"))
            assert all(item["target_id"] != refusing[item["id"]] for item in again if item["state"] == "placed")
            for item in again:
                post("/cancel", {"id": item["id"], "reason": "superseded"})
            for ident in requested(CALLS):
                answer = post("/cancel", {"id": ident, "reason": "closed"})
                assert (answer["state"], answer["reason"]) == ("ended", "cancelled"), answer
            # the hub's own bound (zero here): a request whose step finds the lock held is ended `unplaced` without it
            monkeypatch.setattr(store, "UNPLACED_AFTER", timedelta(0))
            bounded = settled(requested(CALLS), lambda item: item["state"] in ("placed", "gone"))
            assert all(item["reason"] == store.UNPLACED for item in bounded if item["state"] == "gone"), bounded
            for item in bounded:
                if item["state"] == "placed":
                    post("/cancel", {"id": item["id"], "reason": "superseded"})
            # the switch off for the job: every new request ends `unplaced` at once, none is placed
            context = background.context
            off = dataclasses.replace(context.config.features, on=context.config.features.on - {CI_CHECK_ANYWHERE})
            background.context = dataclasses.replace(context, config=dataclasses.replace(context.config, features=off))
            unplaced = settled(requested(CALLS), lambda item: item["state"] == "gone")
            assert all(item["reason"] == store.UNPLACED for item in unplaced), unplaced
        finally:
            background.done.set()
            worker.join(60)
        row = probe.execute(
            "SELECT count(*) FROM hub.audit_read_wait WHERE chained_seq IS NULL AND action = 'request.write'"
            " AND detail->>'route' LIKE '/v1/device/ci-placements%%'"
        ).fetchone()
    measured.waited = 0 if row is None else int(row[0])
    _figures(found, measured)
    measured.lines.append(f"write log rows of the routes that waited for their place: {measured.waited}")
    measured.lines.append(
        f"audit lock: {holder.holds} holds of {HOLD_SECONDS * 1000:.0f} ms; job: {background.rounds} rounds,"
        f" {background.decided} steps, {jobs.SKIPPED} skipped in this process"
    )
    assert not background.failures, background.failures
    return measured


def caught_up(desk: Desk, start: int) -> None:
    """Without a holder the read log's passes append every waiting row; nothing waits, and the chain verifies."""
    readwait.chain_all(desk.hub.pool)
    with desk.hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection, from_seq=start + 1).ok


@pytest.mark.timing
@pytest.mark.timeout(600)
@pytest.mark.parametrize("free", ["off", "on"])
def test_the_routes_and_the_job_wait_for_no_audit_lock_of_another_transaction(
    scene: Moves, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, free: str
) -> None:
    """Also with the switch `placement_free_figure` (ML-22) in both states: on, the candidates' statement of `room` and
    of the job's placing reads the stored free figure every device has here, and the order goes by it."""
    monkeypatch.setitem(load._bound, "placement_free_figure", free == "on")
    session = linked(scene)
    scene.desk.online(scene.short, FULL)
    extra = scene.device(ROOM)
    scene.desk.execute(
        "UPDATE hub.device SET features = array_append(array_remove(features, %s), %s)", store.FEATURE, store.FEATURE
    )
    scene.desk.execute(FIGURES)
    devices = {scene.room.id: scene.room, extra.id: extra}
    with scene.desk.hub.pool.connection() as connection:
        found = connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchone()
    start = 0 if found is None else int(found[0])
    measured = under_the_lock(
        scene.desk, scene.fleet, migrated_db, sessions=[session], devices=devices, monkeypatch=monkeypatch
    )
    print("\n".join(measured.lines))
    assert measured.over == 0, measured.lines
    assert measured.slowest <= BOUND * 1000, measured.lines
    # requests were sent into holds, so write log rows waited for their place instead of the requests waiting (the
    # read log's passes of the hub may append some of them in the gaps between two holds already)
    assert measured.waited >= 1, measured.lines
    caught_up(scene.desk, start)
