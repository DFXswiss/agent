"""U-HUB-prflow live (timing, ADR-1191 section 6): the two statements by which a marked start of the light checks
chooses its workflows (`agent_hub.prflow.live._kept_runs`), on a real PostgreSQL: `live.LIFECYCLE` for a first start
and `live.DETAILS` for the second one after a time limit, which names the workflows that passed, still run or ran twice.

The volume: `PULLS` open pull requests with the hub's facts of their heads, several times what a core repository has.
Each keeps `WORKFLOWS` workflows per list, far more than a head has, the most names of helper jobs
(`check_details.HELPERS`) and `TEXT` further characters that do not compress, so a row's facts lie outside the row.

No test judges a time (ADR-3753): the slowest of `CALLS` calls of each statement goes to
`tests/platform/hub/measured.py` as the row `WORK prflow.kept_runs` of the list of the response times. The answer and
the plan are checked: both read one row by an index."""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import check_details
from agent_hub.automerge.rules import checks
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import live, plan
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.prflow.test_cistatus_timing import ORG
from tests.platform.hub.quiet import quiet

WORK = "prflow.kept_runs"
"""The row `WORK prflow.kept_runs` of the list of the response times (`measured-work.csv` names this test)."""
CALLS = 200
PULLS, WORKFLOWS, TEXT = 20_000, 30, 2_048


def _paths(kind: str) -> list[str]:
    return [f"{live.WORKFLOWS}{kind}-{number:02d}.yml" for number in range(WORKFLOWS)]


def _files(*kinds: str) -> set[str]:
    return {path.removeprefix(live.WORKFLOWS) for kind in kinds for path in _paths(kind)}


FACTS: dict[str, Any] = {
    "fork": False,
    check_details.KEY: {
        "time_limit": [1],
        "helpers": [f"helper-{number:03d}" for number in range(check_details.HELPERS)],
        check_details.PASSED: _paths("passed"),
        check_details.RUNNING: _paths("running"),
        check_details.RETRIED: _paths("retried"),
    },
    checks.LIFECYCLE_OPEN: {
        "read": True,
        "missing": _paths("missing"),
        "running": _paths("going"),
        "ran": _paths("ran"),
    },
}


def _seed(owner: psycopg.Connection[Any], clock: FixedClock) -> UUID:
    now, repo = clock(), UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        (repo, ORG),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature',"
        " lpad(to_hex(n), 40, '0'), %s, %s, 'draft', true, false, false, %s, 'reconcile'"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, now, now, now, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'develop', %s::jsonb || jsonb_build_object("
        "'text', (SELECT string_agg(md5(n || '-' || k), '') FROM generate_series(1, %s::integer) AS k)), true, %s, %s"
        " FROM generate_series(1, %s::integer) AS n",
        (repo, ORG, Jsonb(FACTS), TEXT // 32, now, now, PULLS),
    )
    return repo


@pytest.mark.timing
def test_the_kept_runs_of_a_marked_start_are_read_by_index_at_production_volume(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo, number = _seed(owner, clock), PULLS // 2
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.core_pull_facts")
    head = f"{number:040x}"
    first = {plan.RECORDS: "true"}
    again = {**first, "reason": plan.TIME_LIMIT}
    for name, statement, kind, detail in (
        ("LIFECYCLE", live.LIFECYCLE, "ci_dispatch", first),
        ("DETAILS", live.DETAILS, "ci_recover", again),
    ):
        row = (None, repo, number, head, kind, None, detail)  # as `live._PENDING` answers it
        took: list[float] = []
        for _ in range(CALLS):
            started = time.perf_counter()
            kept = live._kept_runs(writer, row)
            took.append(time.perf_counter() - started)
        if name == "LIFECYCLE":
            assert set(live._ran(kept)) == _files("ran", "going")
        else:
            assert set(live._kept_going(kept)) == _files("passed", "running")
            assert set(live._kept_going(kept, further=True)) == _files("passed", "running", "retried")
        explained = writer.execute("EXPLAIN " + statement, (repo, number, head)).fetchall()
        lines = "\n".join(str(line) for (line,) in explained)
        print(lines)
        assert "Seq Scan" not in lines, lines
        measured(WORK, max(took), f"live.{name}, {PULLS:,} kept facts, {WORKFLOWS} workflows a list, {CALLS} calls")
