"""ADR-1191 for ADR-1316 work package P8, first slice (`agent_hub.tasks.hub_outcomes`, the job
`contexts.pr_outcomes_compare`): every statement of a pass, and every window's transaction with its commit, stays below
the maximum at a volume like production's.

The volume is that of `test_pr_watch_pull_timing.py` (the core pull requests' timing seed of 50 repositories with 1,000
pull requests each and about 303,000 task links, the 6,050 watch rows of the workgroup, `reasons_timing.prepare`), with
every link of the workgroup joined to a pull request of the seed that the hub's records tie to the link's task and every
repository read by a reader that is `ok` (`JOIN`), so every link of an open task that a session made is covered. A third
of those pull requests are merged and a third closed on GitHub, and a sixth of the links have an outcome booked
(`ENDS`, beside the outcomes the seed's links carry), so every kind is written.

Five passes are measured, each window by window as `hub_outcomes.walk` runs them (its key read, its row read, its write,
the record of the complete cycle in its last window and its commit): the first, which inserts a row for every covered
link; a second without a change, which writes nothing; a third after every merged pull request was reopened; a fourth,
after the ends of `ENDS` again, with `plan_cache_mode = force_generic_plan` (a setting of that test connection alone;
psycopg prepares a statement on the server from its sixth execution, so the later windows run generic plans); and a
fifth after every task of the workgroup closed, in which every covered link is compared once more and leaves coverage.
Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`").
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.tasks import hub_outcomes
from tests.platform.hub.automerge.reasons_timing import BOUND_SECONDS, REPO, SEEDED, prepare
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
CLOSE = (
    "UPDATE hub.task SET state = 'closed', status = 'completed', closed_at = now()"
    " WHERE id IN (SELECT task_id FROM hub.pr_link WHERE wg_id = %(wg)s) AND state <> 'closed'"
)
"""Every task of the workgroup's links closed before the fifth pass."""


def _run(statements: str, owner: psycopg.Connection[Any], values: dict[str, Any]) -> None:
    for statement in statements.split(";"):
        if statement.strip():
            owner.execute(statement, values)


def _pass(migrated_db: HubDatabase, now: Any, *, generic: bool, took: dict[str, list[float]]) -> Counter[str]:
    """One pass as `hub_outcomes.walk` runs it, each window in its own transaction on a connection of the hub's writer
    role; the milliseconds of every statement and whole transaction go to `took`; the kinds compared, the rows written
    (`written`) and the links that left coverage (`left`) are returned."""
    counts: Counter[str] = Counter()
    cursor = hub_outcomes.START
    with migrated_db.connect(migrated_db.writer_role) as connection:
        if generic:
            connection.execute("SET plan_cache_mode = force_generic_plan")
            connection.commit()
        for _ in range(hub_outcomes.MAX_PAGES):
            began = time.perf_counter()
            with connection.transaction():
                keys = hub_outcomes.window_keys(connection, cursor)
                read_keys = time.perf_counter()
                seen = hub_outcomes.window_rows(connection, keys)
                read_rows = time.perf_counter()
                decisions = [hub_outcomes.decide(item, now) for item in seen]
                rows = [decision.row for decision in decisions if decision.row is not None]
                decided = time.perf_counter()
                hub_outcomes.record(connection, rows, now)
                wrote = time.perf_counter()
                if len(keys) < hub_outcomes.PAGE:
                    connection.execute(hub_outcomes._CYCLE, (hub_outcomes.JOB, now, now))
                    took["cycle"].append((time.perf_counter() - wrote) * 1000)
            done = time.perf_counter()
            took["keys"].append((read_keys - began) * 1000)
            took["rows"].append((read_rows - read_keys) * 1000)
            if rows:
                took["write"].append((wrote - decided) * 1000)
            took["transaction"].append((done - began) * 1000)
            counts.update(decision.kind for decision in decisions if decision.kind is not None)
            counts["written"] += len(rows)
            counts["left"] += sum(not row.covered for row in rows)
            if len(keys) < hub_outcomes.PAGE:
                break
            cursor = keys[-1]
    return counts


@pytest.mark.timing
def test_every_statement_of_a_compare_pass_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare(checkpoints, owner, monkeypatch)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene.org), "wg": str(checkpoints.outbox.desk.wg), "repo": REPO}
    _run(JOIN, owner, values)
    _run(ENDS, owner, values)
    [(watched,)] = owner.execute("SELECT count(*) FROM hub.pr_link_watch").fetchall()
    quiet(migrated_db, *SEEDED, "hub.core_repo")
    over: dict[str, list[float]] = {}

    def measured(name: str, step: Callable[[dict[str, list[float]]], Counter[str]]) -> Counter[str]:
        took: dict[str, list[float]] = {"keys": [], "rows": [], "write": [], "cycle": [], "transaction": []}
        counts = step(took)
        for part, found in took.items():
            figures = sorted(found, reverse=True)
            slowest = figures[0] if figures else 0.0
            median = figures[len(figures) // 2] if figures else 0.0
            print(f"\nms {name} {part} ({len(found)}): max {slowest:.1f}, median {median:.1f}")
            over[f"{name} {part}"] = [round(value, 1) for value in found if value >= BOUND_SECONDS * 1000]
        print(f"kinds {name}: {dict(counts)}")
        return counts

    def run(name: str, *, generic: bool = False) -> Counter[str]:
        hub.clock.advance(300)
        now = hub.clock()
        return measured(name, lambda took: _pass(migrated_db, now, generic=generic, took=took))

    first = run("first pass")
    # every covered link is compared, and each kind is written
    assert sum(first[kind] for kind in hub_outcomes.KINDS) >= 5000, (watched, first)
    assert set(first) - {"left", "written"} == set(hub_outcomes.KINDS), first
    assert first["written"] == sum(first[kind] for kind in hub_outcomes.KINDS)
    again = run("unchanged pass")
    assert (again["written"], again - Counter(written=first["written"])) == (
        0,
        first - Counter(written=first["written"]),
    )
    owner.execute(REOPEN, values)
    owner.execute("ANALYZE hub.core_pull")
    third = run("pass after reopens")
    assert third["booked_ended"] > 0, third
    _run(ENDS, owner, values)
    fourth = run("generic plan", generic=True)
    assert fourth["written"] > 0, fourth
    owner.execute(CLOSE, values)
    owner.execute("ANALYZE hub.task")
    fifth = run("pass after the tasks closed")
    assert fifth["left"] >= 5000, fifth
    assert not any(over.values()), over
