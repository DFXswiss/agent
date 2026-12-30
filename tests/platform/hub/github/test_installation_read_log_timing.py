"""U-HUB-github-read-log (timing, ADR-1191 sections 2, 3 and 6): `PUT /v1/github-identities/{id}/installation`, a
write that takes the global audit lock (`append_audit`, the statement `42389f250fe9` of the hub's figures), answers
every single call within the maximum while the read log's sweeper appends its waiting first rows and its `audit.repeat`
rows beside it, and every statement of the route stays within the maximum.

In production on 2026-12-19 two calls of this route waited 964.4 ms and 358.7 ms in that lock statement; which
transaction held the lock then is not known, and this test does not claim it. It holds the read log, one of the
lock's holders, to the bound beside this caller: synthetic data only, at the volume of
`tests/platform/hub/audit/test_readwait_timing.py` (a chain of 2 million rows, 2 million chained waiting rows), with
rounds of `WINDOWS` windows with a repeat and `WINDOWS` waiting first rows (`test_read_log_audit_lock_timing.py`).
Each call is measured at the hub (`agent_hub.http.timing`, ADR-1191 section 2) and at the client; every figure is
printed before it is checked, so a run of the code before the repair shows its figures too."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from agent_hub.audit import readwait
from agent_hub.http import limits, timing
from agent_hub.http.readlog import ReadLog
from tests.platform.hub import statement_budget
from tests.platform.hub.audit.test_readwait_timing import SEEDED, _seed
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.support import Studio
from tests.platform.hub.github.test_installation_timing import _record
from tests.platform.hub.pulls.routes.test_read_log_audit_lock_timing import (
    BOUND,
    WINDOWS,
    _head,
    _read_log_statements,
    _repeats,
    _verified,
    _waiting_rows,
    _windows,
)
from tests.platform.hub.quiet import quiet

ROUTE = "/v1/github-identities/{id}/installation"
CALLS = 100
"""Calls at least."""
ROUNDS = 3
"""Sweep rounds the calls go on beside at least."""
MAX_CALLS = 3000
CHOICES = ({"installation_id": 4242, "account_id": 1001}, {"installation_id": 5353, "account_id": 2002})
"""Two choices in turn: every call changes the choice, so it takes the audit lock and appends its row."""


@pytest.fixture
def seeded(studio: Studio, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> tuple[Studio, str]:
    """The record with its App and the volume of the module docstring, seeded as marked fixture setup; the rate
    limits lifted (the test measures the route, not the limits of one client)."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    record = _record(studio)
    with statement_budget.fixture_setup("seeded"):
        _seed(studio.hub.pool)
    quiet(migrated_db, *SEEDED)
    return studio, record


def _drained(log: ReadLog, pool: Any) -> None:
    """The stop's final flush, then a pass for what a sweep stored to wait while a write held the lock."""
    log.flush(final=True)
    readwait.chain_all(pool)


@pytest.mark.timing
def test_the_installation_write_answers_within_the_maximum_beside_the_read_log_sweep(
    seeded: tuple[Studio, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    studio, record = seeded
    hub, admin = studio.hub, studio.scene.admin.browser
    pool = hub.pool
    measured = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", measured)
    log = ReadLog(pool)
    start = _head(pool)
    done = threading.Event()
    rounds = [0]
    failures: list[Exception] = []

    def sweeper() -> None:
        with timing.attributed("read_log", "task"):
            while not done.is_set():
                rounds[0] += 1
                try:
                    _windows(log, rounds[0])
                    _waiting_rows(pool, WINDOWS)
                    log.flush()  # every window ends: `WINDOWS` repeat rows, and the waiting rows are chained
                except Exception as exc:  # reported below
                    failures.append(exc)
                    return

    clients: list[float] = []
    thread = threading.Thread(target=sweeper, name="read-log-sweeper")
    thread.start()
    try:
        while len(clients) < CALLS or (rounds[0] < ROUNDS and len(clients) < MAX_CALLS and not failures):
            hub.clock.advance(1)
            started = time.perf_counter()
            response = admin.put(f"/v1/github-identities/{record}/installation", json=CHOICES[len(clients) % 2])
            clients.append(time.perf_counter() - started)
            assert response.status_code == 200, response.text
    finally:
        done.set()
        thread.join(120)
    assert not failures, failures
    _drained(log, pool)
    snapshot = measured.snapshot()
    [route] = [item for item in snapshot.routes if item.route == ROUTE and item.method == "PUT"]
    own = [
        (item.shape.text[:60], item.count, item.over, item.largest * 1000)
        for item in snapshot.statements
        if "installation" in item.owner
    ]
    sweep = _read_log_statements(measured)
    lines = [
        f"{len(clients)} PUT {ROUTE} beside {rounds[0]} sweep rounds of {WINDOWS} repeat and {WINDOWS} waiting rows:"
        f" hub slowest {route.largest * 1000:.1f} ms, {route.over} over the maximum; client slowest"
        f" {max(clients) * 1000:.1f} ms, {sum(value > BOUND for value in clients)} over the maximum",
        *(f"route statement {text!r} x{count}, {over} over, slowest {ms:.1f} ms" for text, count, over, ms in own),
        *(f"read log statement {text!r} x{count}, {over} over, slowest {ms:.1f} ms" for text, count, over, ms in sweep),
    ]
    print("\n".join(lines))
    assert _repeats(pool, start) == WINDOWS * rounds[0]
    _verified(pool, start)  # no row waits any more, and the chain after `start` verifies
    assert own, [item.owner for item in snapshot.statements]
    assert route.count == len(clients), lines
    assert route.over == 0, lines
    assert all(value <= BOUND for value in clients), lines
    assert all(over == 0 for _text, _count, over, _ms in own + sweep), lines
    assert rounds[0] >= ROUNDS, "the sweep did not compete with the writes long enough"
