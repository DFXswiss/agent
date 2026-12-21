"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2 and 6) for FLEET-ASSIGNMENT: a `metrics` item of `SAMPLES` work
VM samples, each carrying its assignment (a third of them CI VMs with a check), pushed with `POST /v1/device/outbox`
against `OTHER_ASSIGNMENTS` rows of `hub.workvm_assignment`; every second round replaces the rows of the round before
with a changed assignment, so the upsert updates rows and its history trigger keeps their old values. The whole request
and the new statement (the upsert of `handlers_metrics.ASSIGNMENT`) are measured at the hub, the slowest of `CALLS`
pushes each (`Timer` around the app's whole ASGI stack, ADR-1191 section 2), and printed (`pytest -s`). This route is
open in ADR-1191 section 5 for the size of its body; held to the bound here is what this change adds, the upsert. The
whole request is printed for the record beside the same item without an assignment (the request from before)."""

from __future__ import annotations

import gc
import time
from typing import Any

import psycopg
import pytest

from agent_hub.outbox import handlers_metrics
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

SAMPLES, CALLS = 1_000, 10
OTHER_ASSIGNMENTS = 200_000
BOUND_SECONDS = 0.100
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
    executemany = psycopg.Cursor.executemany

    def measured(self: psycopg.Cursor[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        begun = time.perf_counter()
        try:
            return executemany(self, query, *args, **kwargs)
        finally:
            if query == handlers_metrics.ASSIGNMENT:
                upserts.append(time.perf_counter() - begun)

    monkeypatch.setattr(psycopg.Cursor, "executemany", measured)
    seq = 0

    def push(named: bool, round_: int) -> None:
        """One item; with assignments the VMs of a round pair are the same, the second one flips `executing`, so half
        of the rounds insert and half update (with history)."""
        nonlocal seq
        seq += 1
        vms = round_ // 2
        samples = [
            sample(
                "workvm",
                f"wvm-b{vms:03x}{index:04x}",
                outbox.now(round_),
                session_id=session,
                cpus=4,
                **({"assignment": assignment(index, round_ % 2 == 0)} if named else {}),
            )
            for index in range(SAMPLES)
        ]
        assert outbox.statuses(item(seq, "metrics", {"samples": samples})) == [(seq, "ok", None)]

    figures: dict[str, float] = {}
    for named, name, first in ((True, "with assignments", 0), (False, "without assignments (for the record)", 100)):
        timer.seen.clear()
        push(named, first)  # the first (cold) push of its kind, printed apart (ADR-1191 counts every request)
        figures[f"POST /v1/device/outbox {SAMPLES} samples {name}, first push"] = timer.seen[0]
        push(named, first + 1)
        gc.collect()
        timer.seen.clear()
        for round_ in range(CALLS):
            push(named, first + 2 + round_)
        figures[f"POST /v1/device/outbox {SAMPLES} samples {name}"] = max(timer.seen)
    figures["upsert into hub.workvm_assignment"] = max(upserts)
    shown = "; ".join(f"{name}: slowest {seconds * 1000:.1f} ms" for name, seconds in figures.items())
    print(f"FLEET-ASSIGNMENT at the hub (workvm_assignment {OTHER_ASSIGNMENTS}): {shown}")
    job_summary(f"`outbox/test_workvm_assignment_timing.py`: {shown}")
    assert figures["upsert into hub.workvm_assignment"] < BOUND_SECONDS, figures
    assert outbox.desk.rows("SELECT count(*) FROM hub.workvm_assignment")[0][0] > OTHER_ASSIGNMENTS
