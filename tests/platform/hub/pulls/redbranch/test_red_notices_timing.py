"""U-HUB-red-notices (timing, ADR-1191 section 6): the statements of the notices of a red phase (ADR-4979,
`agent_hub.pulls.redbranch.notices`) on a real PostgreSQL at a volume like production's.

The volume: the 50 repositories with 1,000 open pull requests each, 2,000 tasks and 300,000 task links of the core pull
requests' own timing test (`test_pulls_read_timing.py`), `MEMBERS` members of the organization, `PHASES` ended red
phases per branch with two causes and both notices, and a row in `hub.notification` for `READERS` people per notice,
more than 500,000 in all. The measured phase is open with a cause of every kind, each naming the most pull requests a
cause may name.

No test judges a time (ADR-3753): the slowest of `CALLS` calls of each statement goes to
`tests/platform/hub/measured.py` as the row `WORK pulls.red_notices` of the list of the response times."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.notifications import rules
from agent_hub.pulls.notification_kinds import BRANCH_RED
from agent_hub.pulls.redbranch import notices
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, V7
from tests.platform.hub.pulls.test_core_handoff import ORG
from tests.platform.hub.quiet import quiet

WORK = "pulls.red_notices"
"""The row `WORK pulls.red_notices` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 50
MEMBERS, ADMINS = 200, 10
PHASES, READERS, PULLS = 70, 25, 200
PERSON = "('01a2742e-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid"
PEOPLE_SEED = f"""
INSERT INTO hub.principal (id, kind, created_at)
SELECT {PERSON}, 'user', %(now)s FROM generate_series(1, {MEMBERS}) n UNION ALL SELECT %(org)s, 'user', %(now)s;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT %(org)s, {PERSON}, 'user', CASE WHEN n <= {ADMINS} THEN 'admin' ELSE 'member' END, 0
FROM generate_series(1, {MEMBERS}) n UNION ALL SELECT %(org)s, %(org)s, 'user', 'member', 0
"""
"""The people, and as one member more the owner of every task of `SEED`, whose ID is the organization's."""
RED_SEED = f"""
INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks, ended_at, green_sha)
SELECT {V7}, %(org)s, b.id, %(now)s, repeat('a', 40), ARRAY['ci'], %(now)s, repeat('b', 40)
FROM hub.core_branch b CROSS JOIN generate_series(1, {PHASES}) WHERE b.org_id = %(org)s;
INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, ended_at, entries, entries_total,
  first_red_sha, last_good_sha, unjudged, pulls, pulls_unnamed)
SELECT {V7}, %(org)s, e.id, k, 'failed_check', %(now)s, %(now)s, '[]', 0, repeat('a', 40), repeat('b', 40), 0,
  ARRAY[1, 2, 3], 0 FROM hub.core_branch_red e CROSS JOIN unnest(ARRAY['code', 'rows']) k;
INSERT INTO hub.core_branch_notice (red_id, side, org_id, at, ref, state, attempts, tried_at)
SELECT e.id, s, %(org)s, %(now)s, e.id || ':code:dfxswiss/repo:develop', 'sent', 1, %(now)s
FROM hub.core_branch_red e CROSS JOIN unnest(ARRAY['red', 'green']) s;
INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at, read_at)
SELECT {V7}, {PERSON}, 'branch.' || o.side, %(org)s, o.ref, %(now)s, %(now)s
FROM hub.core_branch_notice o CROSS JOIN generate_series(1, {READERS}) n;
INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks)
SELECT %(red)s, %(org)s, b.id, %(now)s, repeat('c', 40), ARRAY['ci'] FROM hub.core_branch b
JOIN hub.core_repo r ON r.id = b.repo_id WHERE r.full_name = 'dfxswiss/repo-25' AND b.name = 'develop';
INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, entries, entries_total, first_red_sha,
  last_good_sha, unjudged, pulls, pulls_unnamed)
SELECT {V7}, %(org)s, %(red)s, k, 'failed_check', %(now)s, '[]', 0, repeat('c', 40), repeat('b', 40), 0,
  ARRAY(SELECT generate_series((i - 1) * {PULLS} + 1, i * {PULLS})), 0
FROM unnest(ARRAY['code', 'rows', 'infrastructure', 'unclear']) WITH ORDINALITY AS kinds(k, i)
"""
SEEDED = (
    "hub.core_repo",
    "hub.core_branch",
    "hub.core_pull",
    "hub.task",
    "hub.org_member",
    "hub.core_branch_red",
    "hub.core_branch_red_cause",
    "hub.core_branch_notice",
    "hub.notification",
)


