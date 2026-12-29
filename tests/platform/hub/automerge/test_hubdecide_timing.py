"""U-HUB-automerge (timing, ADR-695 section 10 point 9, ADR-1191): the two statements the hub's own decision of finished
links adds (`hubdecide._FINISHED_PULLS`, `_LINKS_OF`) run within 100 ms each time in the hub's process, also the first
cold call after the seed, on a real PostgreSQL, over
the volume of the core pull requests' own timing test (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50
repositories with 1,000 open pull requests each, 500,000 changes, about 303,000 task links of 2,000 tasks), with kept
facts for every pull request, a quarter of them finished by the reader's rows (12,500, far more than are ever open), and
an involvement and a link for every task link.
First the links' tables have no statistics (`without_statistics`): `_LINKS_OF` and `_LIVE_OF` alone, the first call of
each included, and their plans, a probe by key into each table.

Each of `CALLS` calls - every finished pull request, the pull requests of one build, every finished pull request while
the hub leaves the links of 1,000 of them alone (`left_alone`) and while every link of one holds a handed attempt whose
request is open (`hubdecide._ENDED_ATTEMPT`), and then with only 50 and with no
finished pull request among the 50,000 open ones (the usual state, served by the partial index `core_pull_finished`,
migration `20261222215219_core_pull_finished`), and with the switch `hub_self_merge` the same for the finished drafts
(`hubdecide._FINISHED_DRAFTS`, `core_pull_finished_draft`) and the pull requests whose Review 2 follows the merge
(`hubdecide._REVIEWED_ONCE`, `core_pull_review1_clean`) - is timed around the hub's own
call (`hubdecide._candidates` as a pass calls it, `swept`: its statements of the pull requests, `_LINKS_OF` and
`_LIVE_OF`) and asserted below 100 ms - also with `hubdecide.LIVE_LIMIT` live attempts asked and `DUE_LIMIT` due pull
requests read by name in the same call, and every call of two rounds of the cursor past thousands of finished pull
requests without fresh facts or without a task link (`unqualified_ahead`, Review 1 of #4209) -, and every hub statement
of the test, the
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
LINK_TABLES = ("hub.pr_involvement", "hub.pr_link", "hub.auto_merge_state")
"""The tables `_LINKS_OF` reads by the key of a task link, left without statistics for its first calls
(`without_statistics`)."""
SEEDED = (*SEEDED_PULLS, "hub.core_pull_facts", "hub.pr_involvement", "hub.pr_link")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""


MERGING = """
INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, head_key, facts_key, attempt, handed, refusals, restarted,
  classed, updated_at)
SELECT DISTINCT l.wg_id, l.epoch, l.tag, 'merging', repeat('A', 43), repeat('A', 43),
  md5(l.wg_id::text || l.epoch::text || l.tag)::uuid, md5(l.wg_id::text || l.epoch::text || l.tag)::uuid, 0, false,
  false, now()
