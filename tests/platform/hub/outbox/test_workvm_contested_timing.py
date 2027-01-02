"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2 and 6), follow-up of #5379: the push of a `metrics` item whose
work VMs no stored sample settles (`handlers_metrics.hold`), against `STORED` work VMs with `HISTORY` stored samples
each, as a busy hub holds them within its raw retention.

The work VMs of the measured items have one stored sample and a newest row six and a half hours old: within the raw
retention, so their push locks none of them before its first item (`process.claim_workvms`), and older than
`handlers_metrics.SETTLED`, so the item takes their locks itself and reads their owners again behind them. Each item
holds `ROUNDS` samples of `WORKVMS` work VMs, the 1,000 samples a `metrics` item may hold. Three cases, `CALLS` pushes
and two first ones each:

- the locks are free: the item locks, reads again and stores its samples;
- another transaction holds the locks, as a push that locked the work VMs before its first item does: the part is
  rolled back and the push ends before the item (`base.WorkvmHeld`), nothing of it acknowledged;
- the same behind an item of settled work VMs in the same push: the part that stored that item's 1,000 samples is
  rolled back and runs again without the held item, so the samples are written twice and stored once.

Every request is measured at the hub (`Timer` around the app's whole ASGI stack, ADR-1191 section 2) and printed
(`pytest -s`). The slowest request of each case is handed to the row `WORK outbox.workvm_contested` of the response
times (`tests/platform/hub/measured.py`, `measured-work.csv`), which alone judges it at its maximum (ADR-3753); the
test itself asserts what was stored and acknowledged.
"""

from __future__ import annotations

import gc
import statistics
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.quiet import quiet

WORK = "outbox.workvm_contested"
"""The row `WORK outbox.workvm_contested` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 10
PUSHES = CALLS + 2
WORKVMS, ROUNDS = 125, 8
"""The work VMs of one item and the samples of each: 1,000 samples an item, and two items stay below the 256 work VMs
a push may name (WORKVM-CAP)."""
STORED, HISTORY = 12_000, 20
HELD = PUSHES
"""The group of open work VMs another transaction holds; the groups before it are claimed one by one."""
SEED = (
    """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, reachable, state, cpus)
SELECT 'workvm', 'wvm-e' || lpad(to_hex(v), 7, '0'), %(now)s - make_interval(secs => 15 * h), %(device)s, %(session)s,
  true, 'running', 4
FROM generate_series(0, %(stored)s - 1) v, generate_series(1, %(history)s) h
""",
    """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
SELECT 'workvm', 'wvm-e' || lpad(to_hex(v), 7, '0'), %(now)s - interval '15 seconds', %(device)s, %(session)s,
  'running'
FROM generate_series(0, %(stored)s - 1) v
""",
    """
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, reachable, state, cpus)
SELECT 'workvm', 'wvm-a' || lpad(to_hex(g), 3, '0') || lpad(to_hex(v), 4, '0'), %(now)s - interval '390 minutes',
  %(device)s, %(session)s, true, 'running', 4
FROM generate_series(0, %(groups)s - 1) g, generate_series(0, %(vms)s - 1) v
""",
    """
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
SELECT 'workvm', 'wvm-a' || lpad(to_hex(g), 3, '0') || lpad(to_hex(v), 4, '0'), %(now)s - interval '390 minutes',
  %(device)s, %(session)s, 'running'
FROM generate_series(0, %(groups)s - 1) g, generate_series(0, %(vms)s - 1) v
""",
)
"""`STORED` settled work VMs of the device (`wvm-e`: `HISTORY` samples each, the newest 15 s old) and `HELD + 1` groups
of `WORKVMS` open ones (`wvm-a`: one sample and a newest row six and a half hours old)."""
LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('hub.workvm:' || id, 0)) FROM unnest(%s::text[]) AS id"
"""The locks of work VMs as a push holds them (`agent_hub.outbox.base.CLAIM`), taken by the test's own transaction."""
COUNT = "SELECT count(*) FROM hub.metric_sample WHERE entity_id = ANY(%s::text[])"


def open_vms(group: int) -> list[str]:
    return [f"wvm-a{group:03x}{index:04x}" for index in range(WORKVMS)]


