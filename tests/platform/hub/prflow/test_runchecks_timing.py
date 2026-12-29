"""U-HUB-prflow run_checks (timing, ADR-1191): every statement of the job `prflow.run_checks` stays within 100 ms on
each single call, on a real PostgreSQL, at the volume `test_cistatus_timing._seed` makes: `PULLS` open pull requests and
`CLOSED` closed ones with `RUNS` dispatched runs on every head. Beside it `hub.core_run_check` holds the check run of
one run of every head, of which `FOLLOWED` still say that their run goes, and the mirror two check runs of the App on
each with their stored deliveries, of which those of the newest twice `FOLLOWED` heads have not ended.

Measured, each call and never an average: a page of the open pull requests (`_PAGE`), the runs without a check run of a
page (`_NEW`), the core repositories (`_REPOS`), the check runs to follow (`_OPEN`, by `core_run_check_open`), the late
ends in a window of the check runs (`_WINDOW`, `_LATE`, by the primary key), the check run of an unclear creation
(`checkrun.ORPHAN`), the entries of the App that no row names (`_STRAY`), and the store of what GitHub shows
(`_KEEP`)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.dfx_app import display
from agent_hub.mergepolicy import inputs
from agent_hub.prflow import checkrun, cistatus, runchecks, store
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.prflow.test_cistatus_timing import CLOSED, ORG, PULLS, RUNS, SEEDED, SHA, _each_call, _seed
from tests.platform.hub.quiet import quiet

FOLLOWED = 500
"""Check runs that say their run goes: more than run at once in all core repositories together."""


def _shown(owner: psycopg.Connection[Any], repo: Any, clock: FixedClock) -> None:
    now = clock()
    owner.execute(
        "INSERT INTO hub.core_run_check (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, state,"
        " conclusion, posted_at) SELECT %s, n * 10 + 1, %s, " + SHA + ", 1, 'ci', n,"
        " CASE WHEN n > %s THEN 'in_progress' ELSE 'completed' END, CASE WHEN n > %s THEN NULL ELSE 'success' END,"
        " %s FROM generate_series(1, %s::integer) AS n",
        (repo, ORG, PULLS + CLOSED - FOLLOWED, PULLS + CLOSED - FOLLOWED, now, PULLS + CLOSED),
    )
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
        " conclusion, owner, fact_digest, seq, as_of, written_at, source) SELECT n * 10 + k, 70, " + SHA + ", 'ci',"
        " n, %s, 'dfx-agent', 'in_progress', NULL, 'invented-org', sha256(n::text::bytea), 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s::integer) AS n, generate_series(1, 2) AS k",
        (display.app()[0], now, now, PULLS + CLOSED),
    )
    owner.execute(
        "UPDATE hub.gh_check_run SET seq = 10000000 + id,"
        " status = CASE WHEN id > %s THEN 'in_progress' ELSE 'completed' END,"
        " conclusion = CASE WHEN id > %s THEN NULL ELSE 'success' END",
        ((PULLS + CLOSED - 2 * FOLLOWED) * 10,) * 2,
    )
    owner.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, headers, body, size, digest,"
        " received_at) SELECT c.seq, 'invented-' || c.seq, gen_random_uuid(), 'check_run', '{}', b.body,"
        " octet_length(b.body), sha256(b.body), %s FROM hub.gh_check_run c CROSS JOIN LATERAL (SELECT"
        """ convert_to('{"check_run": {"output": "' || repeat(md5(c.id::text), 300) || '", "external_id": "' ||"""
        """ (c.id / 10 * 10 + 1) || ':1"}}', 'UTF8') AS body) b""",
        (now,),
    )


@pytest.mark.timing
def test_every_statement_of_the_job_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo = _seed(owner, clock)
    _shown(owner, repo, clock)
    quiet(migrated_db, *SEEDED, "hub.core_run_check", "hub.gh_check_run", "hub.github_delivery_raw")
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

    [(listed, _org, _name)] = fetched(runchecks._REPOS, {})
    _each_call("the core repositories", lambda: fetched(runchecks._REPOS, {}))
    due = {"repos": [listed], "now": now, "silent": now, "limit": runchecks.PAGE}
    assert len(fetched(runchecks._OPEN, due)) == runchecks.PAGE
    plan = " ".join(str(row[0]) for row in writer.execute("EXPLAIN " + runchecks._OPEN, due).fetchall())
    assert "core_run_check_open" in plan
    _each_call("check runs to follow", lambda: fetched(runchecks._OPEN, due))

    owner.execute(
        "UPDATE hub.core_run_check SET failure = 'no_end', conclusion = 'cancelled' WHERE state = 'completed'"
        " AND run_id <= %s",
        (runchecks.SCAN * 10 + 1,),
    )
    owner.execute("ANALYZE hub.core_run_check")
    for label, run in (("first", 10), ("middle", (PULLS + CLOSED) * 5)):  # the first check run is of the run 11
        window = {"repo": repo, "run": run, "limit": runchecks.SCAN, "now": now}
        assert fetched(runchecks._WINDOW, window) == [(repo, run + (runchecks.SCAN - 1) * 10 + 1)]
        for statement in (runchecks._WINDOW, runchecks._LATE):
            plan = " ".join(str(row[0]) for row in writer.execute("EXPLAIN " + statement, window).fetchall())
            assert "core_run_check_pkey" in plan
        _each_call(f"end of the {label} window", lambda window=window: fetched(runchecks._WINDOW, window))  # type: ignore[misc]
        # every check run of the first window waits for its late end, the worst there is
        assert len(fetched(runchecks._LATE, window)) == (runchecks.SCAN if label == "first" else 0)
        _each_call(f"late ends of the {label} window", lambda window=window: fetched(runchecks._LATE, window))  # type: ignore[misc]

    orphan = {"repository": 70, "owner": "invented-org", "sha": f"{7:040x}", "name": "ci", "repo": repo}
    orphan |= {"app": display.app()[0], "ended": True, "run": 71, "attempt": 1, "conclusion": "success"}
    assert fetched(checkrun.ORPHAN, orphan) == [(72, True)]
    _each_call("the check run of an unclear creation", lambda: fetched(checkrun.ORPHAN, orphan))

    stray = {"app": display.app()[0], "light": cistatus.CONTEXT, "own": display.OWN_PREFIX, "limit": runchecks.PAGE}
    stray |= {"settled": now, "tried": []}
    assert len(fetched(runchecks._STRAY, stray)) == runchecks.PAGE
    _each_call("the entries no row names", lambda: fetched(runchecks._STRAY, stray))

    counter = iter(range(1, 10_000))

    def kept() -> None:
        timed.add(runchecks._KEEP)
        number = next(counter)
        said = {"repo": repo, "run": number * 10 + 1, "org": ORG, "sha": f"{number:040x}", "attempt": 2, "name": "ci"}
        said |= {"ident": number, "state": "in_progress", "conclusion": None, "posted": now, "tries": 1}
        said |= {"next": now + timedelta(seconds=30), "failure": "held:unreachable"}
        with writer.transaction():
            writer.execute(runchecks._KEEP, said)

    _each_call("what GitHub shows", kept)
    assert timed == set(runchecks.STATEMENTS)
