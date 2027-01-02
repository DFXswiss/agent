"""U-HUB-pulls-handoff (timing, ADR-1191 section 6): what a `pull_request` delivery writes of its pull request
(`agent_hub.pulls.handoff`), on a real PostgreSQL at the volume of `test_pulls_read_timing.py`: 50 repositories with
1,000 open pull requests each and 20 checks per head, and 500,000 changes.

Each of `CALLS` deliveries of a case is of another pull request and is committed: a new one (`INSERT`), one of the kept
pull request, one of another pull request of the number, an older one of that, and one of that with a field that cannot
be read. The last three leave the row without GitHub's IDs (ADR-1153).

No test judges a time (ADR-3753): the slowest hand-off of each case with its commit, and the slowest write of the row in
it, go to `tests/platform/hub/measured.py` as the row `WORK pulls.delivery_writes` of the list of the response times."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.pulls import handoff
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.test_pull_reader import pull_payload
from tests.platform.hub.pulls.test_pulls_read_timing import CHANGES, ORG, PULLS, REPOS, seed
from tests.platform.hub.quiet import quiet

WORK = "pulls.delivery_writes"
"""The row `WORK pulls.delivery_writes` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 200
NAME = "dfxswiss/repo-25"
NAMED = """
UPDATE hub.core_pull p SET node_id = 'PR_' || p.number, github_id = p.number FROM hub.core_repo r
WHERE r.id = p.repo_id AND r.org_id = %s AND r.full_name = %s
"""
"""GitHub's IDs of the repository's pull requests, which the seed leaves out."""
OTHER = 1_000_000
OLDER = "2026-11-21T11:00:00Z"
CASES: dict[str, tuple[int, int, dict[str, Any], bool]] = {
    "a new pull request": (PULLS + 1, 0, {}, True),
    "the kept pull request": (1, 0, {}, True),
    "another pull request of the number": (1 + CALLS, OTHER, {}, False),
    "an older delivery of another one": (1 + 2 * CALLS, OTHER, {"updated_at": OLDER}, False),
    "one of another one that cannot be read": (1 + 3 * CALLS, OTHER, {"updated_at": "yesterday"}, False),
}
"""Each case: its first number, what its ID differs by, what else its payload changes, and whether the row has IDs
after it."""


@pytest.mark.timing
def test_what_a_delivery_writes_of_its_pull_request_is_measured(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(owner, migrated_db, True, True)
    assert owner.execute(NAMED, (ORG, NAME)).rowcount == PULLS
    quiet(migrated_db, "hub.core_pull")
    volume = {
        table: owner.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0]  # type: ignore[index]
        for table in ("core_pull", "core_check", "core_pull_change", "core_pull_task")
    }
    print("rows:", volume)
    assert (volume["core_pull"], volume["core_pull_change"]) == (REPOS * PULLS, REPOS * PULLS * CHANGES)
    written: list[float] = []

    def timed(name: str) -> None:
        kept = getattr(handoff, name)

        def call(*args: Any, **values: Any) -> None:
            started = time.perf_counter()
            kept(*args, **values)
            written.append(time.perf_counter() - started)

        monkeypatch.setattr(handoff, name, call)

    timed("store_pull")
    timed("take_ids")
    seq = 0
    for case, (first, other, change, named) in CASES.items():
        written.clear()
        worst = 0.0
        for number in range(first, first + CALLS):
            seq += 1
            ids = {"id": number + other, "node_id": f"PR_{number + other}"}
            head = {"ref": f"feature-{number}", "sha": "b" * 40}
            payload = pull_payload(**{"number": number, "head": head, **ids, **change})
            payload["repository"] = {"full_name": NAME}
            started = time.perf_counter()
            with owner.transaction():
                reads = handoff.hand_off(owner, "pull_request", payload, seq, FIXED_NOW)
            worst = max(worst, time.perf_counter() - started)
            assert len(reads) == 1
        assert len(written) == CALLS
        measured(WORK, worst, f"a hand-off of {case} with its commit, the slowest of {CALLS}")
        measured(WORK, max(written), f"the write of its row, {case}, the slowest of {CALLS}")
        found = owner.execute(
            "SELECT count(*) FILTER (WHERE p.delivery_seq > %s), count(p.node_id), count(p.github_id) FROM"
            " hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.org_id = %s AND r.full_name = %s"
            " AND p.number BETWEEN %s AND %s",
            (seq - CALLS, ORG, NAME, first, first + CALLS - 1),
        ).fetchone()
        assert found == (CALLS, CALLS * named, CALLS * named), case
