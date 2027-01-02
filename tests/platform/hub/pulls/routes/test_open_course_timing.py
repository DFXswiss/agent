"""U-HUB-open-course (timing, ADR-1191, ADR-1516 section 17): the course of the open pull requests at its full volume.

50 repositories with 900 open pull requests each and 1,000 that ended within the 30 days of the chart, half of the open
ones and every ended one with a task of 20 people in three workgroups. One repository holds 50,000 more that ended long
before that, in the stored times and in the hub's own rows, and the table of the lines those of 200 reaches no member
has any more. Measured (`tests/platform/hub/measured.py`), the slowest of each:

- every statement of the job `pulls.course`: the first count, which stores the times of 45,000 pull requests, the next
  one with nothing changed, and the one of a new slot, which writes every line;
- `GET /v1/orgs/{org}/pulls/open-history` with `form=3` through the hub app: the longest window for everybody and for
  one person, `CALLS` times each.

The time of each whole pass, which no request waits for, is printed beside its slowest statement.

The test says what the answers hold; the list of the response times judges the figures."""

from __future__ import annotations

import time
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.pulls import course, history, shown
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.routes.test_open_history_timing import CALLS, LINKS, PEOPLE, measure, run_all
from tests.platform.hub.pulls.routes.test_pull_overview_timing import PULLS, REPOS, SEED, SETTING, V7, counted
from tests.platform.hub.quiet import quiet

OPEN = REPOS * (PULLS - PULLS // 10)
ENDED = 1000
LONG_ENDED = 50_000
FORMER = 200
LONG = "(SELECT %(now)s::timestamptz - interval '100 days' - n * interval '5 minutes' AS at) x"
LIVES = f"""
INSERT INTO hub.pull_life_repo (repo_id, org_id, read_at, due_at, counted_at)
SELECT r.id, %(org)s, %(now)s, %(now)s::timestamptz + interval '1 day', %(now)s
FROM hub.core_repo r WHERE r.org_id = %(org)s;
INSERT INTO hub.pull_life (repo_id, number, org_id, created_at, opened, closed, ended_at, release, stored_at)
SELECT r.id, 100000 + n, %(org)s, x.at, ARRAY[x.at], ARRAY[x.at + interval '2 days'], x.at + interval '2 days', false,
  %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(1, {LONG_ENDED}) n CROSS JOIN LATERAL {LONG}
WHERE r.org_id = %(org)s AND r.full_name = 'example-org/repo-1';
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, closed_at, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, 100000 + n, 'Pull ' || n, 'author', false, ARRAY['label'], 'closed', 'develop',
  'feature-' || n, repeat('b', 40), x.at, x.at + interval '2 days', x.at + interval '2 days', 'success', 'waiting',
  true, false, false, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {LONG_ENDED}) n CROSS JOIN LATERAL {LONG}
WHERE r.org_id = %(org)s AND r.full_name = 'example-org/repo-1';
INSERT INTO hub.pull_course_line (org_id, reach, who, age, points, stored_at)
SELECT %(org)s, gen_random_uuid(), 'none', a.age, array_fill(1, ARRAY[{course.SLOTS}]), %(now)s
FROM generate_series(1, {FORMER}) CROSS JOIN (VALUES ('all'), ('24h'), ('3d'), ('7d')) a(age);
INSERT INTO hub.pull_life (repo_id, number, org_id, created_at, opened, closed, ended_at, release, task_id, stored_at)
SELECT r.id, {PULLS} + n, %(org)s, x.at, ARRAY[x.at], ARRAY[x.at + interval '2 days'], x.at + interval '2 days', false,
  (SELECT t.id FROM hub.task t WHERE t.org_id = %(org)s ORDER BY t.id OFFSET (n %% {PEOPLE}) LIMIT 1), %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(1, {ENDED}) n
CROSS JOIN LATERAL (SELECT %(now)s::timestamptz - (3 + n %% 26) * interval '1 day' AS at) x WHERE r.org_id = %(org)s;
ANALYZE hub.pull_life_repo, hub.pull_life, hub.core_pull, hub.pull_course_line
"""
SEEDED = (
    *("hub.core_repo", "hub.core_pull", "hub.task", "hub.core_pull_task"),
    *("hub.pull_life", "hub.pull_life_repo", "hub.pull_course_line"),
)


def job(desk: Desk, monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    """One pass of the job, which shows another course; the slowest run of its statements."""
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    began = time.monotonic()
    assert timing.owned("job", "pulls.course", course.run_job)(desk.hub.app.state.hub) == 1
    print(f"pulls.course, the whole pass, {what}: {time.monotonic() - began:.1f} s")
    kept = [one for one in figures.snapshot().statements if one.owner == "job pulls.course"]
    for one in sorted(kept, key=lambda one: one.largest, reverse=True)[:5]:
        print(f"  {one.largest * 1000:5.1f} ms of {one.count}: {one.shape.text[:120]!r}")
    measured("pulls.course", max(one.largest for one in kept), f"the slowest statement of {what}")


@pytest.mark.timing
def test_the_course_and_every_statement_of_its_job_are_measured_at_volume(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    now, org = desk.hub.clock(), desk.scene.org
    run_all(owner, SEED, {"org": org, "now": now})
    run_all(owner, LINKS, {"org": org, "now": now, "wg": desk.scene.wg})
    run_all(owner, LIVES, {"org": org, "now": now})
    quiet(migrated_db, *SEEDED)
    assert desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING}).status_code == 200
    pulls = counted(owner, migrated_db, org, now)

    job(desk, monkeypatch, "the first count")
    assert owner.execute("SELECT count(*) FROM hub.pull_life").fetchone() == (OPEN + REPOS * ENDED + LONG_ENDED,)
    former = "SELECT count(*) FROM hub.pull_course_line l, hub.pull_course c WHERE l.reach <> ALL(c.reaches)"
    assert owner.execute(former).fetchone() == (0,)

    desk.hub.clock.advance(history.SLOT_SECONDS)
    now = desk.hub.clock()
    owner.execute("UPDATE hub.core_repo SET read_at = %s WHERE org_id = %s", (now, org))
    owner.execute("UPDATE hub.pull_life_repo SET counted_at = %s", (now - timedelta(minutes=2),))
    with owner.transaction():
        shown.settle(owner, UUID(str(org)), now, worked=pulls)
    quiet(migrated_db, "hub.pull_life", "hub.pull_course_line")
    job(desk, monkeypatch, "a new slot")

    reader = desk.scene.reader.browser
    base = f"/v1/orgs/{org}/pulls/open-history?days=30&form=3"
    everybody = reader.get(base).json()
    assert everybody["state"] == "ready"
    assert len(everybody["points"]) in (course.SLOTS, course.SLOTS + 1)
    assert everybody["points"][-1]["open"] == OPEN
    found = owner.execute(
        "SELECT owner_id FROM hub.task WHERE org_id = %s AND wg_id = %s ORDER BY id LIMIT 1", (org, desk.scene.wg)
    ).fetchone()
    assert found is not None
    person = f"{base}&person={found[0]}&age=24h"
    mine = reader.get(person).json()
    assert mine["state"] == "ready"
    assert any(point["open"] for point in mine["points"])
    for what, query in {"everybody": base, "one person and an age": person}.items():
        slowest = max(measure(partial(reader.get, query)))
        print(f"open-history form=3, {what}: {slowest * 1000:.1f} ms")
