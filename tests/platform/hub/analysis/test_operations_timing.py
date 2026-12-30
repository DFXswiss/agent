"""U-HUB-analysis (time, V54, ADR-1191): `GET /v1/device/workgroups/{wg}/operations` answers every request within the
maximum with 400,000 operations of one workgroup over the longest period of 92 days: a page, a page of a type or state
that does not occur in the period or only at its far end, and the counts of the whole period. Every request is timed at
the hub, from the request to the last byte of its answer (`Reads.timed`). The counts of the whole period and the largest
page of a type also touch few pages, so they stay fast with empty caches."""

from __future__ import annotations

import time

import pytest

from agent_hub.analysis import counts
from agent_hub.analysis.reads import OPERATION_STATES, operations_statement
from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum
from tests.platform.hub.analysis.support import Reads, pages_read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

OPERATIONS = 400_000
DAYS = 91
CALLS = 20
BOUND_MS = maximum.of_ms("GET /v1/device/workgroups/{wg}/operations")
PAGES = 1_000
"""At most this many visits of a page of a table or an index per request (ADR-1191). A page of 200 operations looks each
one up by its ID, three or four visits each, most of them of the same few pages."""
_SEED = """
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, error_code,
  created_at, finished_at)
SELECT overlay(overlay(md5('op-' || i) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid, s.org_id, s.wg_id,
  s.task_id, s.id, s.device_id, s.owner_id, 'kind_' || translate((i %% 30)::text, '0123456789', 'abcdefghij') || '.run',
  CASE WHEN i %% 10 < 8 THEN 'succeeded' WHEN i %% 10 = 8 THEN 'failed' ELSE 'rejected' END,
  CASE WHEN i %% 10 < 8 THEN NULL WHEN i %% 10 = 8 THEN 'code_' || chr(97 + i / 10 %% 5)
  ELSE 'params_invalid' END, %(now)s - i * %(step)s, %(now)s - i * %(step)s + interval '5 seconds'
FROM hub.session s CROSS JOIN generate_series(1, %(rows)s) i WHERE s.id = %(session)s
"""


@pytest.mark.timing
def test_every_operations_request_stays_within_the_maximum_at_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = Reads.build(world, fleet)
    session = reads.session(reads.task(reads.ago(days=92)), reads.ago(days=92))
    oldest = reads.operation(session, reads.ago(days=91, hours=12), op_type="mail.find", state="denied")
    with migrated_db.admin() as admin:
        step = (reads.now() - reads.ago(days=DAYS)) / OPERATIONS
        admin.execute(_SEED, {"now": reads.now(), "step": step, "rows": OPERATIONS, "session": session})
    quiet(migrated_db, "hub.operation", "hub.operation_count_delta")
    with reads.hub.pool.connection() as connection:
        started = time.perf_counter()
        folded = counts.run_fold(connection)
        print(f"\nfold of {folded} delta rows: {(time.perf_counter() - started) * 1000:.1f} ms")
    quiet(migrated_db, "hub.operation", "hub.operation_count", "hub.operation_count_delta")
    first, last = reads.ago(days=92), reads.now()
    page = {"wg": reads.wg, "since": first, "until": last, "type": "kind_d.run", "limit": 201}
    page["states"] = sorted(OPERATION_STATES)
    statement = operations_statement(op_type="kind_d.run", state=None, cursor="")
    with reads.hub.pool.connection() as connection:
        touched = {
            "counts": pages_read(
                connection, lambda at: counts.grouped(at, reads.wg, first, last, op_type=None, state=None, limit=201)
            ),
            "page of a type": pages_read(connection, lambda at: at.execute(statement, page)),
        }
    print(f"\npages: {touched}")
    assert max(touched.values()) <= PAGES
    since = format_time(first)
    calls = {
        "page": {},
        "page of a type": {"type": "kind_d.run"},
        "page of a type and state": {"type": "kind_d.run", "state": "succeeded"},
        "page of a type at the far end": {"type": "mail.find"},
        "page of a state at the far end": {"state": "denied"},
        "page of an absent type": {"type": "web.request"},
        "page of an absent state": {"state": "expired"},
        "counts": {"group_by": "type"},
        "counts of a type": {"group_by": "type", "type": "kind_d.run"},
        "counts of a week": {"group_by": "type", "since": format_time(reads.ago(days=7))},
    }
    slowest: dict[str, float] = {}
    ask = reads.timed(monkeypatch)
    for label, query in calls.items():
        for _ in range(CALLS):
            took, body = ask("operations", **{"since": since, **query})
            slowest[label] = max(slowest.get(label, 0.0), took)
        if label.endswith("far end"):
            assert [row["operation_id"] for row in body["operations"]] == [oldest], label
        elif label == "counts":
            assert sum(group["count"] for group in body["groups"]) == OPERATIONS + 1
    print("slowest request in ms:", {label: round(value, 1) for label, value in slowest.items()})
    assert {label: value for label, value in slowest.items() if value > BOUND_MS} == {}
