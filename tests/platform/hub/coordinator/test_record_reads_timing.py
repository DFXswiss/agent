"""U-HUB-coordinator (timing, ADR-1191): the coordinator's reads of the review records while `records_decide` is on
(docs/platform/pull-request-records.md, "With the record deciding"; ADR-1468 and ADR-1476 with the records) - the
candidates of the carry-over and of a scoped Review 1 (`carry.RECORD_CANDIDATES`) and the earlier records with merge
blockers a scope names (`scope.RECORD_FINDINGS`), and the reader pass's tasks of the carry-over with the
judgements that name a record counted (`carry.RECORD_DUE`, through `carry.due`) - each below 100 ms in every one of
`CALLS` calls on a real PostgreSQL, measured with the wait for the pool's connection, beside `RECORDS` review records
of other pull requests of the same repository with their review rows. The first two read the records of one pull
request by `pull_record_by_pull` and each review row by `core_review_record`; `RECORD_DUE` is the plan of `_DUE`
with one more filter on each task's own driver state, and `carry.due` reads the candidates of a due task as above.
The sweep's whole read of a pull request (`store.facts`), which names the last clean record of each run by a second read
of the candidates (`store.reviewed_of`, ADR-3099) and proves its base unchanged from GitHub's deliveries
(`basehold.HELD`), stays below 100 ms with all of its statements together, beside `EVENTS` events of other pull requests
and with a pull request text of GitHub's greatest length in every delivery."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import review2_fallback
from agent_hub.coordinator import carry, machine, scope, store
from agent_hub.db.pool import transaction
from agent_hub.features import RECORDS_DECIDE, Switches
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_carry import GITHUB_PULL, GITHUB_REPO, _delivered
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    _checks,
    _now,
    _on,
    _pull,
    _session,
    _sweep,
)
from tests.platform.hub.coordinator.test_coordinator_timing import _timed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

RECORDS = 200_000
"""Review records of other pull requests of the measured pull request's repository, each with its review row."""
HEADS = 40
"""Earlier heads of the measured pull request, each with a clean Review 1 record and a Review 2 record with merge
blockers: more than a scope names (`scope.FINDINGS_MAX`)."""
EVENTS = 200_000
"""Events of other pull requests of the same repository in the mirror."""
TEXT = "x" * 65_536
"""The longest text GitHub takes for a pull request: each delivery holds it."""
_MIRROR = (
    "hub.gh_pull",
    "hub.gh_pull_event",
    "hub.github_delivery_raw",
    "hub.gh_sync_reason",
    "hub.pull_record_comparison",
)
"""The tables `basehold.HELD` reads beside the listed repositories and branches."""
_EVENTS = (
    "INSERT INTO hub.gh_pull_event (id, pull_id, owner, repository_id, number, action, at, detail, written_at, source)"
    " SELECT gen_random_uuid(), %s + 1 + n / 50, 'invented-org', %s, 5000 + n / 50, 'synchronize',"
    " %s - make_interval(secs => n), lpad(to_hex(n), 40, '0'), now(), 'import' FROM generate_series(1, %s::int) n"
)
_RECORDS = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    " passes, models, blockers, todos, hints) SELECT gen_random_uuid(), t.org_id, t.wg_id, %s, %s + (n / 2) * %s,"
    " 'review', lpad(to_hex(n / 2), 40, '0'), gen_random_uuid(), t.id, %s - make_interval(secs => %s - n),"
    " 1 + n %% 2, 1, ARRAY['model-a', 'model-a'], (n %% 2) * 2, 0, 0 FROM hub.task t,"
    " generate_series(%s::int, %s::int) n WHERE t.id = %s"
)
"""Review records of the pull request `number + (n / 2) * step` at the head `n / 2`, for `n` from `lo` to `hi`: run 1
clean and run 2 with two merge blockers per head, the newest last."""
_REVIEWS = (
    "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author, at,"
    " read_at) SELECT gen_random_uuid(), x.org_id, x.repo_id, x.number, x.id, x.run, x.head_sha, CASE WHEN"
    " x.blockers > 0 THEN 'defects' ELSE 'no_defect' END, x.blockers, 'dev-one', x.at, x.at FROM hub.pull_record x"
    " WHERE x.repo_id = %s AND x.kind = 'review'"
)
"""The review row of each review record, as `agent_hub.records.store.decide_review` writes it."""
_COMPARED = (
    "INSERT INTO hub.pull_record_comparison (org_id, repo_id, number, head_sha, run, reviewed_head, record_id, reason,"
    f" new_base, base_kept, at) SELECT x.org_id, x.repo_id, x.number, CASE WHEN x.number = {NUMBER} THEN %s"
    " ELSE repeat('e', 40) END, x.run, x.head_sha, x.id, 'own_change', repeat('6', 40), true, x.at"
    " FROM hub.pull_record x WHERE x.repo_id = %s AND x.kind = 'review'"
    f" AND (x.number <> {NUMBER} OR x.head_sha = %s) AND x.head_sha <> %s"
)
"""A comparison per review record of the other pull requests, and the two of the measured pull request's present head
with its newest reviewed head, as `agent_hub.pulls.review_carry.keep` writes them."""


