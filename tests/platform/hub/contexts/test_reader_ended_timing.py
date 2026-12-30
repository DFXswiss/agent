"""ADR-1191 section 6 for the step `watch.reader_ended` of the job `contexts.pr_watch_outcomes` (ADR-608 amendment of
2026-12-22): its transaction - the one statement `_READER_ENDED` and its commit, all the row locks it holds - stays
below the maximum at a volume like production's, also when it settles `READER_ENDED_MAX` links, and the read of the
frames after the commit holds no lock.

The volume is the core pull requests' own timing seed (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50
repositories with 1,000 pull requests each, 500,000 changes, about 303,000 task links of 2,000 tasks) and the 6,000
links of `tests/platform/hub/contexts/test_pr_links_timing.py` with their watch rows. Every watch row names a pull
request of the seed (`repo_id`, `number`); the 40 tasks of the links are closed, every link is tied to its task
(`hub.core_pull_task`) and its pull request is merged, so the 800 links without an outcome are candidates - four passes
of 200. Measured: `RUNS` passes that each settle `READER_ENDED_MAX` links (the candidates are set back through the
owner's connection before each, outside the timer), `RUNS` passes with nothing to settle (the steady state, every
minute) and `RUNS` passes in which all 6,000 watch rows are in the index `pr_link_watch_reader` and none is due (the
worst steady state: the reader reads every one of them by index and each one's link by primary key). Each pass's
transaction is timed from its begin to the end of its commit. Before the settling passes and before the worst steady
state the plan of the exact statement is asserted (`plan`): the index `pr_link_watch_reader`, `hub.pr_link` by its
primary key, no sequential scan of either table - the bound alone would not notice a lost index on this seed. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc
import re
import time
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import watch
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.sessions.effects import Effects
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links_timing import seed as seed_links
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, SEEDED
from tests.platform.hub.quiet import quiet

RUNS = 40
BOUND_SECONDS = maximum.DEFAULT_SECONDS
NAMED = """
UPDATE hub.pr_link_watch w SET repo_id = k.repo_id, number = k.number FROM (
  SELECT l.wg_id, l.epoch, l.tag, r.id AS repo_id, 1 + (l.n / 50) AS number FROM (
    SELECT wg_id, epoch, tag, row_number() OVER (ORDER BY tag) AS n FROM hub.pr_link WHERE wg_id = %(wg)s) l
  JOIN (SELECT id, row_number() OVER (ORDER BY full_name) - 1 AS k FROM hub.core_repo WHERE org_id = %(org)s) r
  ON r.k = l.n %% 50) k
WHERE w.wg_id = k.wg_id AND w.epoch = k.epoch AND w.tag = k.tag;
UPDATE hub.task SET state = 'closed', status = 'completed', closed_at = %(now)s
WHERE id IN (SELECT task_id FROM hub.pr_link WHERE wg_id = %(wg)s);
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT gen_random_uuid(), %(org)s, w.repo_id, w.number, l.task_id, 'title', %(now)s FROM hub.pr_link_watch w
JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag WHERE w.wg_id = %(wg)s;
UPDATE hub.core_pull p SET state = 'merged', merged_at = p.read_at FROM hub.pr_link_watch w
WHERE w.wg_id = %(wg)s AND p.repo_id = w.repo_id AND p.number = w.number
"""
RESET = (
    "UPDATE hub.pr_link_watch w SET state = 'clean', conflict_key = NULL, conflict_since = NULL, conflict_at = NULL"
    " FROM hub.pr_link l WHERE l.wg_id = w.wg_id AND l.epoch = w.epoch"
    " AND l.tag = w.tag AND l.outcome IS NULL AND w.wg_id = %(wg)s"
)
"""The candidates back to a state the reader's `merged` differs from (outside the timer)."""
UNDUE = """
UPDATE hub.pr_link_watch SET state = 'clean' WHERE wg_id = %(wg)s;
UPDATE hub.core_pull p SET state = 'open', merged_at = NULL FROM hub.pr_link_watch w
WHERE w.wg_id = %(wg)s AND p.repo_id = w.repo_id AND p.number = w.number
"""
"""Every watch row of the seed back in the index `pr_link_watch_reader`, its pull request open, so none is due."""


SEQ_SCAN_RE = re.compile(r"Seq Scan on pr_link(_watch)?\b")
"""A sequential scan of `hub.pr_link` or `hub.pr_link_watch` (not of `pr_link_notice` or another table)."""


