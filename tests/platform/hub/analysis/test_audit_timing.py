"""U-HUB-analysis (time, V54, ADR-1191): `GET /v1/device/workgroups/{wg}/audit` answers every request within the maximum
with 500,000 audit rows of one workgroup with over 400 actions over the longest period of 92 days: a page, a page of a
period far back, of an action that does not occur or only at the far end, of a group of 282 actions, of a task and a
session, and the counts of the whole period. A pass of the job counts the rows before, each step within the same bound.
Every request is timed at the hub, from the request to the last byte of its answer (`Reads.timed`). The counts of the
whole period also touch few pages, so they stay fast with empty caches."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.audit import counts
from agent_hub.audit.query import encode_before
from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum
from tests.platform.hub.analysis.support import Reads, pages_read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

ROWS = 500_000
DAYS = 91
OF_TASK = 50
"""Every `OF_TASK`th row is of the one task and session: 10,000 rows."""
CALLS = 20
BOUND_MS = maximum.of_ms("GET /v1/device/workgroups/{wg}/audit")
PAGES = 500
"""At most this many pages the counts of 92 days visit: with empty caches most of them are a read of the disk
(ADR-1191). With the counts of each day alone they were about 1,400, with those of seven days in one table with the open
ones 600 to 700."""
COUNTS = ("hub.audit_count_open", "hub.audit_count_closed", "hub.audit_prefix_count", "hub.audit_count_cursor")
_SEED = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, task_id, session_id, detail, prev_hash, hash)
SELECT h.seq + i, date_trunc('milliseconds', %(now)s - (%(rows)s - i) * %(step)s - interval '1 minute'), 'device',
  CASE WHEN i %% 12 = 11 THEN 'many.kind_' || translate((i / 12 %% 282)::text, '0123456789', 'abcdefghij')
    ELSE 'area_' || chr(97 + i %% 12) || '.kind_' || translate((i %% 132)::text, '0123456789', 'abcdefghij') END,
  CASE WHEN i %% 10 < 9 THEN 'ok' ELSE 'failed' END, %(org)s, %(wg)s,
  CASE WHEN i %% %(of_task)s = 0 THEN %(task)s::uuid END, CASE WHEN i %% %(of_task)s = 0 THEN %(session)s::uuid END,
  '{}', repeat('0', 64), encode(sha256(('row-' || i)::bytea), 'hex')
FROM (SELECT max(seq) AS seq FROM hub.audit) h CROSS JOIN generate_series(1, %(rows)s) i
"""


@pytest.mark.timing
def test_every_audit_request_stays_within_the_maximum_at_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = Reads.build(world, fleet)
    task = reads.task(reads.ago(days=92))
    session = reads.session(task, reads.ago(days=92))
    oldest = reads.audit("hook.denied", reads.ago(days=91, hours=12))
    step = (reads.now() - reads.ago(days=DAYS)) / ROWS
    seed = {"now": reads.now(), "rows": ROWS, "step": step, "of_task": OF_TASK, "task": task, "session": session}
    with migrated_db.admin() as admin:
        admin.execute(_SEED, {**seed, "org": reads.scene.org, "wg": reads.wg})
    quiet(migrated_db, "hub.audit")
    steps: list[float] = []

    def timed(step: Callable[..., int]) -> Callable[..., int]:
        def run(connection: Any) -> int:
            started = time.perf_counter()
            taken = step(connection)
            steps.append((time.perf_counter() - started) * 1000)
            return taken

        return run

    monkeypatch.setattr(counts, "fold", timed(counts.fold))  # each step, also the last ones, which no pause follows
    monkeypatch.setattr(counts, "close", timed(counts.close))
    assert counts.run_fold(reads.hub.app.state.hub) > ROWS
    print(f"\n{len(steps)} steps of the job, slowest {max(steps):.1f} ms")
    quiet(migrated_db, "hub.audit", *COUNTS)
    with migrated_db.admin() as admin:
        actions = admin.execute("SELECT count(DISTINCT action) FROM hub.audit_count").fetchone()
    assert actions is not None
    assert actions[0] > 400
    assert max(steps) <= BOUND_MS
    with reads.hub.pool.connection() as connection:
        period = (reads.scene.org, reads.wg, reads.ago(days=92), reads.now())
        touched = pages_read(connection, lambda at: counts.grouped(at, *period, action=None, limit=201))
    print(f"\ncounts of 92 days: {touched} pages")
    assert touched <= PAGES
    since = format_time(reads.ago(days=92))
    far = {"since": since, "until": format_time(reads.ago(days=60))}
    calls: dict[str, dict[str, str]] = {
        "page": {},
        "page of 200": {"limit": "200"},
        "page far back": far,
        "page of an action": {"action": "area_d.kind_d", "limit": "200"},
        "page of a group": {"action": "area_d", "limit": "200"},
        "page of a group of many actions": {"action": "many", "limit": "200"},
        "page of many actions from the middle on": {
            "action": "many",
            "limit": "200",
            "before": encode_before(oldest + ROWS // 2),
        },
        "page of many actions far back": {**far, "action": "many", "limit": "200"},
        "page of a group far back": {**far, "action": "area_d", "limit": "200"},
        "page of an action at the far end": {"action": "hook.denied"},
        "page of an absent action": {"action": "milestone.create"},
        "page of a task": {"task": task, "limit": "200"},
        "page of a task far back": {**far, "task": task},
        "page of a task and an action": {"task": task, "action": "area_k.kind_ba"},
        "page of a task and an action it has not": {"task": task, "action": "area_d.kind_d"},
        "page of a session": {"session": session, "limit": "200"},
        "page of a session and an action it has not": {"session": session, "action": "area_d.kind_d"},
        "counts": {"group_by": "action"},
        "counts of a group": {"group_by": "action", "action": "area_d"},
        "counts of a week": {"group_by": "action", "since": format_time(reads.ago(days=7))},
        "counts of a task": {"group_by": "action", "task": task},
        "counts of a session": {"group_by": "action", "session": session},
    }
    slowest: dict[str, float] = {}
    ask = reads.timed(monkeypatch)
    for label, query in calls.items():
        for _ in range(CALLS):
            took, body = ask("audit", **{"since": since, **query})
            slowest[label] = max(slowest.get(label, 0.0), took)
        if label.endswith("far end"):
            assert [row["seq"] for row in body["rows"]] == [oldest], label
        elif label == "counts of a group":
            assert sum(group["count"] for group in body["groups"]) == len(range(3, ROWS + 1, 12))
        elif label in ("counts of a task", "counts of a session"):
            assert sum(group["count"] for group in body["groups"]) == ROWS // OF_TASK
    print("slowest request in ms:", {label: round(value, 1) for label, value in slowest.items()})
    assert {label: value for label, value in slowest.items() if value > BOUND_MS} == {}
