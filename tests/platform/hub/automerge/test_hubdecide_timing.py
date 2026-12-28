"""U-HUB-automerge (timing, ADR-695 section 10 point 9, ADR-1191): the two statements the hub's own decision of finished
links adds (`hubdecide._FINISHED_PULLS`, `_LINKS_OF`) run within 100 ms each time in the hub's process, also the first
cold call after the seed, on a real PostgreSQL, over
the volume of the core pull requests' own timing test (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50
repositories with 1,000 open pull requests each, 500,000 changes, about 303,000 task links of 2,000 tasks), with kept
facts for every pull request, a quarter of them finished by the reader's rows (12,500, far more than are ever open), and
an involvement and a link for every task link.

Each of `CALLS` calls - every finished pull request, the pull requests of one build, and then with only 50 and with no
finished pull request among the 50,000 open ones (the usual state, served by the partial index `core_pull_finished`,
migration `20261222215219_core_pull_finished`), and with the switch `hub_self_merge` the same for the finished drafts
(`hubdecide._FINISHED_DRAFTS`, `core_pull_finished_draft`) and the pull requests whose Review 2 follows the merge
(`hubdecide._REVIEWED_ONCE`, `core_pull_review1_clean`) - is timed around the hub's own
call (`hubdecide._candidates`, both statements) and asserted below 100 ms, and every hub statement of the test, the
first cold one included, is held to 100 ms by `tests/platform/hub/statement_budget.py`; the maximum, 99th percentile and
median
are printed only as an aid for reports. The rest of the decision is the report's own (`store.prefetch`, `store.decide`),
whose statements the report route's timing tests measure (`test_merge_orders_timing.py`)."""

from __future__ import annotations

import itertools
import time
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import hubdecide, hubfacts, selfmerge
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, SEEDED_PULLS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED, V7
from tests.platform.hub.quiet import quiet

CALLS = 200
WARM = 20
FINISHED = f"""
UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = true,
  review2_result = 'no_defect' WHERE org_id = %(org)s AND number %% 4 = 0;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', '{{"heavy_rows": "success"}}'::jsonb, true,
  %(now)s - (p.number %% 300) * interval '1 second', GREATEST(p.read_at, p.changed_at)
FROM hub.core_pull p WHERE p.org_id = %(org)s;
INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)
SELECT ct.id, %(wg)s, 1, left(md5(ct.id::text) || md5(ct.task_id::text), 42) || 'A', ct.task_id, %(user)s, 'asked',
  repeat('A', 379), ct.at, ct.at
FROM hub.core_pull_task ct WHERE ct.org_id = %(org)s;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT wg_id, epoch, tag, task_id, {V7}, created_at FROM hub.pr_involvement WHERE wg_id = %(wg)s
ON CONFLICT DO NOTHING
"""
SEEDED = (*SEEDED_PULLS, "hub.core_pull_facts", "hub.pr_involvement", "hub.pr_link")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""


def timed(call: Any) -> list[float]:
    for _ in range(WARM):
        call()
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        call()
        durations.append(time.perf_counter() - started)
    return durations


def role(owner: psycopg.Connection[Any], scene_: Any, wanted: str) -> None:
    """The role of the person all tasks of the seed belong to: `timing_links.LINKS` names the organization's own ID as
    their owner."""
    owner.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', %s, 0)"
        " ON CONFLICT (org_id, principal_id) DO UPDATE SET role = EXCLUDED.role",
        (str(scene_.org), str(scene_.org), wanted),
    )


def of_a_member(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """What waits for a person (`hubdecide.BY_ADMIN`): 1,000 finished pull requests of a member, far more than ever wait
    at once - each is asked whose it is, and none is found. The other finished ones are none afterwards."""
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number > 80",
        (str(scene_.org),),
    )
    role(owner, scene_, "member")
    quiet(database, "hub.core_pull", "hub.org_member")
    with hub.pool.connection() as connection:
        assert hubdecide._candidates(connection, now, None) == []
        measured["1,000 of a member"] = timed(lambda: hubdecide._candidates(connection, now, None))
    role(owner, scene_, "admin")


