"""U-HUB-monitor (V-PR3006, ADR-1191): `PUT /v1/device/tasks/{task}/monitor/runs/{run}` costs the same whatever a run
reports and however many hits the monitor had before.

In every test run: a report runs as many statements for `rules.MAX_HITS` hits as for one, and the read of the untold
hits takes its index. In a measuring run of the response times (`timing`, ADR-3753): every report is answered within
the maximum, also the largest one - `rules.MAX_HITS` new hits that replace as many open ones - for a monitor that had
`HISTORY` hits before.

Measured at the hub by its own line of each request (`agent_hub.http.timing`)."""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from uuid import uuid4

import pytest

from agent_hub.http import maximum, timing
from agent_hub.monitor import rules, store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitor.test_monitor import _checked, _hit, _now, _on, _report, _run
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

BOUND_MS = maximum.of_ms("PUT /v1/device/tasks/{task}/monitor/runs/{run}")
HISTORY = 400_000
"""The hits of a check that runs every minute with 50 changing hits, after five and a half days."""
CALLS = 20
HUB_LINE = re.compile(
    r"hub\.request method=PUT route=/v1/device/tasks/\{task\}/monitor/runs/\{run\} kind=\w+ status=200 ms=([0-9.]+)"
    r" max_ms=[0-9.]+ budget=(?P<budget>\w+) statements=(\d+) db_ms=([0-9.]+)"
)
"""The hub's line of one report (`agent_hub.http.timing.RequestClock`); `budget` is `ok` or `over`."""
_HISTORY = """
INSERT INTO hub.monitor_hit (id, task_id, digest, fingerprint, severity, state, opened_run, cleared_run, opened_at,
  cleared_at, told_at)
SELECT gen_random_uuid(), %(task)s, x.digest, x.digest, 'warn', 'cleared', gen_random_uuid(), gen_random_uuid(), x.at,
  x.at + interval '1 minute', x.at + interval '1 minute'
FROM (SELECT rtrim(translate(encode(sha256(('old-' || mod(i, 5000))::bytea), 'base64'), '+/', '-_'), '=') AS digest,
    %(now)s - i * interval '1 second' AS at FROM generate_series(1, %(hits)s) i) x
"""


def _monitored(ops: Ops) -> str:
    """A task whose monitor has a check and may wake its session at every report of a test."""
    task, _session = _on(ops)
    _checked(ops, task)
    ops.desk.execute("UPDATE hub.monitor SET wakes_per_hour = %s WHERE task_id = %s", 60, task)
    return task


def _reports(
    ops: Ops, task: str, caplog: pytest.LogCaptureFixture, calls: int, *, within: bool = False
) -> dict[str, list[tuple[float, int]]]:
    """`calls` reports of one hit, then as many of the most hits, each replacing the hits of the report before and
    waking the session: the milliseconds and the statements of each at the hub. With `within` (a measuring run) no
    report is over its budget by the hub's own judgement."""
    now = _now(ops)
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    figures: dict[str, list[tuple[float, int]]] = {}
    for label, hits in (("one hit replaced", 1), ("the most hits replaced", rules.MAX_HITS)):
        for call in range(calls):
            now += timedelta(seconds=60)
            run = _run(ops, task, now)
            caplog.clear()
            answer = _report(ops, task, run, hits=[_hit(f"{label}-{call}-{number}") for number in range(hits)])
            assert (answer.status_code, answer.json()["wake_id"] is not None) == (200, True)
            [line] = [found for record in caplog.records if (found := HUB_LINE.search(record.getMessage()))]
            figures.setdefault(label, []).append((float(line.group(1)), int(line.group(3))))
            print(f"PUT monitor/runs/{{run}}, {label}: {line.group(0)}")
            assert not within or line["budget"] == "ok", line.group(0)
    return figures


def _same_statements(figures: dict[str, list[tuple[float, int]]]) -> None:
    """The first report of each kind also ends what stood before it; from the second on both do the same work."""
    assert figures["the most hits replaced"][1][1] == figures["one hit replaced"][1][1]


def test_a_report_of_the_most_hits_runs_as_many_statements_as_one_of_a_single_hit(
    ops: Ops, caplog: pytest.LogCaptureFixture
) -> None:
    _same_statements(_reports(ops, _monitored(ops), caplog, 2))


@pytest.mark.timing
def test_the_largest_report_stays_within_the_maximum_whatever_the_history(
    ops: Ops, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    task = _monitored(ops)
    with migrated_db.admin() as admin:
        admin.execute(_HISTORY, {"task": task, "now": _now(ops), "hits": HISTORY})
    quiet(migrated_db, "hub.monitor_hit")
    figures = _reports(ops, task, caplog, CALLS, within=True)
    slowest = {label: max(ms for ms, _statements in calls) for label, calls in figures.items()}
    print(f"E-87 hub PUT monitor/runs/{{run}}: slowest ms {slowest}")
    assert {label: value for label, value in slowest.items() if value > BOUND_MS} == {}
    _same_statements(figures)


def test_the_read_of_the_untold_hits_takes_its_index(ops: Ops, migrated_db: HubDatabase) -> None:
    """The index holds untold hits of 21 tasks: the newest `rules.MAX_HITS` of the task read, 100 of each other."""
    task, now = _monitored(ops), _now(ops)
    read = f"SELECT count(*) FROM hub.monitor_hit WHERE task_id = %s AND ({store.UNTOLD})"
    with migrated_db.admin() as admin:
        admin.execute(_HISTORY, {"task": task, "now": now, "hits": 2_000})
        for _ in range(20):
            admin.execute(_HISTORY, {"task": uuid4(), "now": now, "hits": 100})
        admin.execute(
            "UPDATE hub.monitor_hit SET told_at = opened_at WHERE task_id <> %s OR opened_at >= %s",
            (task, now - timedelta(seconds=rules.MAX_HITS)),
        )
        admin.execute("VACUUM ANALYZE hub.monitor_hit")
        assert admin.execute(read, (task,)).fetchall() == [(rules.MAX_HITS,)]
        plan = "\n".join(str(row[0]) for row in admin.execute(f"EXPLAIN {read}", (task,)).fetchall())
    # the task's own hits by the key of that index, not a walk through those of every task
    assert re.search(r"monitor_hit_untold\b.*\n +Index Cond: \(task_id = ", plan), plan
