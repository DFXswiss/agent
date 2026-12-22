"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2 and 6) for ADR-1836: a `metrics` item of `SAMPLES` work VM
samples, each naming its purpose, pushed with `POST /v1/device/outbox` against `OTHER_TEST_VMS` rows of `hub.test_vm`;
the whole request and the new statement (the insert into `hub.test_vm`) are measured at the hub, the slowest of `CALLS`
pushes each (`Timer` around the app's whole ASGI stack, ADR-1191 section 2), and printed (`pytest -s`). This route is
open in ADR-1191 section 5 for the size of its body; held to the bound here is what this change adds, the insert.
The whole request is printed for the record beside the same item without a purpose (the request from before)."""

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
WORKVMS = 250
"""The work VMs of one item: at most 256 (WORKVM-CAP), so the item's 1,000 samples are 4 rounds of 250 work VMs."""
OTHER_TEST_VMS = 200_000
BOUND_SECONDS = 0.100
UUID = "(substr(md5({0}), 1, 12) || '7' || substr(md5({0}), 14, 3) || '8' || substr(md5({0}), 18, 15))::uuid"
SEED = f"""
INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at, recorded_at)
SELECT 'wvm-' || lpad(to_hex(v), 8, '0'), {UUID.format("'test-' || v")},
  CASE WHEN v %% 2 = 0 THEN 'test_run' ELSE 'ci' END, %(device)s, 8, now(), now()
FROM generate_series(1, %(count)s) v
"""
PURPOSES = ("work", "test_run", "ci")


@pytest.fixture
def seeded(outbox: Outbox, migrated_db: HubDatabase) -> Outbox:
    """`OTHER_TEST_VMS` rows of `hub.test_vm`, quieted; its bulk insert is the test's own SQL, reported with the test
    (`tests/platform/hub/statement_budget.py`)."""
    with statement_budget.fixture_setup("seeded"):
        with outbox.hub.pool.connection() as connection, connection.transaction():
            connection.execute(SEED, {"device": outbox.device.id, "count": OTHER_TEST_VMS})
        quiet(migrated_db, "hub.test_vm", "hub.metric_sample")
    return outbox


@pytest.mark.timing
def test_a_metrics_push_with_purposes_holds_the_bound(seeded: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    outbox = seeded
    _task, session = outbox.session()
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    inserts: list[float] = []
    executemany = psycopg.Cursor.executemany

    def measured(self: psycopg.Cursor[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        begun = time.perf_counter()
        try:
            return executemany(self, query, *args, **kwargs)
        finally:
            if query == handlers_metrics.TEST_VM:
                inserts.append(time.perf_counter() - begun)

    monkeypatch.setattr(psycopg.Cursor, "executemany", measured)
    seq = 0

    def push(named: bool, round_: int) -> None:
        nonlocal seq
        seq += 1
        samples = [
            sample(
                "workvm",
                f"wvm-a{round_:03x}{index % WORKVMS:04x}",
                outbox.now(-(index // WORKVMS)),
                session_id=session,
                cpus=4,
                **({"purpose": PURPOSES[index % WORKVMS % 3]} if named else {}),
            )
            for index in range(SAMPLES)
        ]
        assert outbox.statuses(item(seq, "metrics", {"samples": samples})) == [(seq, "ok", None)]

    figures: dict[str, float] = {}
    for named, name in ((True, "with purposes"), (False, "without purposes (for the record)")):
        push(named, 0 if named else 1)  # warm
        gc.collect()
        timer.seen.clear()
        for round_ in range(CALLS):
            push(named, 2 + round_ + (0 if named else CALLS))
        figures[f"POST /v1/device/outbox {SAMPLES} samples {name}"] = max(timer.seen)
    figures["insert into hub.test_vm"] = max(inserts)
    shown = "; ".join(f"{name}: slowest {seconds * 1000:.1f} ms" for name, seconds in figures.items())
    print(f"ADR-1836 at the hub (test_vm {OTHER_TEST_VMS}): {shown}")
    job_summary(f"`outbox/test_test_vm_timing.py`: {shown}")
    assert figures["insert into hub.test_vm"] < BOUND_SECONDS, figures
    assert outbox.desk.rows("SELECT count(*) FROM hub.test_vm")[0][0] > OTHER_TEST_VMS