def reviewed_once(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """Review 2 follows the merge: 12,500 pull requests with a clean Review 1 are read as well (`_REVIEWED_ONCE`), by a
    rule of every repository for everyone's pull requests or for those of admins, twice: while Review 2 has defects in
    all but one per repository, and while none has a Review 2, a red check or another base than the rule's, so all
    qualify. Where none is an admin's, the statement then asks of as many as it may (`hubdecide.ASKED_LIMIT`; without
    that bound it took up to 105 ms)."""
    org = str(scene_.org)
    for state, qualifying in (("few without defects in Review 2", 50), ("none with a Review 2", 12_500)):
        if state == "none with a Review 2":
            owner.execute(
                "UPDATE hub.core_pull SET review2_on_head = false, review2_result = NULL, ci = 'success',"
                " base = 'develop' WHERE org_id = %s AND number %% 4 = 0",
                (org,),
            )
            quiet(database, "hub.core_pull")
        found = owner.execute(
            "SELECT count(*) FROM hub.core_pull WHERE org_id = %s AND state = 'open' AND review1_on_head"
            " AND review1_result = 'no_defect' AND ci <> 'failure' AND base = 'develop'"
            " AND (review2_on_head AND review2_result = 'defects') IS NOT TRUE",
            (org,),
        ).fetchone()
        assert found == (qualifying,)
        of_each_rule(owner, hub, now, scene_, state=state, measured=measured)


def of_each_rule(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    state: str,
    measured: dict[str, list[float]],
) -> None:
    """`_REVIEWED_ONCE` under each rule and role, and its plan: the facts are read by their key alone, never all fresh
    ones from the newest build on, which cost 34 ms in the median where few qualify (#3304)."""
    org = str(scene_.org)
    for pulls_of, person in (("all", "admin"), ("all", "member"), ("admins", "admin"), ("admins", "member")):
        role(owner, scene_, person)
        owner.execute(
            "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)"
            " SELECT org_id, lower(full_name), 'develop', 'review1', %s, now() FROM hub.core_repo WHERE org_id = %s"
            " ON CONFLICT (org_id, repo, base) DO UPDATE SET pulls = EXCLUDED.pulls",
            (pulls_of, org),
        )
        owner.execute("ANALYZE hub.core_merge_rule")
        with hub.pool.connection() as connection:
            assert bool(hubdecide._candidates(connection, now, None)) is (person == "admin")
            name = f"every clean Review 1 of one {person}, a rule for {pulls_of}, {state}"
            measured[name] = timed(lambda connection=connection: hubdecide._candidates(connection, now, None))
        rows = owner.execute(
            "EXPLAIN " + hubdecide._REVIEWED_ONCE.replace("{pulls}", ""),
            {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S), "limit": hubdecide.SCAN_LIMIT},
        ).fetchall()
        plan = "\n".join(row[0] for row in rows)
        assert "core_pull_review1_clean" in plan
        [(read, key)] = [
            (line, following) for (line,), (following,) in itertools.pairwise(rows) if " on core_pull_facts" in line
        ]
        assert "Index Scan using core_pull_facts_pkey" in read, plan
        assert "Index Cond" in key, plan
        assert "repo_id = " in key, plan
        assert "number = " in key, plan


def under_old_statistics(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """`_REVIEWED_ONCE` while the statistics say that no fact is fresh and all are, with 2,500 pull requests: the index
    on `built_at` looks cheapest then and cost up to 512.5 ms (#3323). Only a table this small shows it."""
    org = str(scene_.org)
    role(owner, scene_, "member")
    owner.execute(
        "UPDATE hub.core_pull SET review1_on_head = number <= 50, review1_result = 'no_defect',"
        " review2_on_head = false, review2_result = NULL, ci = 'success', base = 'develop' WHERE org_id = %s",
        (org,),
    )
    with database.admin() as admin:
        admin.execute("ALTER TABLE hub.core_pull_facts SET (autovacuum_enabled = false)")
        admin.execute("DELETE FROM hub.core_pull_facts WHERE org_id = %s AND number > 50", (org,))
        admin.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day' WHERE org_id = %s", (org,))
        admin.execute("VACUUM (FULL, ANALYZE) hub.core_pull_facts")
    quiet(database, "hub.core_pull", "hub.org_member")
    owner.execute("UPDATE hub.core_pull_facts SET built_at = built_at + interval '1 day' WHERE org_id = %s", (org,))
    values = {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S), "limit": hubdecide.SCAN_LIMIT}
    fresh = owner.execute("SELECT count(*) FROM hub.core_pull_facts WHERE built_at >= %(fresh)s", values).fetchone()
    assert fresh == (2_500,)
    rows = owner.execute("EXPLAIN " + hubdecide._REVIEWED_ONCE.replace("{pulls}", ""), values).fetchall()
    plan = "\n".join(row[0] for row in rows)
    assert "core_pull_facts_pkey" in plan
    assert "core_pull_facts_built" not in plan, plan
    with hub.pool.connection() as connection:
        connection.execute("DISCARD PLANS")  # the plans of the states before
        assert hubdecide._candidates(connection, now, None) == []
        measured["2,500 clean Review 1 under old statistics"] = timed(
            lambda: hubdecide._candidates(connection, now, None)
        )