def plan(owner: psycopg.Connection[Any], now: Any) -> str:
    """`EXPLAIN (ANALYZE, BUFFERS)` of the exact statement of `reader_ended` (`_READER_ENDED`) in a transaction that is
    rolled back, asserted like the plan tests of the repository (`test_dispatch_volume.py`): the candidates come from
    the index `pr_link_watch_reader`, each link by the primary key of `hub.pr_link`, and neither table is read by a
    sequential scan (ADR-1191, REVIEW.md E-87)."""
    with owner.transaction(force_rollback=True):
        rows = owner.execute(
            "EXPLAIN (ANALYZE, BUFFERS) " + watch._READER_ENDED, (watch.READER_ENDED_MAX, now, now)
        ).fetchall()
    text = "\n".join(str(row[0]) for row in rows)
    print(f"plan:\n{text}")
    assert "Index Scan using pr_link_watch_reader on pr_link_watch" in text, text
    assert "Index Scan using pr_link_pkey on pr_link " in text, text
    assert SEQ_SCAN_RE.search(text) is None, text
    return text


def timed(hub: Any) -> tuple[float, int]:
    """One pass's transaction of `reader_ended` (from its begin to the end of its commit) and the links it settled."""
    started = time.perf_counter()
    with transaction(hub.pool) as connection:
        settled = watch.reader_ended(connection, now=hub.clock())
    return time.perf_counter() - started, len(settled)


@pytest.mark.timing
def test_the_reader_ended_step_holds_its_locks_far_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    values = {"org": str(scene.org), "user": scene.reader.id, "now": hub.clock(), "wg": str(desk.wg)}
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    seed_links(checkpoints)
    for statement in NAMED.split(";"):
        owner.execute(statement, values)
    quiet(migrated_db, *SEEDED, "hub.pr_link", "hub.pr_link_watch")
    [(candidates,)] = desk.rows("SELECT count(*) FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL", desk.wg)
    assert candidates == 800
    owner.execute(RESET, values)
    assert " rows=200 loops=1)" in plan(owner, hub.clock()).splitlines()[0]  # the settling case
    gc.collect()
    settling: list[float] = []
    for _ in range(RUNS):
        owner.execute(RESET, values)
        took, settled = timed(hub)
        assert settled == watch.READER_ENDED_MAX
        settling.append(took)
    for _ in range(candidates // watch.READER_ENDED_MAX):  # every candidate settled
        timed(hub)
    steady: list[float] = []
    for _ in range(RUNS):
        took, settled = timed(hub)
        assert settled == 0
        steady.append(took)
    # the frames are read after the commit, without a lock (`watch.reader_frames`)
    owner.execute(RESET, values)
    with transaction(hub.pool) as connection:
        found = watch.reader_ended(connection, now=hub.clock())
    started = time.perf_counter()
    with transaction(hub.pool) as connection:
        watch.reader_frames(connection, found, now=hub.clock(), effects=Effects())
    frames = time.perf_counter() - started
    # the worst steady state: every watch row is in the index `pr_link_watch_reader` and none is due
    for statement in UNDUE.split(";"):
        owner.execute(statement, values)
    [(indexed,)] = desk.rows(
        "SELECT count(*) FROM hub.pr_link_watch WHERE repo_id IS NOT NULL AND state <> 'merged' AND wg_id = %s", desk.wg
    )
    assert indexed == 6000
    worst = plan(owner, hub.clock())
    assert " rows=0 loops=1)" in worst.splitlines()[0]
    assert " rows=6000 loops=1)" in next(line for line in worst.splitlines() if "pr_link_watch_reader" in line), worst
    undue: list[float] = []
    for _ in range(RUNS):
        took, settled = timed(hub)
        assert settled == 0
        undue.append(took)
    print("ms max/p99/median settling 200", [round(value, 1) for value in figures(settling)])
    print("ms max/p99/median nothing to settle", [round(value, 1) for value in figures(steady)])
    print("ms max/p99/median 6,000 indexed, none due", [round(value, 1) for value in figures(undue)])
    print(f"ms frames of 200 links (no lock) {frames * 1000:.1f}")
    assert max(settling) < BOUND_SECONDS, settling
    assert max(steady) < BOUND_SECONDS, steady
    assert max(undue) < BOUND_SECONDS, undue