@pytest.mark.timing
def test_the_coordinator_s_reads_of_the_records_stay_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = _on(ops)
    repo = _pull(ops, task)
    now = _now(ops)
    # the machine observed the head, and the driver state keeps judgements of comments from before the activation:
    # while the records decide the task is due again (`RECORD_DUE`, a really due task)
    _session(ops, session, "working")
    _sweep(ops, now)
    stale = [machine.Carry(run, "carried", "b" * 40, 300 + run, store.in_ms(now), "tree", "1" * 40) for run in (1, 2)]
    with transaction(ops.hub.pool) as connection:
        assert carry.keep(connection, UUID(task), HEAD, stale, now)
    # the measured pull request's earlier heads (step 0), then the other pull requests' records (step 1)
    owner.execute(_RECORDS, (repo, NUMBER, 0, now, 2 * HEADS + 2, 2, 2 * HEADS + 1, task))
    owner.execute(_RECORDS, (repo, NUMBER + 1000, 1, now, RECORDS, 0, RECORDS - 1, task))
    owner.execute(_REVIEWS, (repo,))
    [(count,)] = owner.execute("SELECT count(*) FROM hub.pull_record WHERE repo_id = %s", (repo,)).fetchall()
    assert count == RECORDS + 2 * HEADS  # the volume is there before the measurement
    quiet(migrated_db, "hub.pull_record", "hub.core_review", "hub.core_pull")
    pool, repo_id, head, since = ops.hub.pool, UUID(repo), "f" * 40, now - timedelta(days=1)

    def candidates() -> None:
        with transaction(pool) as connection:
            assert set(carry.candidates(connection, repo_id, NUMBER, head, "dev-one", records=True)) == {1}

    def findings() -> None:
        with transaction(pool) as connection:
            assert len(scope.record_findings(connection, repo_id, NUMBER, head, since)) == scope.FINDINGS_MAX

    def tasks() -> None:
        with transaction(pool) as connection:
            [item], _after = carry.due(connection, records=True)  # due: its judgements name comments
            assert [found.run for found in item.runs] == [1]  # the clean Review 1 record of an earlier head

    def kept() -> None:
        return None

    _timed(
        (
            ("RECORD_CANDIDATES", candidates, kept),
            ("RECORD_FINDINGS", findings, kept),
            ("RECORD_DUE", tasks, kept),
        )
    )

    # the measured pull request's Review 2 records are clean too: the sweep names the newest record of each run
    owner.execute(
        "UPDATE hub.core_review SET result = 'no_defect', defects = 0 WHERE repo_id = %s AND number = %s",
        (repo, NUMBER),
    )
    # the longest way: the Review 2 record names the fallback's model, so the pull request's fallback is read as well
    owner.execute(
        "UPDATE hub.core_review SET model = 'model-a', model_read = true WHERE repo_id = %s AND number = %s"
        " AND run = 2",
        (repo, NUMBER),
    )
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: "model-b")
    monkeypatch.setattr(carry, "_fallback", lambda _repo, _base: "model-a")
    read = review2_fallback.for_pull

    def for_pull(*args: Any) -> bool:
        read(*args)
        return True

    monkeypatch.setattr(review2_fallback, "for_pull", for_pull)
    # the deliveries of every earlier head and of the present one, and the facts of the present head
    start = now - timedelta(days=2)
    for n in range(1, HEADS + 1):
        action = "opened" if n == 1 else "synchronize"
        _delivered(ops, repo, action, start + timedelta(minutes=n), head=f"{n:040x}", text=TEXT)
    _delivered(ops, repo, "synchronize", start + timedelta(minutes=HEADS + 1), head=HEAD, text=TEXT)
    owner.execute(_EVENTS, (GITHUB_PULL, GITHUB_REPO, now, EVENTS))
    # the reader's comparisons: of the present head with the newest reviewed one, and of the other pull requests
    owner.execute(_COMPARED, (HEAD, repo, f"{HEADS:040x}", "f" * 40))
    quiet(migrated_db, *_MIRROR)
    _checks(ops, repo, "pending", built=now, more={"changes_requested": False})
    records = Switches("local", frozenset({RECORDS_DECIDE}))

    def facts() -> None:
        with transaction(pool) as connection:
            found = store.facts(connection, UUID(task), records, now)
        assert found is not None
        assert [reviewed and reviewed[0] for reviewed in found[0].reviewed] == [f"{HEADS:040x}"] * 2

    _timed((("facts (reviewed_of)", facts, kept),))