def _slowest(connection: psycopg.Connection[Any], call: Callable[[], Sequence[Any]], what: str) -> int:
    """Hand the slowest of `CALLS` calls to the list, each in a transaction that is rolled back; the rows of one."""
    worst, rows = 0.0, 0
    for _ in range(CALLS):
        with connection.transaction(force_rollback=True):
            started = time.perf_counter()
            rows = len(call())
            worst = max(worst, time.perf_counter() - started)
    measured(WORK, worst, f"{what}, the slowest of {CALLS}")
    return rows


@pytest.mark.timing
def test_the_statements_of_a_notice_are_measured_at_production_volume(
    pool: Any, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    org, red, now = UUID(ORG), uuid7(), FIXED_NOW
    known = {"org": org, "user": org, "now": now, "red": red}
    for statement in (PEOPLE_SEED + ";" + SEED + ";" + RED_SEED).split(";"):
        if statement.strip() and "INTO hub.core_pull_change" not in statement:  # no statement here reads the changes
            owner.execute(statement, known if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)
    [(rows,)] = owner.execute("SELECT count(*) FROM hub.notification").fetchall()
    assert rows >= 500_000
    with pool.connection() as connection:
        with connection.transaction():
            notices.opened(connection, red, now)
        [(repo, ref)] = connection.execute(
            "SELECT b.repo_id, n.ref FROM hub.core_branch_notice n JOIN hub.core_branch_red e ON e.id = n.red_id"
            " JOIN hub.core_branch b ON b.id = e.branch_id WHERE n.red_id = %s",
            (red,),
        ).fetchall()

        def asked(query: str, params: dict[str, Any]) -> Callable[[], Sequence[Any]]:
            return lambda: connection.execute(query, params).fetchall()

        about = {"red": red, "every": False}
        claim = {"now": now, "before": now - notices.AGAIN, "last": notices.ATTEMPTS + 1}
        claim |= {"left": now - notices.OWN, "reds": [red], "sides": [notices.RED], "tried_reds": [], "tried_sides": []}
        mine = (red, notices.RED, 1, now)
        connection.execute(
            "UPDATE hub.core_branch_notice SET attempts = 1, tried_at = %s WHERE red_id = %s", (now, red)
        )
        held = _slowest(connection, lambda: connection.execute(notices._MINE, mine).fetchall(), "_MINE")
        connection.execute("UPDATE hub.core_branch_notice SET attempts = 0, tried_at = NULL WHERE red_id = %s", (red,))
        people = {"org": org, "repo": repo, "red": red}
        [(branch,)] = connection.execute("SELECT branch_id FROM hub.core_branch_red WHERE id = %s", (red,)).fetchall()
        order, free = notices._ORDER, notices._FREE

        def frames() -> Sequence[Any]:
            rows = rules.branch_rows(connection, BRANCH_RED, ref)
            rules.tell_rows(connection, rules.with_counts(connection, rows))
            return rows

        found = {
            "_ORDER": _slowest(connection, lambda: connection.execute(order, (branch,)).fetchall(), "_ORDER"),
            "_FREE": _slowest(connection, lambda: connection.execute(free, (now, branch)).fetchall(), "_FREE"),
            "_ABOUT": _slowest(connection, asked(notices._ABOUT, about), "_ABOUT"),
            "every": _slowest(connection, asked(notices._ABOUT, about | {"every": True}), "_ABOUT with every cause"),
            "_RESPONSIBLE": _slowest(connection, asked(notices._RESPONSIBLE, people), "_RESPONSIBLE"),
            "_CLAIM": _slowest(connection, asked(notices._CLAIM, claim), "_CLAIM"),
            "_MINE": held,
            "rows": _slowest(connection, lambda: rules.branch_rows(connection, BRANCH_RED, ref), "branch_rows"),
            "frames": _slowest(connection, frames, "branch_rows and tell_rows, all statements of one notice together"),
        }
    told = ADMINS + 1
    one = dict.fromkeys(("_ORDER", "_FREE", "_ABOUT", "every", "_CLAIM", "_MINE"), 1)
    assert found == one | {"_RESPONSIBLE": told, "rows": told, "frames": told}
