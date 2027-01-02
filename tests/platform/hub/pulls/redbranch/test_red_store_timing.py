"""ADR-1191 section 6 for the reads of the lists the judge of the red branches makes (`redbranch.store.KNOWN` and
`ENTRIES`), on a real PostgreSQL.

The volume: `REPOS` repositories whose two branches with lists have both lists with `ROWS` rows each, more than the
longest list there is, and `GONE` rows more that left each of them. Once every tenth row does not pass, and once every
row is too old, as when no run renewed any for three days. One pass of the job reads all of them in one statement.

No test judges a time (ADR-3753): each call goes to `tests/platform/hub/measured.py` as the row `WORK pulls.red_entries`
of the list of the response times."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.pulls.lists import mark
from agent_hub.pulls.redbranch import store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

WORK = "pulls.red_entries"
CALLS = 10
REPOS, ROWS, GONE = 5, 1500, 500
LISTS = 4 * REPOS
FILE = "7" * 40
_BRANCHES = (
    "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, lists_sha)"
    " SELECT gen_random_uuid(), org_id, id, b, %(now)s, repeat('a', 40), repeat('a', 40)"
    " FROM hub.core_repo, unnest(ARRAY['develop', 'staging']) b WHERE org_id = %(org)s"
)
_LISTS = (
    "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
    " SELECT org_id, repo_id, name, l, l || '.csv', %(file)s, %(now)s, %(mark)s, %(now)s"
    " FROM hub.core_branch, unnest(ARRAY['test-results', 'response-times']) l WHERE org_id = %(org)s"
)
_ROWS = (
    "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, result, maximum,"
    " gone_at) SELECT org_id, repo_id, branch, list, 'GET /v1/volume/' || k, 'run',"
    " %(now)s - make_interval(hours => CASE WHEN k %% 10 = 0 THEN 100 ELSE 10 END), 12.5,"
    " CASE WHEN list = 'test-results' THEN 'pass' END, CASE WHEN list = 'response-times' THEN 500.0 END,"
    " CASE WHEN k > %(rows)s THEN %(now)s END"
    " FROM hub.core_list, generate_series(1, %(every)s) AS k WHERE org_id = %(org)s"
)


@pytest.mark.timing
def test_the_rows_of_the_lists_are_read_at_volume(
    pool: Any, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    org = uuid7()
    values = {"org": org, "now": FIXED_NOW, "file": FILE, "mark": mark(FILE), "rows": ROWS, "every": ROWS + GONE}
    with statement_budget.fixture_setup("lists"):
        for number in range(REPOS):
            owner.execute(
                "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
                (uuid7(), org, f"dfxswiss/volume-{number}", FIXED_NOW),
            )
        for statement in (_BRANCHES, _LISTS, _ROWS):
            owner.execute(statement, values)
        quiet(migrated_db, "hub.core_repo", "hub.core_branch", "hub.core_list", "hub.core_list_row")
    with pool.connection() as connection:
        branches = connection.execute(
            "SELECT id, org_id, repo_id, name FROM hub.core_branch WHERE org_id = %s", (org,)
        ).fetchall()
        ids = [row[0] for row in branches]
        for later, failing in ((timedelta(), ROWS // 10), (timedelta(hours=72), ROWS)):
            asked = store.judging(branches, FIXED_NOW + later) | {"files": [FILE], "marks": [mark(FILE)]}
            for _ in range(CALLS):
                started = time.perf_counter()
                known = connection.execute(store.KNOWN, (ids,)).fetchall()
                measured(WORK, time.perf_counter() - started, "KNOWN")
                assert len(known) == LISTS
                started = time.perf_counter()
                rows = connection.execute(store.ENTRIES, asked).fetchall()
                measured(WORK, time.perf_counter() - started, f"ENTRIES, {len(rows)} rows do not pass")
                assert len(rows) == LISTS * failing