def settled_vms(group: int) -> list[str]:
    return [f"wvm-e{group * WORKVMS + index:07x}" for index in range(WORKVMS)]


@pytest.fixture
def seeded(outbox: Outbox, migrated_db: HubDatabase) -> tuple[Outbox, str]:
    """The seeded work VMs of one session of the device (`SEED`), quieted; the bulk inserts are the test's own SQL,
    reported with the test (`tests/platform/hub/statement_budget.py`)."""
    _task, session = outbox.session()
    values = {
        "now": outbox.hub.clock(),
        "device": outbox.device.id,
        "session": session,
        "stored": STORED,
        "history": HISTORY,
        "groups": HELD + 1,
        "vms": WORKVMS,
    }
    with statement_budget.fixture_setup("seeded"):
        with outbox.hub.pool.connection() as connection, connection.transaction():
            for statement in SEED:
                connection.execute(statement, values)
        quiet(migrated_db, "hub.metric_sample", "hub.metric_latest", "hub.session", "hub.pr_link")
    return outbox, session


@pytest.fixture
def holder(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    """A connection of its own whose transaction holds locks of work VMs, as another push does."""
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": migrated_db.name}) as connection:
        yield connection
        connection.rollback()


@pytest.mark.timing
def test_a_push_of_contested_work_vms_at_production_volume(
    seeded: tuple[Outbox, str], holder: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    outbox, session = seeded
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    seq = 1

    def metrics(origin_seq: int, vms: list[str]) -> dict[str, Any]:
        samples = [
            sample("workvm", vm, outbox.now(-round_), session_id=session, cpus=4)
            for round_ in range(ROUNDS)
            for vm in vms
        ]
        return item(origin_seq, "metrics", {"samples": samples})

    def stored(vms: list[str]) -> int:
        return int(outbox.desk.rows(COUNT, vms)[0][0])

    figures: dict[str, list[float]] = {}

    # the locks are free: the item takes them, reads the owners again and stores its samples
    timer.seen.clear()
    for group in range(PUSHES):
        assert outbox.statuses(metrics(seq, open_vms(group))) == [(seq, "ok", None)]
        seq += 1
    figures["free locks"] = list(timer.seen)
    assert stored(open_vms(0)) == WORKVMS * (ROUNDS + 1)

    # another transaction holds the locks: the push ends before the item, and nothing of it is acknowledged or stored
    holder.execute(LOCK, (open_vms(HELD),))
    gc.collect()
    timer.seen.clear()
    for _ in range(PUSHES):
        assert outbox.ok(metrics(seq, open_vms(HELD))) == {"acked_through": seq - 1, "results": []}
    figures["held locks"] = list(timer.seen)

    # the same behind an item of settled work VMs: that item is stored once, by the part's second run
    gc.collect()
    timer.seen.clear()
    for group in range(PUSHES):
        answer = outbox.ok(metrics(seq, settled_vms(group)), metrics(seq + 1, open_vms(HELD)))
        assert answer == {"acked_through": seq, "results": [{"origin_seq": seq, "status": "ok"}]}
        seq += 1
    figures["held locks behind a stored item"] = list(timer.seen)
    assert stored(settled_vms(0)) == WORKVMS * (HISTORY + ROUNDS)
    assert stored(open_vms(HELD)) == WORKVMS  # the seeded samples alone
    holder.rollback()

    # once the other transaction ended, the runner's next push stores the item
    assert outbox.statuses(metrics(seq, open_vms(HELD))) == [(seq, "ok", None)]
    assert stored(open_vms(HELD)) == WORKVMS * (ROUNDS + 1)

    lines = []
    for name, seen in figures.items():
        assert len(seen) == PUSHES
        measured(WORK, max(seen), f"{name}, slowest of {PUSHES} pushes")
        lines.append(
            f"{name}: first push {seen[0] * 1000:.1f} ms, median {statistics.median(seen) * 1000:.1f} ms,"
            f" slowest {max(seen) * 1000:.1f} ms"
        )
    shown = "\n".join(lines)
    print(
        f"contested work VMs at the hub ({STORED} work VMs with {HISTORY} samples each, {WORKVMS} work VMs and"
        f" {WORKVMS * ROUNDS} samples an item):\n{shown}"
    )
