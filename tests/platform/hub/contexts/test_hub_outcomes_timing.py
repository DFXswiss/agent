"""ADR-1191 for ADR-1316 work package P8, first slice (`agent_hub.tasks.hub_outcomes`, the job
`contexts.pr_outcomes_compare`): every statement of a pass, and every window's transaction with its commit, stays below
100 ms at a volume like production's.

The volume is that of `test_pr_watch_pull_timing.py` (the core pull requests' timing seed of 50 repositories with 1,000
pull requests each and about 303,000 task links, the 6,000 links of the workgroup, `reasons_timing.prepare`), with every
link of the workgroup joined to a pull request of the seed that the hub's records tie to the link's task and every
repository read by a reader that is `ok` (`JOIN`), so every link of an open task is covered (about 5,650 of the 6,050
watch rows). A third of those pull requests are merged and a third closed on GitHub, and a sixth of the links have an
outcome booked (`ENDS`, beside the outcomes the seed's links carry), so every kind is written.

Three passes are measured, each window by window as the job runs them: the first, which inserts a row for every link;
a second without a change, which writes nothing; and a third after every merged pull request was reopened, which
updates a third of the rows. The window's read runs with the hub's defaults and again with
`plan_cache_mode = force_generic_plan` (a setting of that test connection alone), each execution prepared on the
server. Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests marked `timing`").
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.tasks import hub_outcomes
from tests.platform.hub.automerge.reasons_timing import BOUND_SECONDS, SEEDED, prepare
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch_pull_timing import JOIN
from tests.platform.hub.quiet import quiet

ENDS = """
UPDATE hub.core_pull SET state = 'merged', merged_at = updated_at, closed_at = updated_at
  WHERE org_id = %(org)s AND number %% 3 = 0;
UPDATE hub.core_pull SET state = 'closed', merged_at = NULL, closed_at = updated_at
  WHERE org_id = %(org)s AND number %% 3 = 1;
UPDATE hub.pr_link l SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()
  FROM hub.pr_link_watch w WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag
  AND l.wg_id = %(wg)s AND w.number %% 6 = 0;
ANALYZE hub.core_pull, hub.pr_link
"""
"""A third of the seed's pull requests merged and a third closed on GitHub; the links of every second merged one booked
`merged` at another time (module docstring)."""
REOPEN = (
    "UPDATE hub.core_pull SET state = 'open', merged_at = NULL, closed_at = NULL"
    " WHERE org_id = %(org)s AND state = 'merged'"
)
"""Every merged pull request reopened before the third pass."""


def _run(statements: str, owner: psycopg.Connection[Any], values: dict[str, Any]) -> None:
    for statement in statements.split(";"):
        if statement.strip():
            owner.execute(statement, values)


def _pass(migrated_db: HubDatabase, now: Any, *, generic: bool, took: dict[str, list[float]]) -> Counter[str]:
    """One pass as `hub_outcomes.sweep` runs it, each window in its own transaction on a connection of the hub's
    writer role; the milliseconds of every read, write and whole transaction go to `took`."""
    counts: Counter[str] = Counter()
    cursor = hub_outcomes.START
    with migrated_db.connect(migrated_db.writer_role) as connection:
        if generic:
            connection.execute("SET plan_cache_mode = force_generic_plan")
            connection.commit()
        for _ in range(hub_outcomes.MAX_PAGES):
            began = time.perf_counter()
            params = {"wg": cursor[0], "epoch": cursor[1], "tag": cursor[2], "page": hub_outcomes.PAGE}
            rows = connection.execute(hub_outcomes._WINDOW, params, prepare=True).fetchall()
            read = time.perf_counter()
            found = [item for item in map(hub_outcomes.compared, rows) if item is not None]
            wrote = read
            if found:
                hub_outcomes.record(connection, found, now)
                wrote = time.perf_counter()
            connection.commit()
            done = time.perf_counter()
            took["read"].append((read - began) * 1000)
            if found:
                took["write"].append((wrote - read) * 1000)
            took["transaction"].append((done - began) * 1000)
            counts.update(item.kind for item in found)
            if len(rows) < hub_outcomes.PAGE:
                break
            cursor = (rows[-1][0], int(rows[-1][1]), str(rows[-1][2]))
    return counts


@pytest.mark.timing
def test_every_statement_of_a_compare_pass_stays_below_100_ms(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare(checkpoints, owner, monkeypatch)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene.org), "wg": str(checkpoints.outbox.desk.wg)}
    _run(JOIN, owner, values)
    _run(ENDS, owner, values)
    [(watched,)] = owner.execute("SELECT count(*) FROM hub.pr_link_watch").fetchall()
    quiet(migrated_db, *SEEDED, "hub.core_repo")
    over: dict[str, list[float]] = {}

    def measured(name: str, step: Callable[[dict[str, list[float]]], Counter[str]]) -> Counter[str]:
        took: dict[str, list[float]] = {"read": [], "write": [], "transaction": []}
        counts = step(took)
        for part, values_ in took.items():
            figures = sorted(values_, reverse=True)
            print(
                f"\nms {name} {part} ({len(values_)}): max {figures[0] if figures else 0:.1f},"
                f" median {figures[len(figures) // 2] if figures else 0:.1f}"
            )
            over[f"{name} {part}"] = [round(v, 1) for v in values_ if v >= BOUND_SECONDS * 1000]
        print(f"kinds {name}: {dict(counts)}")
        return counts

    first = measured("first pass", lambda took: _pass(migrated_db, hub.clock(), generic=False, took=took))
    # every link of an open task is covered, and each kind is written
    assert sum(first.values()) >= 5000, (watched, first)
    assert set(first) == set(hub_outcomes.KINDS), first
    hub.clock.advance(300)
    second = hub.clock()
    again = measured("unchanged pass", lambda took: _pass(migrated_db, second, generic=False, took=took))
    assert again == first
    [(changed,)] = owner.execute(
        "SELECT count(*) FROM hub.pr_link_outcome_compare WHERE changed_at = %s", (second,)
    ).fetchall()
    assert changed == 0  # nothing changed, nothing written
    owner.execute(REOPEN, values)
    owner.execute("ANALYZE hub.core_pull")
    hub.clock.advance(300)
    third = measured("pass after reopens", lambda took: _pass(migrated_db, hub.clock(), generic=False, took=took))
    assert third["booked_ended"] > 0, third
    hub.clock.advance(300)
    measured("generic plan", lambda took: _pass(migrated_db, hub.clock(), generic=True, took=took))
    assert not any(over.values()), over
