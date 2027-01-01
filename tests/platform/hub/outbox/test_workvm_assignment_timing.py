"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2 and 6) for FLEET-ASSIGNMENT: a `metrics` item of `SAMPLES` work
VM samples of `WORKVMS` work VMs (4 rounds of samples, as a runner sends them; WORKVM-CAP allows 256 work VMs a push),
each carrying its assignment (a third of them CI VMs with a check), pushed with `POST /v1/device/outbox` against
`OTHER_ASSIGNMENTS` rows of `hub.workvm_assignment`; every second push replaces the rows of the push before with a
changed assignment, so the upsert updates rows and its history trigger keeps their old values. Every request and the
new statement (the upsert of `handlers_metrics.ASSIGNMENT`) are measured at the hub (`Timer` around the app's whole
ASGI stack, ADR-1191 section 2), printed (`pytest -s`) and held to the maximum each, the first (cold) push of each kind
included; the same items without an assignment (the request from before) are held to it as well."""

from __future__ import annotations

import gc
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum
from agent_hub.outbox import handlers_metrics
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

SAMPLES, CALLS = 1_000, 10
WORKVMS = 250
"""The work VMs of one push: at most 256 (WORKVM-CAP), so a push's 1,000 samples are 4 rounds of 250 work VMs."""
OTHER_ASSIGNMENTS = 200_000
BOUND_SECONDS = maximum.of_seconds("POST /v1/device/outbox")
UUID = "(substr(md5({0}), 1, 12) || '7' || substr(md5({0}), 14, 3) || '8' || substr(md5({0}), 18, 15))::uuid"
SEED = f"""
INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, image, executing)
SELECT 'wvm-' || lpad(to_hex(v), 8, '0'), {UUID.format("'assigned-' || v")}, %(device)s, now() - interval '1 hour',
  'task', 'work-2026.12.20', false
FROM generate_series(1, %(count)s) v
"""


@pytest.fixture
def seeded(outbox: Outbox, migrated_db: HubDatabase) -> Outbox:
    """`OTHER_ASSIGNMENTS` rows of `hub.workvm_assignment`, quieted; its bulk insert is the test's own SQL, reported
    with the test (`tests/platform/hub/statement_budget.py`)."""
    with statement_budget.fixture_setup("seeded"):
        with outbox.hub.pool.connection() as connection, connection.transaction():
            connection.execute(SEED, {"device": outbox.device.id, "count": OTHER_ASSIGNMENTS})
        quiet(migrated_db, "hub.workvm_assignment", "hub.metric_sample", "hub.row_history")
    return outbox


def assignment(index: int, executing: bool) -> dict[str, Any]:
    if index % 3 == 2:
        check = {"check_id": f"ck-{index:012x}", "check": "light", "sha": f"{index:040x}"}
        return {"role": "ci", "executing": executing, "image": "work-2026.12.20", "ci": check}
    return {"role": "task" if index % 3 == 0 else "run", "executing": executing, "image": "work-2026.12.20"}


@pytest.mark.timing
def test_a_metrics_push_with_assignments_holds_the_bound(seeded: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    outbox = seeded
    _task, session = outbox.session()
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    upserts: list[float] = []
    execute = psycopg.Cursor.execute

    def measured(self: psycopg.Cursor[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        begun = time.perf_counter()
        try:
            return execute(self, query, *args, **kwargs)
        finally:
            if query == handlers_metrics.ASSIGNMENT:
                upserts.append(time.perf_counter() - begun)

    monkeypatch.setattr(psycopg.Cursor, "execute", measured)
    seq = 0

    def push(named: bool, round_: int) -> None:
        """One item of `WORKVMS` work VMs, `SAMPLES // WORKVMS` samples each; with assignments the VMs of a push pair
        are the same, the second one flips `executing`, so half of the pushes insert and half update (with history)."""
        nonlocal seq
        seq += 1
        vms = round_ // 2
        samples = [
            sample(
                "workvm",
                f"wvm-b{vms:03x}{index % WORKVMS:04x}",
                outbox.now(round_ * 10 - index // WORKVMS),
                session_id=session,
                cpus=4,
                **({"assignment": assignment(index % WORKVMS, round_ % 2 == 0)} if named else {}),
            )
            for index in range(SAMPLES)
        ]
        assert outbox.statuses(item(seq, "metrics", {"samples": samples})) == [(seq, "ok", None)]

    figures: dict[str, float] = {}
    every: list[float] = []
    for named, name, first in ((True, "with assignments", 0), (False, "without assignments", 100)):
        timer.seen.clear()
        push(named, first)  # the first (cold) push of its kind, printed apart (ADR-1191 counts every request)
        figures[f"POST /v1/device/outbox {SAMPLES} samples {name}, first push"] = timer.seen[0]
        every.extend(timer.seen)
        timer.seen.clear()
        push(named, first + 1)
        every.extend(timer.seen)
        gc.collect()
        timer.seen.clear()
        for round_ in range(CALLS):
            push(named, first + 2 + round_)
        figures[f"POST /v1/device/outbox {SAMPLES} samples {name}"] = max(timer.seen)
        every.extend(timer.seen)
    figures["upsert into hub.workvm_assignment"] = max(upserts)
    shown = "; ".join(f"{name}: slowest {seconds * 1000:.1f} ms" for name, seconds in figures.items())
    print(f"FLEET-ASSIGNMENT at the hub (workvm_assignment {OTHER_ASSIGNMENTS}, {WORKVMS} work VMs a push): {shown}")
    job_summary(f"`outbox/test_workvm_assignment_timing.py`: {shown}")
    assert figures["upsert into hub.workvm_assignment"] < BOUND_SECONDS, figures
    # ADR-1191 section 1: every single request within the bound, the first push of each kind included
    assert sum(seconds > BOUND_SECONDS for seconds in every) == 0, figures
    assert outbox.desk.rows("SELECT count(*) FROM hub.workvm_assignment")[0][0] > OTHER_ASSIGNMENTS
