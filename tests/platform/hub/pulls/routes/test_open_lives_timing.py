"""U-HUB-pull-lives (timing, ADR-1191, ADR-1516 section 17): the read of a large repository's past at volume.

The stored times of 50,000 pull requests of the repository that had the name before, 10,000 pull requests GitHub names
as changed within the window, and beside them 20,000 tasks and the records and links of 50,000 pull requests of another
repository. Measured (`tests/platform/hub/measured.py`): every statement of the job `pulls.lives` that stores the
answer, once for a core and once for a covered repository, whose responsible tasks a record, a link and the title name
in turn. Each of them removes the former times and writes the new ones, while another transaction holds the organization
for a second, as a count of the course does. Then the same for a pass in which the budget of GitHub holds the reads of
1,000 repositories at once (`lives.HELD`).

The test says what is stored; the list of the response times judges the figures."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.pulls import lives, shown
from agent_hub.pulls.graphql import Life
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_open_history_timing import V7, run_all
from tests.platform.hub.quiet import quiet

FORMER, CHANGED, TASKS, OTHERS = 50_000, 10_000, 20_000, 50_000
HOLD_SECONDS = 1.0
DUE = 1000
"""The repositories whose reads one pass finds held."""
CORE, COVERED, OTHER = "example-org/core", "example-org/covered", "example-org/other"
TAG = "lpad(n::text, 42, 'B') || 'A'"
OWNED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT (lpad(to_hex(n), 8, '0') || '-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid, %(org)s, %(wg)s, %(user)s,
  'working', %(now)s, %(now)s, %(now)s FROM generate_series(1, {TASKS}) n;
CREATE TEMP TABLE task_of AS SELECT row_number() OVER (ORDER BY t.id) - 1 AS n, t.id FROM hub.task t
  WHERE t.org_id = %(org)s;
CREATE TEMP TABLE named AS
  SELECT n, %(covered)s AS repo, n AS number FROM generate_series(1, {CHANGED}) n
  UNION ALL SELECT {CHANGED} + n, %(other)s, n FROM generate_series(1, {OTHERS}) n;
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at, updated_at)
SELECT {V7}, %(org)s, %(wg)s, n.repo, n.number, repeat('b', 40), t.id, %(now)s, %(now)s, %(now)s
FROM named n JOIN task_of t ON t.n = n.n %% {TASKS} WHERE n.n %% 3 = 0;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT %(wg)s, 1, {TAG.replace("n::text", "n.n::text")}, t.id, {V7}, %(now)s
FROM named n JOIN task_of t ON t.n = n.n %% {TASKS} WHERE n.n %% 3 = 1;
INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)
SELECT %(wg)s, 1, {TAG.replace("n::text", "n.n::text")}, %(org)s, n.repo, n.number, 'device', %(now)s
FROM named n WHERE n.n %% 3 = 1;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT {V7}, %(org)s, %(core_id)s, n.number, t.id, 'title', %(now)s
FROM named n JOIN task_of t ON t.n = n.n %% {TASKS} WHERE n.repo = %(covered)s AND n.n %% 3 <> 2;
INSERT INTO hub.pull_life_repo (repo_id, org_id, github_id, due_at, counted_at)
SELECT r.id, %(org)s, 1, %(now)s, %(now)s FROM unnest(ARRAY[%(core_id)s, %(covered_id)s]::uuid[]) r(id);
INSERT INTO hub.pull_life (repo_id, number, org_id, created_at, opened, closed, ended_at, stored_at)
SELECT r.repo_id, n, %(org)s, %(now)s, ARRAY[%(now)s::timestamptz], ARRAY[%(now)s::timestamptz], %(now)s, %(now)s
FROM hub.pull_life_repo r CROSS JOIN generate_series(1, {FORMER}) n WHERE r.org_id = %(org)s;
INSERT INTO hub.pull_life_repo (repo_id, org_id, due_at, counted_at)
SELECT (lpad(to_hex(n), 8, '0') || '-0000-7000-9000-' || lpad(to_hex(n), 12, '0'))::uuid, %(org)s, %(now)s, %(now)s
FROM generate_series(1, {DUE}) n;
ANALYZE hub.task, hub.pull_record_pull, hub.pr_link, hub.pr_link_pull, hub.core_pull_task, hub.pull_life_repo,
  hub.pull_life
"""
SEEDED = (
    *("hub.task", "hub.pull_record_pull", "hub.pr_link", "hub.pr_link_pull", "hub.core_pull_task"),
    *("hub.pull_life_repo", "hub.pull_life"),
)


