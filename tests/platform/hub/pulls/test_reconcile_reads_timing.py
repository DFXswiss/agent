"""U-HUB-pulls-reconcile (timing, ADR-1191 section 6): the statements that read the stored pull requests for the
reconciliation and for a read of GitHub (`agent_hub.pulls.store`), on a real PostgreSQL at a volume like production's.

The volume is the one of `test_pulls_read_timing.py`: 50 repositories with 1,000 open pull requests each, two review
comments per pull request, 20 checks per head, the facts and the decision of each, and 500,000 changes. One repository
has 5,000 merged ones with their review comments beside its open ones, of which a delivery took the IDs of 1,000.

No test judges a time (ADR-3753): the slowest of `CALLS` calls of each statement goes to
`tests/platform/hub/measured.py` as the row `WORK pulls.reconcile_reads` of the list of the response times."""

from __future__ import annotations

import time
from collections.abc import Callable, Sized
from dataclasses import replace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.pulls import store
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.test_pulls_read_timing import CHANGES, COMMENTS, LEFT, ORG, PULLS, REPOS, V7, seed
from tests.platform.hub.quiet import quiet

WORK = "pulls.reconcile_reads"
"""The row `WORK pulls.reconcile_reads` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 200
NAME, NUMBER = "dfxswiss/repo-25", 500
ENDED, TIMES = "dfxswiss/repo-27", 5
"""The repository with `TIMES` merged pull requests to each open one; a delivery took the IDs of the first `PULLS`."""
MERGED = f"""
INSERT INTO hub.core_pull
SELECT r.* FROM hub.core_pull p CROSS JOIN generate_series(1, {TIMES}) k
CROSS JOIN LATERAL jsonb_populate_record(p, jsonb_build_object('id', {V7}, 'number', p.number + k * {PULLS},
  'state', 'merged', 'merged_at', p.updated_at, 'closed_at', p.updated_at, 'decision_hold', NULL,
  'unidentified_since', CASE WHEN k = 1 THEN p.updated_at END)) r
WHERE p.repo_id = %(repo)s
"""
REVIEWED = COMMENTS.strip().removesuffix(";") + f" AND p.repo_id = %(repo)s AND p.number > {PULLS}"


def _slowest(connection: psycopg.Connection[Any], call: Callable[[], Sized], what: str) -> int:
    """Hand the slowest of `CALLS` calls to the list, each in a transaction that is rolled back; the size of one."""
    worst, size = 0.0, 0
    for _ in range(CALLS):
        with connection.transaction(force_rollback=True):
            started = time.perf_counter()
            size = len(call())
            worst = max(worst, time.perf_counter() - started)
    measured(WORK, worst, f"{what}, {size} found, the slowest of {CALLS}")
    return size


@pytest.mark.timing
def test_the_stored_rows_a_reconciliation_and_a_read_look_at_are_measured(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    seed(owner, migrated_db, True, True)
    ids = dict(
        owner.execute(
            "SELECT full_name, id FROM hub.core_repo WHERE org_id = %s AND full_name = ANY(%s)",
            (ORG, [NAME, LEFT, ENDED]),
        ).fetchall()
    )
    for statement in (MERGED, REVIEWED):
        owner.execute(statement, {"repo": ids[ENDED], "org": ORG, "now": FIXED_NOW})
    owner.execute("ANALYZE hub.core_pull, hub.core_review")
    quiet(migrated_db, "hub.core_pull", "hub.core_review")
    volume = {
        table: owner.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0]  # type: ignore[index]
        for table in ("core_pull", "core_review", "core_check", "core_pull_change")
    }
    print("rows:", volume)
    pulls = (REPOS + TIMES) * PULLS
    assert (volume["core_pull"], volume["core_pull_change"]) == (pulls, REPOS * PULLS * CHANGES)
    bases = ("develop", "staging", "main")
    repo = store.Repo(UUID(str(ids[NAME])), ORG, NAME, None, "develop", None, "ok", 60, None, bases)
    left = replace(repo, id=UUID(str(ids[LEFT])), full_name=LEFT)
    ended = replace(repo, id=UUID(str(ids[ENDED])), full_name=ENDED)
    taken = [row for row in store.stored_pulls(owner, ended, records=True).values() if row.state != "open"]
    assert (len(taken), sum(row.unidentified for row in taken)) == (TIMES * PULLS, PULLS)

    def before() -> Sized:
        found = store._before(owner, repo, NUMBER)
        assert found is not None
        return [found]

    found = {
        "every one": _slowest(owner, lambda: store.stored_pulls(owner, repo, records=True), "_stored of a repository"),
        "red heads": _slowest(
            owner, lambda: store.stored_pulls(owner, left, records=True), "_stored with the status of a heavy check"
        ),
        "ended": _slowest(
            owner, lambda: store.stored_pulls(owner, ended, records=True), "_stored with the ended ones of a repository"
        ),
        "one": _slowest(
            owner, lambda: store.stored_pulls(owner, repo, records=True, number=NUMBER), "_stored of one pull request"
        ),
        "before": _slowest(owner, before, "_before, the locked row"),
        "identity": _slowest(owner, lambda: [store.identity_of(owner, repo.id, NUMBER)], "identity_of"),
    }
    sizes = {"every one": PULLS, "red heads": PULLS, "ended": (1 + TIMES) * PULLS, "one": 1, "before": 1, "identity": 1}
    assert found == sizes
