"""U-HUB-ghmirror (timing, ADR-1191): every statement of the comparison of the hub's own reads with the mirror
(`agent_hub.ghmirror.reads`, ADR-2032 S8) stays within 100 ms on each single call, on a real PostgreSQL, at the volume
of the mirror's own timing test (`test_timing.py`: 2 000 repositories, 50 000 pull requests, 300 000 reasons of which
30 000 are open ties), with a full pass of `reads.PER_PASS` answers.

The job runs outside every request; its statements read by primary key only and hold no row lock, and each one is
bounded like a request's. Measured: each statement of `reads.STATEMENTS` and one whole `reads.compare` of a full pass,
each call, never an average, and the plan of each (by its key, no table read whole); the figures go to
`docs/platform/hub-call-inventory/F-PR2253.md`.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.ghmirror import facts, reads
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror import test_timing as mirror_timing
from tests.platform.hub.quiet import quiet

NOW = FIXED_NOW
PULLS = mirror_timing.PULLS
STEP = PULLS // (reads.PER_PASS // 2)
"""Half a pass are pull requests spread over the whole table, each with an open tie (the seed's open reasons are those
of every tenth pull request ID, and `STEP` is a multiple of ten), the other half repositories."""


def _pull(number: int) -> facts.PullFact:
    """A pull request's answer as `reads.fact_of` reads it: the seeded row's ID with another title (`projection`)."""
    sha = format(number, "040x")
    return facts.PullFact(
        number, (number - 1) // (PULLS // 50) + 1, number, "open", False, False, 5, "dev-one", f"feature-{number}",
        sha, None, "develop", sha, (1, 2), ("ci", "ready"), NOW, None, None, None, None, False, None, (),
        b"\x00" * 32, NOW,
    )  # fmt: skip


def _repository(number: int) -> facts.RepoFact:
    return facts.RepoFact(
        number, 70, "invented-org", f"invented-org/repo-{number}", False, False, False, "main", False, NOW
    )


def _pass() -> list[reads.Seen]:
    half = reads.PER_PASS // 2
    pulls = [reads.Seen(reads.FACTS, reads.PULL, NOW, _pull(n)) for n in range(STEP, STEP * half + 1, STEP)]
    step = mirror_timing.KNOWN_REPOS // half
    repositories = [
        reads.Seen(reads.FACTS, reads.REPOSITORY, NOW, _repository(n)) for n in range(step, step * half + 1, step)
    ]
    return [*pulls, *repositories]


@pytest.mark.timing
def test_every_statement_of_the_comparison_of_the_hubs_reads_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    mirror_timing._seed(owner, raw=False)
    quiet(migrated_db, *mirror_timing.SEEDED)
    items = _pass()
    assert len(items) == reads.PER_PASS
    pull_ids = sorted({item.fact.id for item in items if item.read == reads.PULL})
    repository_ids = sorted({item.repository_id for item in items})
    uses = mirror_timing._uses
    uses(writer, reads.REBUILDING, None, "gh_position_pkey")
    uses(writer, reads.PULLS, (pull_ids,), "gh_pull_pkey", "gh_sync_reason_open")
    uses(writer, reads.REPOSITORIES, (repository_ids,), "gh_repo_pkey")
    assert len(writer.execute(reads.PULLS, (pull_ids,)).fetchall()) == len(pull_ids)
    each_call = mirror_timing._each_call
    with writer.transaction(force_rollback=True):
        each_call("reads.REBUILDING", lambda: writer.execute(reads.REBUILDING).fetchone())
        each_call("reads.PULLS", lambda: writer.execute(reads.PULLS, (pull_ids,)).fetchall())
        each_call("reads.REPOSITORIES", lambda: writer.execute(reads.REPOSITORIES, (repository_ids,)).fetchall())
        each_call("reads.compare", lambda: reads.compare(writer, items))
    found = reads.compare(writer, items)
    assert found is not None
    by_read = {(item.seen.read, item.cause) for item in found}
    assert by_read == {(reads.PULL, reads.TIE), (reads.REPOSITORY, reads.EQUAL)}  # every tie read by its index
    assert set(reads.STATEMENTS) == {reads.REBUILDING, reads.PULLS, reads.REPOSITORIES}
    for label in ("reads.REBUILDING", "reads.PULLS", "reads.REPOSITORIES", "reads.compare"):
        print(f"slowest {mirror_timing.SLOWEST[label]:6.1f} ms  {label}")