@pytest.mark.timing
def test_the_statement_of_the_hubs_decision_stays_below_100_ms(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene_.org), "wg": str(scene_.wg), "user": scene_.reader.id, "now": hub.clock()}
    for statement in (*SEED.split(";"), *FINISHED.split(";")):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)
    now = hub.clock()
    # the hub merges only an admin's pull request: the seed's tasks belong to one person
    role(owner, scene_, "admin")
    pulls = [
        (repo, number)
        for repo, number in owner.execute(
            "SELECT repo_id, number FROM hub.core_pull WHERE org_id = %s AND number %% 4 = 0 ORDER BY number LIMIT 5",
            (str(scene_.org),),
        ).fetchall()
    ]
    measured: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        found = hubdecide._candidates(connection, now, None)
        assert len(found) == hubdecide.DECIDE_PER_PASS  # the seed's links are found: the statement does its work
        measured["every finished pull request"] = timed(lambda: hubdecide._candidates(connection, now, None))
        assert hubdecide._candidates(connection, now, pulls)
        measured["the pull requests of one build"] = timed(lambda: hubdecide._candidates(connection, now, pulls))
    of_a_member(owner, hub, now, scene_, database=migrated_db, measured=measured)
    # the usual state of production: few or no finished pull requests among many open ones (Review 2 of #2083 at
    # aa7aca36: without the partial index `core_pull_finished` the statement read every open pull request then)
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number <> 4",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        assert hubdecide._candidates(connection, now, None)  # one finished pull request per repository is left
        measured["few finished pull requests (50)"] = timed(lambda: hubdecide._candidates(connection, now, None))
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number = 4", (str(scene_.org),)
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        assert hubdecide._candidates(connection, now, None) == []
        measured["no finished pull request"] = timed(lambda: hubdecide._candidates(connection, now, None))
    plan = owner.execute(
        "EXPLAIN " + hubdecide._FINISHED_PULLS.replace("{pulls}", ""),
        {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S), "limit": hubdecide.SCAN_LIMIT},
    ).fetchall()
    assert "core_pull_finished" in "\n".join(row[0] for row in plan)  # the partial index, not a scan of every row
    # the switch `hub_self_merge`: the finished drafts are read as well, 12,500 of them, then one per repository
    monkeypatch.setattr(selfmerge, "_BOUND", [True])
    owner.execute(
        "UPDATE hub.core_pull SET draft = true, review2_result = 'no_defect' WHERE org_id = %s AND number %% 4 = 0",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        hubdecide._candidates(connection, now, None)
        measured["every finished draft"] = timed(lambda: hubdecide._candidates(connection, now, None))
        measured["the drafts of one build"] = timed(lambda: hubdecide._candidates(connection, now, pulls))
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number <> 4",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        measured["few finished drafts (50)"] = timed(lambda: hubdecide._candidates(connection, now, None))
    plan = owner.execute(
        "EXPLAIN " + hubdecide._FINISHED_DRAFTS.replace("{pulls}", ""),
        {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S), "limit": hubdecide.SCAN_LIMIT},
    ).fetchall()
    assert "core_pull_finished_draft" in "\n".join(row[0] for row in plan)
    reviewed_once(owner, hub, now, scene_, database=migrated_db, measured=measured)
    under_old_statistics(owner, hub, now, scene_, database=migrated_db, measured=measured)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
