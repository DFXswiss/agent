"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2 and 6) for task 01a298c9: a `metrics` item of `SAMPLES` work VM
samples of `SAMPLES` work VMs of one session, pushed with `POST /v1/device/outbox`, as a runner pushes them, against
`GROUPS` x `SAMPLES` work VMs with `HISTORY` stored samples each (the steady case: every work VM has a newest sample)
and against new work VM IDs (their first samples).

Every request is measured at the hub (`Timer` around the app's whole ASGI stack, ADR-1191 section 2), the first push of
each case apart; every statement the route ran is read from the hub's own figures (`agent_hub.http.timing.TIMINGS`,
per shape: count, total and slowest). All of it is printed (`pytest -s`). Held to the bound of 100 ms: every one of the
`2 x (CALLS + 2)` requests, first pushes included, and the slowest of every statement shape of the route; the hub's
statement budget also fails any statement over it (`tests/platform/hub/statement_budget.py`). The test makes no
assumption about the handler's statements beyond reading their figures, so the same file measures other versions of
the handler as well.
"""

from __future__ import annotations

import gc
import statistics

import pytest

from agent_hub.http import timing
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

SAMPLES, CALLS, HISTORY = 1_000, 10, 20
GROUPS = CALLS + 2
BOUND_SECONDS = 0.100
ROUTE = "POST /v1/device/outbox"
CHECK_TABLES = ("hub.vm ", "hub.session", "hub.pr_link", "hub.metric_sample", "unnest(")
"""What the shape text of an entity check names within its shown start (`timing.SQL_SHOWN` characters): the reads of
VMs, sessions and their pull-request links, and the newest sample of a work VM, one by one or set-based."""
SEED = """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, reachable, state, cpus)
SELECT 'workvm', 'wvm-e' || lpad(to_hex(g), 3, '0') || lpad(to_hex(v), 4, '0'),
  %(now)s - make_interval(secs => 15 * h), %(device)s, %(session)s, true, 'running', 4
FROM generate_series(0, %(groups)s - 1) g, generate_series(0, %(samples)s - 1) v, generate_series(1, %(history)s) h
"""


@pytest.fixture
def seeded(outbox: Outbox, migrated_db: HubDatabase) -> tuple[Outbox, str]:
    """`GROUPS` x `SAMPLES` work VMs of one session of the device with `HISTORY` samples each, quieted; the bulk insert
    is the test's own SQL, reported with the test (`tests/platform/hub/statement_budget.py`)."""
    _task, session = outbox.session()
    with statement_budget.fixture_setup("seeded"):
        with outbox.hub.pool.connection() as connection, connection.transaction():
            values = {"now": outbox.hub.clock(), "device": outbox.device.id, "session": session}
            connection.execute(SEED, {**values, "groups": GROUPS, "samples": SAMPLES, "history": HISTORY})
        quiet(migrated_db, "hub.metric_sample", "hub.session", "hub.pr_link")
    return outbox, session


def reset() -> None:
    """Start the hub's slowest figures anew (the textfile job's interval: `snapshot` with `interval`, then
    `written`); counts and totals keep running and are read as differences."""
    timing.TIMINGS.snapshot(interval=True)
    timing.TIMINGS.written()


def route_statements() -> dict[str, tuple[int, float, float]]:
    """Per statement shape of the route: count, total and slowest seconds (`reset` before)."""
    return {
        found.shape.text: (found.count, found.seconds, found.largest)
        for found in timing.TIMINGS.snapshot().statements
        if found.owner == ROUTE
    }


@pytest.mark.timing
def test_a_metrics_push_of_a_thousand_work_vms(seeded: tuple[Outbox, str], monkeypatch: pytest.MonkeyPatch) -> None:
    outbox, session = seeded
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    seq = 0

    def push(prefix: str, group: int, seconds: float) -> None:
        nonlocal seq
        seq += 1
        samples = [
            sample("workvm", f"wvm-{prefix}{group:03x}{index:04x}", outbox.now(seconds), session_id=session, cpus=4)
            for index in range(SAMPLES)
        ]
        assert outbox.statuses(item(seq, "metrics", {"samples": samples})) == [(seq, "ok", None)]

    lines: list[str] = []
    checks: dict[str, float] = {}
    requests: list[float] = []
    statements: dict[str, float] = {}
    for prefix, name in (("e", "work VMs with a stored newest sample"), ("f", "new work VMs")):
        timer.seen.clear()
        reset()
        push(prefix, 0, 0)  # the first (cold) push of its case, printed apart (ADR-1191 counts every request)
        first = timer.seen[0]
        push(prefix, 1, 0)
        requests.extend(timer.seen)
        gc.collect()
        timer.seen.clear()
        before = route_statements()
        reset()
        for group in range(2, GROUPS):
            push(prefix, group, 0)
        seen = list(timer.seen)
        requests.extend(seen)
        after = route_statements()
        for text, (_count, _total, largest) in [*before.items(), *after.items()]:
            statements[text] = max(statements.get(text, 0.0), largest)
        lines.append(
            f"{name}: first push {first * 1000:.1f} ms; {CALLS} pushes median {statistics.median(seen) * 1000:.1f} ms,"
            f" slowest {max(seen) * 1000:.1f} ms ({sum(one > BOUND_SECONDS for one in seen)} over 100 ms)"
        )
        for text, (counted, summed, largest) in sorted(after.items(), key=lambda pair: -pair[1][1]):
            count = counted - before.get(text, (0, 0.0, 0.0))[0]
            total = summed - before.get(text, (0, 0.0, 0.0))[1]
            if count:
                lines.append(
                    f"  {count / CALLS:.0f}x per push, {total / CALLS * 1000:.1f} ms per push, slowest"
                    f" {largest * 1000:.1f} ms: {text[:110]}"
                )
                if text.startswith("SELECT") and any(table in text for table in CHECK_TABLES):
                    checks[f"{name}: {text[:60]}"] = max(checks.get(f"{name}: {text[:60]}", 0.0), largest)
    shown = "\n".join(lines)
    print(f"metrics push at the hub ({GROUPS * SAMPLES} work VMs with {HISTORY} samples each):\n{shown}")
    job_summary(f"`outbox/test_metrics_push_timing.py`: {'; '.join(lines)}")
    assert checks, "the entity checks ran no statement"
    assert len(requests) == 2 * (CALLS + 2)
    over = [round(seconds * 1000, 1) for seconds in requests if seconds > BOUND_SECONDS]
    assert not over, f"requests over 100 ms: {over}"
    slow = {text: round(seconds * 1000, 1) for text, seconds in statements.items() if seconds > BOUND_SECONDS}
    assert not slow, f"statements over 100 ms: {slow}"
