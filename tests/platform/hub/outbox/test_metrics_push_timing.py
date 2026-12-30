"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2 and 6) for task 01a298c9: a `metrics` item of `SAMPLES` work VM
samples of `WORKVMS` work VMs of one session (4 rounds; WORKVM-CAP allows 256), pushed with `POST /v1/device/outbox`,
as a runner pushes them, against `GROUPS` x `WORKVMS` work VMs with `HISTORY` stored samples each (the steady case:
every work VM has a newest sample), against new work VM IDs (their first samples), and against work VMs whose
samples are gone but whose newest row is another device's (every sample a claim compared against that row,
`handlers_metrics.LATEST`).

Every request is measured at the hub (`Timer` around the app's whole ASGI stack, ADR-1191 section 2), the first push of
each case apart; every statement the route ran is read from the hub's own figures (`agent_hub.http.timing.TIMINGS`,
per shape: count, total and slowest). All of it is printed (`pytest -s`). Held to the maximum: every one of the
`3 x (CALLS + 2)` requests, first pushes included, and the slowest of every statement shape of the route; the hub's
statement budget also fails any statement over it (`tests/platform/hub/statement_budget.py`). The test makes no
assumption about the handler's statements beyond reading their figures, so the same file measures other versions of
the handler as well.
"""

from __future__ import annotations

import gc
import statistics

import pytest

from agent_hub.http import maximum, timing
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

SAMPLES, CALLS, HISTORY = 1_000, 10, 20
WORKVMS = 250
"""The work VMs of one push: at most 256 (WORKVM-CAP), so a push's 1,000 samples are 4 rounds of 250 work VMs."""
GROUPS = CALLS + 2
BOUND_SECONDS = maximum.of_seconds("POST /v1/device/outbox")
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
DISK = {
    "disk_used_bytes": None,
    "disk_host_probe": "no_permission",
    "disk_guest_probe": "ok",
    "guest_root_total_bytes": 10 * 2**30,
    "guest_root_used_bytes": 3 * 2**30,
    "guest_root_avail_bytes": 7 * 2**30,
    "guest_root_inodes_free": 600_000,
    "guest_task_total_bytes": 40 * 2**30,
    "guest_task_used_bytes": 2**30,
    "guest_task_avail_bytes": 39 * 2**30,
    "guest_task_inodes_free": 2_600_000,
}
"""The disk reads every work VM sample of a runner since #1865 carries (DISK-SERIES): the guest's root and task volume
read, the host's figure the gap of a VM in a slot account's home."""
SEED_PRUNED = """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
SELECT 'workvm', 'wvm-c' || lpad(to_hex(g), 3, '0') || lpad(to_hex(v), 4, '0'), %(now)s - interval '1 day', %(device)s,
  %(session)s, 'deleted'
FROM generate_series(0, %(groups)s - 1) g, generate_series(0, %(samples)s - 1) v
"""
"""Work VMs whose raw samples are gone (kept 7 h) and whose newest row, kept for ever, is another device's: every one
is a fresh work VM whose claim compares against that row (`handlers_metrics.LATEST`)."""


@pytest.fixture
def seeded(outbox: Outbox, migrated_db: HubDatabase) -> tuple[Outbox, str]:
    """`GROUPS` x `WORKVMS` work VMs of one session of the device with `HISTORY` samples each, and as many of another
    device with only a day-old newest row, quieted; the bulk inserts are the test's own SQL, reported with the test
    (`tests/platform/hub/statement_budget.py`)."""
    _task, session = outbox.session()
    _task, foreign = outbox.session(outbox.scene.other_device)
    with statement_budget.fixture_setup("seeded"):
        with outbox.hub.pool.connection() as connection, connection.transaction():
            values = {"now": outbox.hub.clock(), "device": outbox.device.id, "session": session}
            connection.execute(SEED, {**values, "groups": GROUPS, "samples": WORKVMS, "history": HISTORY})
            pruned = {"now": outbox.hub.clock(), "device": outbox.scene.other_device.id, "session": foreign}
            connection.execute(SEED_PRUNED, {**pruned, "groups": GROUPS, "samples": WORKVMS})
        quiet(migrated_db, "hub.metric_sample", "hub.metric_latest", "hub.session", "hub.pr_link")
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
def test_a_metrics_push_of_a_thousand_samples(seeded: tuple[Outbox, str], monkeypatch: pytest.MonkeyPatch) -> None:
    outbox, session = seeded
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    seq = 0

    def push(prefix: str, group: int, seconds: float) -> None:
        nonlocal seq
        seq += 1
        samples = [
            sample(
                "workvm",
                f"wvm-{prefix}{group:03x}{index % WORKVMS:04x}",
                outbox.now(seconds - index // WORKVMS),
                session_id=session,
                cpus=4,
                **DISK,
            )
            for index in range(SAMPLES)
        ]
        assert outbox.statuses(item(seq, "metrics", {"samples": samples})) == [(seq, "ok", None)]

    lines: list[str] = []
    checks: dict[str, float] = {}
    requests: list[float] = []
    statements: dict[str, float] = {}
    cases = (
        ("e", "work VMs with a stored newest sample"),
        ("f", "new work VMs"),
        ("c", "work VMs with only another device's day-old newest row"),
    )
    for prefix, name in cases:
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
            f" slowest {max(seen) * 1000:.1f} ms ({sum(one > BOUND_SECONDS for one in seen)} over the maximum)"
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
    print(f"metrics push at the hub ({GROUPS * WORKVMS} work VMs with {HISTORY} samples each):\n{shown}")
    job_summary(f"`outbox/test_metrics_push_timing.py`: {'; '.join(lines)}")
    assert checks, "the entity checks ran no statement"
    assert len(requests) == len(cases) * (CALLS + 2)
    taken = outbox.desk.rows(
        "SELECT count(*) FROM hub.metric_latest WHERE entity_id LIKE 'wvm-c%%' AND device_id = %s", outbox.device.id
    )
    assert taken == [(GROUPS * WORKVMS,)]  # every claim against a day-old row held
    over = [round(seconds * 1000, 1) for seconds in requests if seconds > BOUND_SECONDS]
    assert not over, f"requests over the maximum: {over}"
    slow = {text: round(seconds * 1000, 1) for text, seconds in statements.items() if seconds > BOUND_SECONDS}
    assert not slow, f"statements over the maximum: {slow}"
