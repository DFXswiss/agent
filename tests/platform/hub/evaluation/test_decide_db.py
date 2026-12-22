"""U-HUB-evaluation on PostgreSQL (KONZEPT E-93 points 4 to 6, ADR-1869 part 1): the job `evaluation.decide` with a
real pool on the migrated schema - the stored rows of open pull requests with and without kept facts, the verdict CHECK
on real data, the hub-wide gate `merge_criteria`, a history version on a verdict change and none on a pass that changes
only the times, and the end batch on a pull request that is no longer open.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.features import E93_AGENT_DB_AUTHORITY, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy.inputs import KEY, config_subset
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW, REPOS, feature_facts

APP = REPOS[1]
ORG = UUID("01930000-0000-7000-8000-000000000002")
OPEN_WITH_FACTS, OPEN_WITHOUT, CLOSED = 7, 8, 9
ALL_ON = (E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB)


@pytest.fixture(autouse=True)
def fresh_position() -> Iterator[None]:
    decide._after[0] = decide.FIRST
    yield
    decide._after[0] = decide.FIRST


def _facts() -> dict[str, Any]:
    facts = feature_facts(APP, change_class="tests")
    data = dataclasses.asdict(facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    data["head_at"] = format_time(facts.head_at)
    data["merge_methods"] = list(facts.merge_methods or ())
    data[KEY] = {"config": config_subset(APP.config()), "release_gate": None}
    return data


def _seed(owner: psycopg.Connection[Any]) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, %s, 'ok', 60, false)",
        (repo, ORG, APP.name.lower(), NOW - timedelta(days=1)),  # the reader keeps the name in lower case
    )
    for number, state in ((OPEN_WITH_FACTS, "open"), (OPEN_WITHOUT, "open"), (CLOSED, "closed")):
        owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
            " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', false, %s, 'develop', 'feature/x', %s, %s, %s,"
            " %s, 'merge_ready', true, true, false, %s, 'reconcile')",
            (
                uuid7(),
                ORG,
                repo,
                number,
                state,
                HEAD,
                NOW - timedelta(hours=2),
                NOW - timedelta(hours=2),
                None if state == "open" else NOW - timedelta(hours=1),
                NOW - timedelta(minutes=5),
            ),
        )
    # the trigger `core_pull_changed` sets `changed_at` from `read_at`; the facts were built after it
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s)",
        (repo, OPEN_WITH_FACTS, ORG, HEAD, Jsonb(_facts()), NOW - timedelta(minutes=1), NOW - timedelta(minutes=1)),
    )
    # a decision of the pull request that closed since, still live
    owner.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, verdict, blockers, rule_version,"
        " assessed_at) VALUES (%s, %s, %s, %s, 'blocked', '{review2}', %s, %s)",
        (repo, CLOSED, ORG, HEAD, engine.VERSION, NOW - timedelta(hours=3)),
    )
    return repo


def _context(pool: Any, clock: FixedClock, *features: str) -> Any:
    switches = Switches("dev", frozenset(features))
    return SimpleNamespace(config=SimpleNamespace(features=switches), pool=pool, clock=clock)


def _rows(owner: psycopg.Connection[Any], repo: UUID) -> dict[int, tuple[Any, ...]]:
    found = owner.execute(
        "SELECT number, head_sha, assessed_sha, verdict, blockers, rule_version, assessed_at, facts_built_at"
        " FROM hub.core_pull_decision WHERE repo_id = %s",
        (repo,),
    ).fetchall()
    return {int(row[0]): tuple(row[1:]) for row in found}


def _versions(owner: psycopg.Connection[Any], number: int) -> int:
    row = owner.execute(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull_decision'"
        " AND (row_key ->> 'number')::integer = %s",
        (number,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_the_job_stores_decisions_keeps_versions_and_ends_the_ended(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    repo = _seed(owner)
    clock = FixedClock(NOW)
    counted = decide.sweep(_context(hub_pool, clock, *ALL_ON))
    assert (counted.pop("merge"), counted.pop("ended"), sum(counted.values())) == (1, 1, 1)
    rows = _rows(owner, repo)
    assert rows[OPEN_WITH_FACTS][:5] == (HEAD, HEAD, "merge", [], engine.VERSION)
    assert rows[OPEN_WITH_FACTS][5:] == (NOW, NOW - timedelta(minutes=1))
    without = rows[OPEN_WITHOUT]
    assert (without[0], without[1], without[4]) == (HEAD, None, engine.VERSION)
    assert without[2] not in ("merge", "person")
    assert without[3]  # the missing facts block
    assert rows[CLOSED][2:4] == ("ended", [])
    assert _versions(owner, CLOSED) == 1  # the end overwrote the live decision: its old row is kept
    assert _versions(owner, OPEN_WITH_FACTS) == 0

    # the verdict CHECK holds on the stored rows: a `merge` with a blocker or another head is refused
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "UPDATE hub.core_pull_decision SET blockers = '{checks}' WHERE repo_id = %s AND number = %s",
            (repo, OPEN_WITH_FACTS),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "UPDATE hub.core_pull_decision SET assessed_sha = %s WHERE repo_id = %s AND number = %s",
            ("b" * 40, repo, OPEN_WITH_FACTS),
        )
    with pytest.raises(psycopg.errors.CheckViolation):  # a `merge` without an assessed head
        owner.execute(
            "UPDATE hub.core_pull_decision SET assessed_sha = NULL WHERE repo_id = %s AND number = %s",
            (repo, OPEN_WITH_FACTS),
        )

    # a later pass on the same data changes only the times: no version
    clock.advance(60)
    decide.sweep(_context(hub_pool, clock, *ALL_ON))
    assert _rows(owner, repo)[OPEN_WITH_FACTS][5] == NOW + timedelta(seconds=60)
    assert (_versions(owner, OPEN_WITH_FACTS), _versions(owner, OPEN_WITHOUT), _versions(owner, CLOSED)) == (0, 0, 1)

    # the owner's switch merge_criteria_hub off: the executor refuses every request, so the decision is no `merge`
    clock.advance(60)
    counted = decide.sweep(_context(hub_pool, clock, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR))
    assert counted.get("merge", 0) == 0
    gated = _rows(owner, repo)[OPEN_WITH_FACTS]
    assert gated[1:4] == (HEAD, "blocked", [engine.CRITERIA])
    assert _rows(owner, repo)[OPEN_WITHOUT][3][0] == engine.CRITERIA
    assert _versions(owner, OPEN_WITH_FACTS) == 1  # the verdict changed: the merge decision is kept

    # the pull request closes: the end batch ends its decision, the other open one stays live
    owner.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s AND number = %s",
        (NOW, repo, OPEN_WITH_FACTS),
    )
    clock.advance(60)
    assert decide.sweep(_context(hub_pool, clock, *ALL_ON)).get("ended") == 1
    rows = _rows(owner, repo)
    assert rows[OPEN_WITH_FACTS][1:4] == (None, "ended", [])
    assert rows[OPEN_WITHOUT][2] != "ended"
    assert _versions(owner, OPEN_WITH_FACTS) == 2