def answered(tasks: list[str], now: datetime) -> dict[int, Life]:
    """What GitHub names of the repository: every third pull request names its task in the title alone."""
    found = {}
    for number in range(1, CHANGED + 1):
        opened = now - timedelta(minutes=5 * number)
        title = f"{tasks[number % TASKS][:8]} - Change {number}" if number % 3 == 2 else f"Change {number}"
        ended = None if number % 2 else opened + timedelta(minutes=4)
        branches = {"base": "develop", "head": f"feature-{number}"}
        found[number] = Life(number, title, opened, now, ended_at=ended, **branches, events=(), older=None)
    return found


def store(desk: Desk, repo: str, name: str, source: shown.Source, monkeypatch: pytest.MonkeyPatch) -> float:
    """One read of the repository that meets another transaction which holds the organization; its slowest statement."""
    context, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    scope: Any = SimpleNamespace(org_id=str(org))
    app: Any = None
    reader = lives.Reader(app, scope)
    rows = desk.fleet.rows("SELECT id::text FROM hub.task WHERE org_id = %s ORDER BY id", org)
    found = answered([row[0] for row in rows], desk.hub.clock())

    async def named(*_asked: Any) -> tuple[int, dict[int, Life]]:
        return 2, found

    monkeypatch.setattr(reader, "_lives", named)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)

    def read() -> bool | None:
        asked = desk.hub.clock()
        return asyncio.run(reader.read(context, UUID(repo), name, source, admits=lambda: None, asked=asked))

    with desk.hub.pool.connection() as other, ThreadPoolExecutor(1) as threads:
        with other.transaction():
            lives.lock(other, org)
            running = threads.submit(timing.owned("job", lives.JOB, read))
            time.sleep(HOLD_SECONDS)
            assert not running.done()
        assert running.result(120) is False
    return slowest(figures)


def hold(desk: Desk, repos: list[UUID], monkeypatch: pytest.MonkeyPatch) -> float:
    """The budget of GitHub holds the reads of `repos` in one pass; the slowest statement."""
    scope: Any = SimpleNamespace(org_id=str(desk.scene.org))
    app: Any = None
    reader, context = lives.Reader(app, scope), desk.hub.app.state.hub
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)

    def held() -> None:
        asyncio.run(reader._hold(context, repos, desk.hub.clock()))

    timing.owned("job", lives.JOB, held)()
    return slowest(figures)


def slowest(figures: timing.Timings) -> float:
    """The slowest statement of the job, printed with the next ones."""
    kept = [one for one in figures.snapshot().statements if one.owner == f"job {lives.JOB}"]
    for one in sorted(kept, key=lambda one: one.largest, reverse=True)[:5]:
        print(f"  {one.largest * 1000:5.1f} ms of {one.count}: {one.shape.text[:120]!r}")
    return max(one.largest for one in kept)


@pytest.mark.timing
def test_every_statement_that_stores_a_large_past_is_measured_at_volume(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, org = desk.hub.clock(), desk.scene.org
    seed = CoveredSeed(desk.hub.pool, org, now)
    core, covered = seed.repo(CORE, github_id=2), seed.covered(COVERED, github_id=2)
    asked = {"org": org, "wg": desk.scene.wg, "user": str(desk.scene.writer.id), "now": now}
    asked |= {"covered": COVERED, "other": OTHER, "core_id": core, "covered_id": covered}
    run_all(owner, OWNED, asked)
    quiet(migrated_db, *SEEDED)
    for repo, name, source in ((core, CORE, shown.CORE), (covered, COVERED, shown.COVERED)):
        measured("pulls.lives", store(desk, repo, name, source, monkeypatch), f"the slowest statement for {name}")
        kept = "SELECT count(*), count(task_id) FROM hub.pull_life WHERE repo_id = %s"
        assert owner.execute(kept, (repo,)).fetchone() == (CHANGED, CHANGED)
    due = desk.fleet.rows("SELECT repo_id FROM hub.pull_life_repo WHERE org_id = %s AND due_at <= %s", org, now)
    assert len(due) == DUE
    measured("pulls.lives", hold(desk, [row[0] for row in due], monkeypatch), f"the slowest statement for {DUE} holds")
    held = "SELECT count(*) FROM hub.pull_life_repo WHERE org_id = %s AND held_since IS NOT NULL"
    assert owner.execute(held, (org,)).fetchone() == (DUE,)
