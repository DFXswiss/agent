"""U-HUB-capacity (ADR-1191 section 6; V23 and V66 of docs/platform/hub-call-inventory/): the calls of a placed test
run that judge nothing never wait for the global audit lock another transaction holds, also when each of them writes
the first write log row of its key.

The write log (`agent_hub.http.readlog`, a window of 300 s per key) writes one row for the first request of a key and
counts the repeats, so in production the first report, cancel and poll of a device in every window wrote a row. It
waited for the global audit lock before the answer left, behind every writer of the chain; since migration
`20261226103900_audit_wait_work_start` it is stored to wait for its place (`agent_hub.audit.readwait.ROUTES`).

A writer holds the lock until the request's answer is read, on the small scene of `test_run_placement.py`: no clock, a
request that waited for the lock would not answer. Before each request the open windows of the three routes end
(`_first_rows`), so every one of them writes the first row of its key. The placing polls between them run without a
held lock: a judgement takes a lock (V23).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import CANCEL, REPORT, _target_of, operation, poll, run, scene
from tests.platform.hub.capacity.test_work_start import PATH

__all__ = ["scene"]

ANSWERED_S = 20
"""Ends the test when a request waits for the lock the test holds: no bound of the request's time."""
ROUNDS = 2
"""Two runs from the placement to the end and two cancelled ones: the second round repeats the keys of the first."""
ROUTES = (PATH, REPORT, CANCEL)


def _first_rows(read_log: Any) -> None:
    """End the open windows of the three routes, so the next request writes the first row of its key."""
    with read_log._lock:
        for key, window in list(read_log._open.items()):
            if window.first.detail.get("route") in ROUTES:
                read_log._end(key, window)


def _stored(moves: Moves) -> int:
    """The write log rows of the three routes ever stored to wait for their place (never deleted)."""
    ((found,),) = moves.desk.rows(
        "SELECT count(*) FROM hub.audit_read_wait WHERE detail->>'method' = 'POST' AND detail->>'route' = ANY(%s)",
        list(ROUTES),
    )
    return int(found)


class Answered:
    """The HTTP requests the hub answered to the last byte, counted around its whole application."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.count = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def counted(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.count += 1

        await self.app(scope, receive, counted)


def test_no_call_of_a_placed_run_waits_for_the_audit_lock_with_the_first_row_of_its_key(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = scene.desk.hub
    stack = hub.app.middleware_stack
    assert stack is not None
    answered = Answered(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", answered)
    stored: dict[str, list[int]] = {}
    source = scene.fleet.client(scene.short)
    _, session = scene.task(state="working")

    def held(name: str, client: Any, path: str, body: dict[str, Any], *, status: int = 200) -> dict[str, Any]:
        """Exactly one request answered while a writer holds the audit lock, writing the first row of its key, which is
        stored to wait for its place. The rows are counted per request: a placing poll beside a pass of the sweeper may
        store its row as well."""
        _first_rows(hub.app.state.hub.read_log)
        with ThreadPoolExecutor(max_workers=1) as worker, hub.pool.connection() as writer, writer.transaction():
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            before, rows = answered.count, _stored(scene)
            answer = worker.submit(client.post, path, json=body).result(timeout=ANSWERED_S)
            stored.setdefault(name, []).append(_stored(scene) - rows)
        assert answer.status_code == status, (name, answer.text)
        assert answered.count == before + 1, name
        return dict(answer.json())

    def placement(ticket: int) -> tuple[str, dict[str, Any], Any]:
        """A run of the session placed without a held lock: its operation, its attempt's answer and its target."""
        op = operation(scene, session)
        answer = poll(scene, session, op, ticket).json()
        assert answer["state"] == "placed", answer
        return op, answer, scene.fleet.client(_target_of(scene, answer))

    for index in range(ROUNDS):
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
    assert len(stored) == 7
    # each of them stored its one row instead of waiting for the lock
    assert stored == dict.fromkeys(stored, [1] * ROUNDS)
    hub.flush_read_log()  # after a pass of the sweeper that may run now, which holds the audit lock
    with hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection).ok
