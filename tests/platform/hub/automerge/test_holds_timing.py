"""U-HUB-automerge (timing, ADR-695 addendum of 2026-12-25, ADR-1191): the statement that reads the kept facts of a
whole report with the two holds (`hubfacts.kept_many`, `holds.FACTS`) runs within the maximum each time, the first call
included, on a real PostgreSQL over the volume of `test_hubdecide_timing.py` (50 repositories
with 1,000 open pull requests each).

The report is the largest a device may send (`LINKS`), and each of its pull requests costs the holds the most they can:
a wait for a person and `holds.NUMBERS_MAX` earlier pull requests, of which only the last is still open. Every hub
statement is also held to the maximum by `tests/platform/hub/statement_budget.py`."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import holds, hubfacts
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.automerge.test_hubdecide_timing import FINISHED, SEEDED, timed
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED
from tests.platform.hub.quiet import quiet

LINKS = 100
"""`maxItems` of contracts/api/device-auto-merge-attempts-post.request.json."""
LAST = 1000
"""The highest number of a repository of the seed: the named pull requests end with it, and it alone stays open."""
HELD = """
UPDATE hub.core_pull SET state = 'closed'
  WHERE org_id = %(org)s AND number > %(last)s - %(named)s AND number < %(last)s;
INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at) SELECT id, org_id, 'dev-one', now()
  FROM hub.core_pull WHERE org_id = %(org)s AND number <= %(last)s - %(named)s;
UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object('after_pulls',
  (SELECT jsonb_agg(n ORDER BY n) FROM generate_series(%(last)s - %(named)s + 1, %(last)s) n))
  WHERE org_id = %(org)s
"""


@pytest.mark.timing
def test_the_holds_of_the_largest_report_are_read_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene.org), "wg": str(scene.wg), "user": scene.reader.id, "now": hub.clock()}
    values |= {"last": LAST, "named": holds.NUMBERS_MAX}
    for statement in (*SEED.split(";"), *FINISHED.split(";"), *HELD.split(";")):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    # the seed's facts carry the time of the reader's newest change; the updates above are one more
    owner.execute(
        "UPDATE hub.core_pull_facts f SET source_read_at = GREATEST(p.read_at, p.changed_at)"
        " FROM hub.core_pull p WHERE p.repo_id = f.repo_id AND p.number = f.number AND p.org_id = %s",
        (str(scene.org),),
    )
    rows = owner.execute(
        "SELECT i.wg_id::text, i.epoch, i.tag FROM (SELECT DISTINCT ON (repo_id, number) id, repo_id, number"
        " FROM hub.core_pull_task WHERE org_id = %s AND number <= %s ORDER BY repo_id, number, id) t"
        " JOIN hub.pr_involvement i ON i.id = t.id ORDER BY t.number, t.repo_id LIMIT %s",
        (str(scene.org), LAST - holds.NUMBERS_MAX, LINKS),
    ).fetchall()
    keys = [(str(wg), int(epoch), str(tag)) for wg, epoch, tag in rows]
    assert len(set(keys)) == LINKS
    quiet(migrated_db, *SEEDED, "hub.pull_person_wait")
    now = hub.clock()
    measured: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        for name, records in (("the largest report", False), ("the largest report, records", True)):
            started = time.perf_counter()
            found = hubfacts.kept_many(connection, keys, now, records=records)
            first = time.perf_counter() - started
            assert len(found) == LINKS
            assert all(holds.held(kept.facts) == (True, True, False) for kept in found.values())
            print("ms the first call of", name, round(first * 1000, 1))
            measured[name] = [
                first,
                *timed(lambda records=records: hubfacts.kept_many(connection, keys, now, records=records)),
            ]
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [value for value in durations if value >= BOUND_SECONDS] for name, durations in measured.items()}
    assert not any(over.values()), over
