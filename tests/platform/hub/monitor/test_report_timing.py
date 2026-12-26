"""U-HUB-monitor (time, V-PR3006, ADR-1191): `PUT /v1/device/tasks/{task}/monitor/runs/{run}` answers every report
within 100 ms, also the largest one - `rules.MAX_HITS` new hits that replace as many open ones - for a monitor that had
`HISTORY` hits before, and it runs as many statements for 50 hits as for one.

Measured at the hub by its own line of each request (`agent_hub.http.timing`)."""

from __future__ import annotations

import logging
import re
from datetime import timedelta

import pytest

from agent_hub.http import timing
from agent_hub.monitor import rules
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitor.test_monitor import _checked, _hit, _now, _on, _report, _run
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

BOUND_MS = 100.0
HISTORY = 400_000
"""The hits of a check that runs every minute with 50 changing hits, after five and a half days."""
CALLS = 20
HUB_LINE = re.compile(
    r"hub\.request method=PUT route=/v1/device/tasks/\{task\}/monitor/runs/\{run\} kind=\w+ status=200 ms=([0-9.]+)"
    r" budget=\w+ statements=(\d+) db_ms=([0-9.]+)"
)
_HISTORY = """
INSERT INTO hub.monitor_hit (id, task_id, digest, fingerprint, severity, state, opened_run, cleared_run, opened_at,
  cleared_at, told_at)
SELECT gen_random_uuid(), %(task)s, x.digest, x.digest, 'warn', 'cleared', gen_random_uuid(), gen_random_uuid(), x.at,
  x.at + interval '1 minute', x.at + interval '1 minute'
FROM (SELECT rtrim(translate(encode(sha256(('old-' || mod(i, 5000))::bytea), 'base64'), '+/', '-_'), '=') AS digest,
    %(now)s - i * interval '1 second' AS at FROM generate_series(1, %(hits)s) i) x
"""


@pytest.mark.timing
def test_the_largest_report_stays_within_100_ms_whatever_the_history(
    ops: Ops, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    ops.desk.execute("UPDATE hub.monitor SET wakes_per_hour = %s WHERE task_id = %s", 60, task)
    with migrated_db.admin() as admin:
        admin.execute(_HISTORY, {"task": task, "now": now, "hits": HISTORY})
    quiet(migrated_db, "hub.monitor_hit")
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    figures: dict[str, list[tuple[float, int, float]]] = {}
    for label, hits in (("one hit replaced", 1), ("the most hits replaced", rules.MAX_HITS)):
        for call in range(CALLS):
            now += timedelta(seconds=60)
            run = _run(ops, task, now)
            caplog.clear()
            answer = _report(ops, task, run, hits=[_hit(f"{label}-{call}-{number}") for number in range(hits)])
            assert (answer.status_code, answer.json()["wake_id"] is not None) == (200, True)
            [line] = [found for record in caplog.records if (found := HUB_LINE.search(record.getMessage()))]
            figures.setdefault(label, []).append((float(line.group(1)), int(line.group(2)), float(line.group(3))))
    for label, calls in figures.items():
        print(
            f"\nE-87 hub PUT monitor/runs/{{run}}, {label}: slowest {max(item[0] for item in calls):.1f} ms, statements"
            f" {min(item[1] for item in calls)}-{max(item[1] for item in calls)};"
            f" every call (ms, statements, db ms) {calls}"
        )
    slowest = {label: max(item[0] for item in calls) for label, calls in figures.items()}
    assert {label: value for label, value in slowest.items() if value > BOUND_MS} == {}
    # the first report of each kind also ends what stood before it; from the second on both do the same work
    assert figures["the most hits replaced"][1][1] == figures["one hit replaced"][1][1]


@pytest.mark.timing
def test_the_reads_of_a_report_take_their_index(ops: Ops, migrated_db: HubDatabase) -> None:
    from agent_hub.monitor import store  # noqa: PLC0415 - only the predicate is read here

    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    with migrated_db.admin() as admin:
        admin.execute(_HISTORY, {"task": task, "now": now, "hits": 20_000})
        admin.execute("ANALYZE hub.monitor_hit")
        untold = admin.execute(
            f"EXPLAIN SELECT count(*) FROM hub.monitor_hit WHERE task_id = %s AND ({store.UNTOLD})", (task,)
        ).fetchall()
    assert "monitor_hit_untold" in "\n".join(str(row[0]) for row in untold)
