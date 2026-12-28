"""U-HUB-prflow run_checks (timing, ADR-1191): every statement of the job `prflow.run_checks` stays within 100 ms on
each single call, on a real PostgreSQL, at the volume `test_cistatus_timing._seed` makes: `PULLS` open pull requests and
`CLOSED` closed ones with `RUNS` dispatched runs on every head. Beside it `hub.core_run_check` holds the check run of
one run of every head, of which `FOLLOWED` still say that their run goes, and the mirror two check runs of the App on
each.

Measured, each call and never an average: a page of the open pull requests (`_PAGE`), the runs without a check run of a
page (`_NEW`), the check runs to follow (`_OPEN`, by `core_run_check_open`), the check run of an unclear creation
(`checkrun.ORPHAN`), and the store of a write, of a failed one and of a question (`_SENT`, `_FAILED`, `_ASKED`)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.dfx_app import display
from agent_hub.mergepolicy import inputs
from agent_hub.prflow import checkrun, runchecks, store
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.prflow.test_cistatus_timing import CLOSED, ORG, PULLS, RUNS, SEEDED, SHA, _each_call, _seed
from tests.platform.hub.quiet import quiet

FOLLOWED = 500
"""Check runs that say their run goes: more than run at once in all core repositories together."""


def _shown(owner: psycopg.Connection[Any], repo: Any, clock: FixedClock) -> None:
    now = clock()
    owner.execute(
        "INSERT INTO hub.core_run_check (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, state,"
        " conclusion, posted_at, ask_at) SELECT %s, n * 10 + 1, %s, " + SHA + ", 1, 'ci', n,"
        " CASE WHEN n > %s THEN 'in_progress' ELSE 'completed' END, CASE WHEN n > %s THEN NULL ELSE 'success' END,"
        " %s, %s FROM generate_series(1, %s::integer) AS n",
        (repo, ORG, PULLS + CLOSED - FOLLOWED, PULLS + CLOSED - FOLLOWED, now, now, PULLS + CLOSED),
    )
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
        " conclusion, owner, fact_digest, seq, as_of, written_at, source) SELECT n * 10 + k, 70, " + SHA + ", 'ci',"
        " n, %s, 'dfx-agent', 'in_progress', NULL, 'invented-org', sha256(n::text::bytea), 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, 2) AS k",
        (display.app()[0], now, now, PULLS + CLOSED),
    )


@pytest.mark.timing
def test_every_statement_of_the_job_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo = _seed(owner, clock)
    _shown(owner, repo, clock)
    quiet(migrated_db, *SEEDED, "hub.core_run_check", "hub.gh_check_run")
    now, timed = clock(), set()

    def fetched(statement: str, params: dict[str, Any]) -> list[Any]:
        timed.add(statement)
        return writer.execute(statement, params).fetchall()

    first = {"repo": store.FIRST[0], "number": store.FIRST[1], "limit": runchecks.PAGE}
    for label, params in (("first", first), ("middle", {**first, "repo": repo, "number": PULLS // 2})):
        page = fetched(runchecks._PAGE, params)
        assert len(page) == runchecks.PAGE
        _each_call(f"{label} page", lambda params=params: fetched(runchecks._PAGE, params))  # type: ignore[misc]
        asked: dict[str, Any] = {
            "repos": [row[0] for row in page],
            "numbers": [row[1] for row in page],
            "policy": inputs.KEY,
        }
        asked |= {"since": now - runchecks.RECENT, "now": now}
        assert len(fetched(runchecks._NEW, asked)) == runchecks.PAGE * (RUNS - 1)  # one of each head has its own
        _each_call(f"runs of the {label} page", lambda asked=asked: fetched(runchecks._NEW, asked))  # type: ignore[misc]

    due = {"now": now, "limit": runchecks.PAGE}
    assert len(fetched(runchecks._OPEN, due)) == runchecks.PAGE
    plan = " ".join(str(row[0]) for row in writer.execute("EXPLAIN " + runchecks._OPEN, due).fetchall())
    assert "core_run_check_open" in plan
    _each_call("check runs to follow", lambda: fetched(runchecks._OPEN, due))

    orphan = {"repository": 70, "owner": "invented-org", "sha": f"{7:040x}", "name": "ci", "repo": repo}
    orphan |= {"app": display.app()[0], "ended": False}
    assert fetched(checkrun.ORPHAN, orphan) == [(72,)]
    _each_call("the check run of an unclear creation", lambda: fetched(checkrun.ORPHAN, orphan))

    counter = iter(range(1, 10_000))

    def kept(statement: str) -> None:
        timed.add(statement)
        number = next(counter)
        said = {"repo": repo, "run": number * 10 + 1, "org": ORG, "sha": f"{number:040x}", "attempt": 2, "name": "ci"}
        said |= {"ident": number, "state": "in_progress", "conclusion": None, "now": now, "ask": now, "tries": 1}
        said |= {"next": now + timedelta(seconds=30), "failure": "held:unreachable", "gone": False}
        with writer.transaction():
            writer.execute(statement, said)

    def asked_again() -> None:
        timed.add(runchecks._ASKED)
        with writer.transaction():
            writer.execute(runchecks._ASKED, (now, repo, next(counter) * 10 + 1))

    _each_call("a sent check run", lambda: kept(runchecks._SENT))
    _each_call("a failed write", lambda: kept(runchecks._FAILED))
    _each_call("a question", asked_again)
    assert timed == set(runchecks.STATEMENTS)