FROM hub.core_pull_task ct JOIN hub.pr_involvement i ON i.id = ct.id
JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag
WHERE ct.org_id = %(org)s AND ct.number %% 4 = 0
"""
"""Every link of a finished pull request holds an attempt handed to the executor whose request is still open (none is
written, as for a request that waits): `_LINKS_OF` probes each for its ended request (`hubdecide._ENDED_ATTEMPT`)."""
LEFT_ALONE = hubdecide.TRIED_PULLS_MAX
"""The finished pull requests a pass examined in full on their build (`hubdecide.TRIED_PULLS`, `_TRIED_PULL`): the
most one statement names, whatever `TRIED_PULLS` holds (`hubdecide._pulls_left_alone`)."""


def values_of(now: datetime) -> dict[str, Any]:
    """The parameters of a statement of the pull requests (`hubdecide._candidates` of the sweep, nothing left alone)."""
    return {
        "fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S),
        "tried_repos": [],
        "tried_numbers": [],
        "tried_builts": [],
        "after_repo": hubdecide.FINISHED_START[0],
        "after_number": hubdecide.FINISHED_START[1],
    }


def swept(connection: psycopg.Connection[Any], now: datetime, pulls: Any) -> list[Any]:
    """`hubdecide._candidates` as a pass calls it (`decide_finished`): with the pull requests examined in full, the
    windows and the pull requests with a live attempt (`_LIVE_OF`), so every statement of the read is timed."""
    return hubdecide._candidates(connection, now, pulls, examined={}, windows=[], live=set())


def text_of(statement: str) -> str:
    """A statement of the pull requests as the sweep asks it: its first window, no pull requests of a build named."""
    return statement.replace("{pulls}", "").replace("{window}", str(hubdecide.FINISHED_WINDOW_LIMIT))


def left_alone(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """The sweep while the hub reads the `LEFT_ALONE` newest finished pull requests after the others on their build
    (`hubdecide.TRIED_PULLS`): they come after all others (`_TRIED_PULL`, one hashed look-up per row), and the others
    are found; then every link of a finished pull request holds a handed attempt whose request is open (`MERGING`), so
    `_LINKS_OF` probes each of them and finds none."""
    newest = owner.execute(
        "SELECT f.repo_id, f.number, f.built_at FROM hub.core_pull_facts f JOIN hub.core_pull p"
        " ON p.repo_id = f.repo_id AND p.number = f.number WHERE p.org_id = %s AND p.number %% 4 = 0"
        " ORDER BY f.built_at DESC, f.repo_id, f.number LIMIT %s",
        (str(scene_.org), LEFT_ALONE),
    ).fetchall()
    try:
        for repo, number, built in newest:
            hubdecide._remember_pull((repo, number), built, now)
        with hub.pool.connection() as connection:
            found = swept(connection, now, None)
            assert len(found) == hubdecide.DECIDE_PER_PASS
            assert {pull for _key, _built, pull in found}.isdisjoint((repo, number) for repo, number, _ in newest)
            measured[f"every finished pull request, {LEFT_ALONE:,} left alone"] = timed(
                lambda: swept(connection, now, None)
            )
    finally:
        hubdecide.TRIED_PULLS.clear()
    owner.execute(MERGING, {"org": str(scene_.org)})
    quiet(database, "hub.auto_merge_state")
    live = [(repo, number) for repo, number, _built in newest[: hubdecide.LIVE_LIMIT]]
    due = [(repo, number) for repo, number, _built in newest[-hubdecide.DUE_LIMIT :]]

    def most() -> list[Any]:
        """A pass with the most it reads besides its windows: `LIVE_LIMIT` live attempts asked whether they ended
        (`_ended`) and `DUE_LIMIT` due pull requests read by name (`_DUE`)."""
        with hubdecide._TRIED_LOCK:
            hubdecide._due_locked(due)
        return swept(connection, now, None)

    try:
        with hub.pool.connection() as connection:
            assert swept(connection, now, None) == []
            measured["every link of a finished pull request merging"] = timed(lambda: swept(connection, now, None))
            hubdecide._put_live(live)
            assert most() == []
            assert list(hubdecide._LIVE) == live  # all still live: asked again in the next pass
            measured[f"{hubdecide.LIVE_LIMIT} live attempts asked and {hubdecide.DUE_LIMIT} due by name"] = timed(most)
    finally:
        hubdecide._LIVE.clear()
        hubdecide._DUE.clear()
        owner.execute("DELETE FROM hub.auto_merge_state WHERE wg_id = %s", (str(scene_.wg),))
        quiet(database, "hub.auto_merge_state")


def links_of_values(owner: psycopg.Connection[Any], now: datetime) -> dict[str, Any]:
    """The parameters of `_LINKS_OF` as the sweep names them: the pull requests of `_FINISHED_PULLS`, none left
    alone."""
    window = owner.execute(text_of(hubdecide._FINISHED_PULLS), values_of(now)).fetchall()
    pulled = [row for row in window if row[4] is True][: hubdecide.SCAN_LIMIT]
    assert len(pulled) == hubdecide.SCAN_LIMIT
    return {
        "repos": [row[0] for row in pulled],
        "numbers": [row[1] for row in pulled],
        "builts": [row[2] for row in pulled],
        "left_wgs": [],
        "left_epochs": [],
        "left_tags": [],
        "left_builts": [],
        "limit": hubdecide.SCAN_LIMIT,
    }


def seeded(owner: psycopg.Connection[Any], database: HubDatabase, values: dict[str, Any]) -> None:
    """The seed, every table quieted but those of the links (`LINK_TABLES`), which no autovacuum analyzes."""
    with database.admin() as admin:
        for table in LINK_TABLES:
            admin.execute(f"ALTER TABLE {table} SET (autovacuum_enabled = false)")
    for statement in (*SEED.split(";"), *FINISHED.split(";")):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(database, *(table for table in SEEDED if table not in LINK_TABLES))


def without_statistics(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """`_LINKS_OF` while the tables of the links have never been analyzed (a new table, a restore, an autovacuum that
    has not come yet), the first cold call of the statement included: the planner then guesses a row or a few of each,
    and as one join it crossed every link of the task with every named pull request before it compared the task link,
    217 ms for 2,500 links (`test_hubdecide.py`, #4109). Each table is read by a probe by its key in that order (the
    task links of a pull request, then `pr_involvement_pkey`, then `pr_link_pkey` and `auto_merge_state_pkey`), never
    by the partial index of the open links, which would read every open link of the workgroup for each."""
    names = [table.removeprefix("hub.") for table in LINK_TABLES]
    unanalyzed = owner.execute(
        "SELECT count(*) FROM pg_stat_user_tables WHERE schemaname = 'hub' AND relname = ANY(%s)"
        " AND last_analyze IS NULL AND last_autoanalyze IS NULL",
        (names,),
    ).fetchone()
    assert unanalyzed == (len(LINK_TABLES),)
    of = links_of_values(owner, now)
    with hub.pool.connection() as connection:
        connection.execute("DISCARD PLANS")
        started = time.perf_counter()
        rows = connection.execute(hubdecide._LINKS_OF, of).fetchall()
        cold = time.perf_counter() - started
        assert len(rows) == hubdecide.SCAN_LIMIT
        print("ms the first cold call of the links of 40 pull requests without statistics", round(cold * 1000, 1))
        measured["the links of 40 pull requests without statistics, the first cold call included"] = [
            cold,
            *timed(lambda: connection.execute(hubdecide._LINKS_OF, of).fetchall()),
        ]
        started = time.perf_counter()
        connection.execute(hubdecide._LIVE_OF, of).fetchall()
        cold = time.perf_counter() - started
        print("ms the first call of the live attempts of 40 pull requests without statistics", round(cold * 1000, 1))
        measured["the live attempts of 40 pull requests without statistics, the first call included"] = [
            cold,
            *timed(lambda: connection.execute(hubdecide._LIVE_OF, of).fetchall()),
        ]
        found = swept(connection, now, None)
        assert len(found) == hubdecide.DECIDE_PER_PASS
    for statement in (hubdecide._LINKS_OF, hubdecide._LIVE_OF):
        plan = "\n".join(row[0] for row in owner.execute("EXPLAIN " + statement, of).fetchall())
        for index in ("core_pull_task_pull", "pr_involvement_pkey", "pr_link_pkey", "auto_merge_state_pkey"):
            assert f" {index} " in plan, plan
        assert "pr_link_open" not in plan, plan
        assert "Seq Scan" not in plan, plan
    with database.admin() as admin:
        for table in LINK_TABLES:
            admin.execute(f"ALTER TABLE {table} RESET (autovacuum_enabled)")
    quiet(database, *LINK_TABLES)


def timed(call: Any) -> list[float]:
    """Every call's time, the first cold one and the `WARM` ones after it included: each single call is held to the
    bound, and none is left out as a warm-up."""
    durations = []
    for _ in range(WARM + CALLS):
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
    at once - each of the window is asked whose it is, and none is found. The other finished ones are none
    afterwards."""
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number > 80",
        (str(scene_.org),),
    )
    role(owner, scene_, "member")
    quiet(database, "hub.core_pull", "hub.org_member")
    with hub.pool.connection() as connection:
        assert swept(connection, now, None) == []
        measured["1,000 of a member"] = timed(lambda: swept(connection, now, None))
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
    qualify. Where none is an admin's, the statement then asks of its whole window
    (`hubdecide.FINISHED_WINDOW_LIMIT`; of all of them it took up to 105 ms)."""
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
            assert bool(swept(connection, now, None)) is (person == "admin")
            name = f"every clean Review 1 of one {person}, a rule for {pulls_of}, {state}"
            measured[name] = timed(lambda connection=connection: swept(connection, now, None))
        rows = owner.execute("EXPLAIN " + text_of(hubdecide._REVIEWED_ONCE), values_of(now)).fetchall()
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
    values = values_of(now)
    fresh = owner.execute("SELECT count(*) FROM hub.core_pull_facts WHERE built_at >= %(fresh)s", values).fetchone()
    assert fresh == (2_500,)
    rows = owner.execute("EXPLAIN " + text_of(hubdecide._REVIEWED_ONCE), values).fetchall()
    plan = "\n".join(row[0] for row in rows)
    assert "core_pull_facts_pkey" in plan
    assert "core_pull_facts_built" not in plan, plan
    with hub.pool.connection() as connection:
        connection.execute("DISCARD PLANS")  # the plans of the states before
        assert swept(connection, now, None) == []
        measured["2,500 clean Review 1 under old statistics"] = timed(lambda: swept(connection, now, None))


FACTS_OF_ONE = """
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', '{"heavy_rows": "success"}'::jsonb, true, %(now)s,
  GREATEST(p.read_at, p.changed_at)
FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number > %(above)s
"""
"""Fresh facts for the pull requests of one repository above a number."""
LINKLESS = 5_000
"""Finished pull requests with fresh facts and without a task link, numbered after the seed's in its first
repository (`unqualified_ahead`)."""
LINKLESS_PULLS = f"""
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at, written_by,
  review1_on_head, review1_result, review2_on_head, review2_result)
SELECT {V7}, p.org_id, p.repo_id, 1000 + n, p.title, p.author, false, p.labels, 'open', p.base, p.head || '-' || n,
  p.head_sha, p.created_at, p.updated_at, p.mergeable, p.mergeable_head_sha, 'success', p.class, p.counted,
  p.merge_ready, p.release, p.read_at, p.written_by, true, 'no_defect', true, 'no_defect'
FROM hub.core_pull p CROSS JOIN generate_series(1, {LINKLESS}) n WHERE p.repo_id = %(repo)s AND p.number = 4
"""


def walked(hub: Any, now: datetime, measured: dict[str, list[float]], name: str, ahead: int) -> None:
    """A round of sweeps from where the cursors stand until one finds links to decide, each call of `_candidates`
    timed: it is the sweep after the `ahead` keys that do not qualify, divided by the window
    (`hubdecide.FINISHED_WINDOW_LIMIT`), and every sweep before it finds nothing."""
    durations: list[float] = []
    found: list[Any] = []
    with hub.pool.connection() as connection:
        while not found and len(durations) <= ahead // hubdecide.FINISHED_WINDOW_LIMIT:
            windows: list[hubdecide.FinishedWindow] = []
            started = time.perf_counter()
            found = hubdecide._candidates(connection, now, None, examined={}, windows=windows, live=set())
            durations.append(time.perf_counter() - started)
            hubdecide._advance_finished(windows, set())
    assert found
    assert len(durations) == ahead // hubdecide.FINISHED_WINDOW_LIMIT + 1
    print("sweeps of the round", name, len(durations))
    measured[name] = durations


def unqualified_ahead(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """Review 1 of #4209 (c): thousands of finished pull requests ahead of the cursor that do not qualify - 12,250
    without fresh facts, then besides them 5,000 without a task link - and the hub's ready ones behind them, in the last
    repository by key. A window walks `FINISHED_WINDOW_LIMIT` keys of its partial index whatever qualifies, so every
    call of the round is timed within the bound, and the round reaches the ready ones in the sweep after the keys before
    them divided by the window (`hubdecide._FINISHED_AFTER`). Before, a window read on until it had that many that
    qualify, so one call read all keys that did not."""
    org = str(scene_.org)
    role(owner, scene_, "admin")
    owner.execute(
        "UPDATE hub.core_pull SET review1_on_head = number %% 4 = 0, review1_result = 'no_defect',"
        " review2_on_head = number %% 4 = 0, review2_result = 'no_defect', ci = 'success', base = 'develop',"
        " draft = false WHERE org_id = %s",
        (org,),
    )
    [(first,), *_middle, (last,)] = owner.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s ORDER BY id", (org,)
    ).fetchall()
    with database.admin() as admin:
        admin.execute("DELETE FROM hub.core_pull_facts WHERE org_id = %s AND repo_id <> %s", (org, last))
    owner.execute(FACTS_OF_ONE, {"repo": last, "now": now, "above": 50})
    quiet(database, "hub.core_pull", "hub.core_pull_facts", "hub.org_member")
    ahead = owner.execute(
        "SELECT count(*) FROM hub.core_pull WHERE org_id = %s AND repo_id <> %s AND number %% 4 = 0", (org, last)
    ).fetchone()
    assert ahead == (12_250,)
    hubdecide._FINISHED_AFTER.clear()
    walked(hub, now, measured, "a round past 12,250 finished pull requests without fresh facts", 12_250)
    owner.execute(LINKLESS_PULLS, {"repo": first})
    owner.execute(FACTS_OF_ONE, {"repo": first, "now": now, "above": 1000})
    quiet(database, "hub.core_pull", "hub.core_pull_facts")
    values = {**values_of(now), "after_repo": first, "after_number": 1000}
    for statement, index in (
        (hubdecide._FINISHED_PULLS, "core_pull_finished"),
        (hubdecide._REVIEWED_ONCE, "core_pull_review1_clean"),
    ):
        plan = "\n".join(row[0] for row in owner.execute("EXPLAIN " + text_of(statement), values).fetchall())
        assert index in plan, plan  # the walk of the partial index from the cursor
        assert "Seq Scan on core_pull " not in plan, plan
    with hubdecide._TRIED_LOCK:
        for name in hubdecide.FINISHED_STATEMENTS:
            hubdecide._FINISHED_AFTER[name] = (first, 1000)  # before the ones without a task link
    # the 5,000 without a task link, then the 48 repositories between without fresh facts
    walked(hub, now, measured, "a round past 5,000 without a task link and 12,000 without facts", LINKLESS + 12_000)


@pytest.mark.timing
def test_the_statement_of_the_hubs_decision_stays_below_100_ms(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene_.org), "wg": str(scene_.wg), "user": scene_.reader.id, "now": hub.clock()}
    seeded(owner, migrated_db, values)
    now = hub.clock()
    # the hub merges only an admin's pull request: the seed's tasks belong to one person
    role(owner, scene_, "admin")
    measured: dict[str, list[float]] = {}
    without_statistics(owner, hub, now, database=migrated_db, measured=measured)
    pulls = [
        (repo, number)
        for repo, number in owner.execute(
            "SELECT repo_id, number FROM hub.core_pull WHERE org_id = %s AND number %% 4 = 0 ORDER BY number LIMIT 5",
            (str(scene_.org),),
        ).fetchall()
    ]
    with hub.pool.connection() as connection:
        connection.execute("DISCARD PLANS")  # the first call after the seed, with no plan kept for it
        started = time.perf_counter()
        found = swept(connection, now, None)
        cold = time.perf_counter() - started
        assert len(found) == hubdecide.DECIDE_PER_PASS  # the seed's links are found: the statement does its work
        print("ms the first cold call of every finished pull request", round(cold * 1000, 1))
        measured["every finished pull request, the first cold call included"] = [
            cold,
            *timed(lambda: swept(connection, now, None)),
        ]
        assert swept(connection, now, pulls)
        measured["the pull requests of one build"] = timed(lambda: swept(connection, now, pulls))
    left_alone(owner, hub, now, scene_, database=migrated_db, measured=measured)
    of_a_member(owner, hub, now, scene_, database=migrated_db, measured=measured)
    # the usual state of production: few or no finished pull requests among many open ones (Review 2 of #2083 at
    # aa7aca36: without the partial index `core_pull_finished` the statement read every open pull request then)
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number <> 4",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        assert swept(connection, now, None)  # one finished pull request per repository is left
        measured["few finished pull requests (50)"] = timed(lambda: swept(connection, now, None))
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number = 4", (str(scene_.org),)
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        assert swept(connection, now, None) == []
        measured["no finished pull request"] = timed(lambda: swept(connection, now, None))
    plan = owner.execute("EXPLAIN " + text_of(hubdecide._FINISHED_PULLS), values_of(now)).fetchall()
    assert "core_pull_finished" in "\n".join(row[0] for row in plan)  # the partial index, not a scan of every row
    # the switch `hub_self_merge`: the finished drafts are read as well, 12,500 of them, then one per repository
    monkeypatch.setattr(selfmerge, "_BOUND", [True])
    owner.execute(
        "UPDATE hub.core_pull SET draft = true, review2_result = 'no_defect' WHERE org_id = %s AND number %% 4 = 0",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        measured["every finished draft"] = timed(lambda: swept(connection, now, None))
        measured["the drafts of one build"] = timed(lambda: swept(connection, now, pulls))
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number <> 4",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        measured["few finished drafts (50)"] = timed(lambda: swept(connection, now, None))
    plan = owner.execute("EXPLAIN " + text_of(hubdecide._FINISHED_DRAFTS), values_of(now)).fetchall()
    assert "core_pull_finished_draft" in "\n".join(row[0] for row in plan)
    reviewed_once(owner, hub, now, scene_, database=migrated_db, measured=measured)
    under_old_statistics(owner, hub, now, scene_, database=migrated_db, measured=measured)
    unqualified_ahead(owner, hub, now, scene_, database=migrated_db, measured=measured)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
