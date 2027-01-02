"""U-HUB-automerge (timing, ADR-695 section 10 point 9, ADR-1191): the statements the hub's own decision of finished
links adds run within the maximum on every call in the hub's process, the first cold call after the seed included, on a
real PostgreSQL, over the volume of the core pull requests' own timing test
(`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50 repositories with 1,000 open pull requests each,
500,000 changes, about 303,000 task links of 2,000 tasks), with kept facts for every pull request, a quarter of them
finished by the reader's rows (12,500, far more than are ever open), and an involvement and a link for every task link.
First the links' tables have no statistics (`without_statistics`): `_LINKS_OF` and `_LIVE_OF` alone, the first call of
each included, and their plans, a probe by key into each table.

A pass reads in three kinds of call (`hubdecide.decide_finished`), and each is timed on its own: a window of each
statement after its cursor (`hubdecide._scan` with one window; a sweep makes up to `WINDOWS_PER_SWEEP` such calls, each
within the bound), the live attempts it asks (`hubdecide._asked_live`, `LIVE_LIMIT` of them) and the due pull requests
it reads by name with their links and live attempts (`hubdecide._candidates`: its statements of the pull requests,
`_LINKS_OF` and `_LIVE_OF`). Every call the test makes is timed and held to the maximum, the first one of each state
included, and the test checks the answer of that first call (`measure`; Review 2 of #4209 at 75dffb98, finding 3:
several first calls were made outside the measured time). The states: every finished pull request, the pull requests of
one build, every link of a finished pull request holding a handed attempt whose request is open
(`hubdecide._ENDED_ATTEMPT`) with `LIVE_LIMIT` live attempts asked, every such link stopped by the hub at an older and
at the present head (`merging.requests.HEAD_MOVED`), 1,000 of a member, 50 and no finished pull request
among the 50,000 open ones (the usual state, served by the partial index `core_pull_finished`, migration
`20261222215219_core_pull_finished`), with the switch `hub_self_merge` the same for the finished drafts
(`hubdecide._FINISHED_DRAFTS`, `core_pull_finished_draft`) and the pull requests whose Review 2 follows the merge
(`hubdecide._REVIEWED_ONCE`, `core_pull_review1_clean`), and every window of two rounds past thousands of finished pull
requests without fresh facts or without a task link (`unqualified_ahead`, Review 1 of #4209). Every hub statement of the
test, the first cold one included, is held to the maximum by `tests/platform/hub/statement_budget.py`; the maximum, 99th
percentile and median are printed only as an aid for reports. The rest of the decision is the report's own
(`store.prefetch`, `store.decide`), whose statements the report route's timing tests measure
(`test_merge_orders_timing.py`)."""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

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
SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', '{{"heavy_rows_v2": "success"}}'::jsonb, true,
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
STOPPED = """
INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, refusals, restarted, classed,
  head_sha, updated_at)
SELECT DISTINCT l.wg_id, l.epoch, l.tag, 'stopped', 'stopped', repeat('A', 43), repeat('A', 43), 3, false, false,
  %(head)s, now()
FROM hub.core_pull_task ct JOIN hub.pr_involvement i ON i.id = ct.id
JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag
WHERE ct.org_id = %(org)s AND ct.number %% 4 = 0
"""
"""The hub stopped every link of a finished pull request at the head `head`: `_LINKS_OF` probes the pull request of each
for another head (`merging.requests.HEAD_MOVED`)."""


def values_of(now: datetime) -> dict[str, Any]:
    """The parameters of a statement of the pull requests: its first window."""
    return {
        "fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S),
        "after_repo": hubdecide.FINISHED_START[0],
        "after_number": hubdecide.FINISHED_START[1],
    }


def text_of(statement: str) -> str:
    """A statement of the pull requests as the sweep asks it: its first window, no pull requests of a build named."""
    return statement.replace("{pulls}", "").replace("{window}", str(hubdecide.FINISHED_WINDOW_LIMIT))


def timed(call: Any) -> list[float]:
    """Every call's time, the first cold one and the `WARM` ones after it included: each single call is held to the
    bound, and none is left out as a warm-up."""
    durations = []
    for _ in range(WARM + CALLS):
        started = time.perf_counter()
        call()
        durations.append(time.perf_counter() - started)
    return durations


def measure(measured: dict[str, list[float]], name: str, call: Callable[[], Any]) -> Any:
    """Every call's time into `measured[name]`, the first cold one and the `WARM` ones after it included, and the answer
    of the first call, which the test checks: no call of the test is made outside the measured time (Review 2 of #4209
    at 75dffb98, finding 3)."""
    durations = measured.setdefault(name, [])
    first: Any = None
    for index in range(WARM + CALLS):
        started = time.perf_counter()
        answer = call()
        durations.append(time.perf_counter() - started)
        if index == 0:
            first = answer
    return first


def read_in(
    connection: psycopg.Connection[Any],
    now: datetime,
    measured: dict[str, list[float]],
    name: str,
    pulls: Collection[tuple[Any, int]] | None = None,
) -> hubdecide.Read:
    """A state as passes after a restart read it, each call timed: without `pulls` the windows of every statement from
    the start (`_scan`, one window per call, `WARM + CALLS` calls, so the cursor goes on through the index and past its
    end) fill the empty waiting list, then the due ones are read (`_candidates`); with `pulls` these are read by name.
    The answer of the first read."""
    hubdecide.WAITING.clear()
    hubdecide._FINISHED_AFTER.clear()
    if pulls is None:
        measure(measured, f"{name}: a window", lambda: hubdecide._scan(connection, now, windows=1))
    read: hubdecide.Read = measure(measured, f"{name}: the read", lambda: hubdecide._candidates(connection, now, pulls))
    return read


def newest_finished(owner: psycopg.Connection[Any], scene_: Any, count: int) -> list[tuple[Any, int]]:
    rows = owner.execute(
        "SELECT f.repo_id, f.number FROM hub.core_pull_facts f JOIN hub.core_pull p"
        " ON p.repo_id = f.repo_id AND p.number = f.number WHERE p.org_id = %s AND p.number %% 4 = 0"
        " ORDER BY f.built_at DESC, f.repo_id, f.number LIMIT %s",
        (str(scene_.org), count),
    ).fetchall()
    return [(repo, int(number)) for repo, number in rows]


def merging(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """Every link of a finished pull request holds a handed attempt whose request is open (`MERGING`): `_LINKS_OF`
    probes each of them and finds none, and `_LIVE_OF` names every pull request read; then `LIVE_LIMIT` pull requests
    wait with a live attempt and a pass asks whether it ended (`_asked_live`), all still live."""
    owner.execute(MERGING, {"org": str(scene_.org)})
    quiet(database, "hub.auto_merge_state")
    live = newest_finished(owner, scene_, hubdecide.LIVE_LIMIT)
    try:
        with hub.pool.connection() as connection:
            read = read_in(connection, now, measured, "every link of a finished pull request merging")
            assert read.found == []
            assert read.examined
            assert read.live == set(read.examined)
            hubdecide.WAITING.clear()
            for pull in live:
                hubdecide.WAITING[pull] = hubdecide.Waiting(now, next(hubdecide._TURNS), live=True)
            measure(
                measured,
                f"{hubdecide.LIVE_LIMIT} live attempts asked",
                lambda: hubdecide._asked_live(connection),
            )
            assert all(hubdecide.WAITING[pull].live for pull in live)  # all still live: asked again in turn
    finally:
        hubdecide.WAITING.clear()
        owner.execute("DELETE FROM hub.auto_merge_state WHERE wg_id = %s", (str(scene_.wg),))
        quiet(database, "hub.auto_merge_state")


def stopped(
    owner: psycopg.Connection[Any],
    hub: Any,
    now: datetime,
    scene_: Any,
    *,
    database: HubDatabase,
    measured: dict[str, list[float]],
) -> None:
    """Every link of a finished pull request was stopped by the hub (`STOPPED`): at an older head than the seed's, which
    `_LINKS_OF` answers like one without a state, then at the present head, of which it finds none."""
    for state, head, found in (("an older", "f" * 40, hubdecide.DECIDE_PER_PASS), ("the present", "b" * 40, 0)):
        owner.execute(STOPPED, {"org": str(scene_.org), "head": head})
        quiet(database, "hub.auto_merge_state")
        try:
            with hub.pool.connection() as connection:
                name = f"every link of a finished pull request stopped at {state} head"
                read = read_in(connection, now, measured, name)
                assert read.examined
                assert len(read.found) == found
        finally:
            hubdecide.WAITING.clear()
            owner.execute("DELETE FROM hub.auto_merge_state WHERE wg_id = %s", (str(scene_.wg),))
            quiet(database, "hub.auto_merge_state")


def links_of_values(owner: psycopg.Connection[Any], now: datetime) -> dict[str, Any]:
    """The parameters of `_LINKS_OF` as a pass names them: the first `SCAN_LIMIT` of the hub's pull requests of the
    first window of `_FINISHED_PULLS`."""
    window = owner.execute(text_of(hubdecide._FINISHED_PULLS), values_of(now)).fetchall()
    pulled = [row for row in window if row[3] is True][: hubdecide.SCAN_LIMIT]
    assert len(pulled) == hubdecide.SCAN_LIMIT
    return {"repos": [row[0] for row in pulled], "numbers": [row[1] for row in pulled], "limit": hubdecide.SCAN_LIMIT}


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
    pulls = list(zip(of["repos"], of["numbers"], strict=True))
    with hub.pool.connection() as connection:
        connection.execute("DISCARD PLANS")
        name = "the links of 40 pull requests without statistics, the first cold call included"
        rows = measure(measured, name, lambda: connection.execute(hubdecide._LINKS_OF, of).fetchall())
        assert len(rows) == hubdecide.SCAN_LIMIT
        print("ms the first cold call:", name, round(measured[name][0] * 1000, 1))
        name = "the live attempts of 40 pull requests without statistics, the first call included"
        measure(measured, name, lambda: connection.execute(hubdecide._LIVE_OF, of).fetchall())
        print("ms the first call:", name, round(measured[name][0] * 1000, 1))
        read = read_in(connection, now, measured, "40 pull requests by name without statistics", pulls)
        assert len(read.found) == hubdecide.DECIDE_PER_PASS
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
        assert read_in(connection, now, measured, "1,000 of a member").found == []
        assert hubdecide.WAITING == {}  # none of them is the hub's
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
            name = f"every clean Review 1 of one {person}, a rule for {pulls_of}, {state}"
            assert bool(read_in(connection, now, measured, name).found) is (person == "admin")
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
        assert read_in(connection, now, measured, "2,500 clean Review 1 under old statistics").found == []


FACTS_OF_ONE = """
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', '{"heavy_rows_v2": "success"}'::jsonb, true, %(now)s,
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
    """Windows from where the cursors stand until one finds the hub's pull requests, each call timed: it is the window
    after the `ahead` keys that do not qualify, divided by `hubdecide.FINISHED_WINDOW_LIMIT`, and every window before it
    finds nothing; then the read of what it found (`_candidates`), timed as well."""
    durations = measured.setdefault(name, [])
    hubdecide.WAITING.clear()
    with hub.pool.connection() as connection:
        calls = 0
        while not hubdecide.WAITING and calls <= ahead // hubdecide.FINISHED_WINDOW_LIMIT:
            started = time.perf_counter()
            hubdecide._scan(connection, now, windows=1)
            durations.append(time.perf_counter() - started)
            calls += 1
        assert hubdecide.WAITING
        assert calls == ahead // hubdecide.FINISHED_WINDOW_LIMIT + 1
        print("windows of the round", name, calls, "sweeps", -(-calls // hubdecide.WINDOWS_PER_SWEEP))
        started = time.perf_counter()
        read = hubdecide._candidates(connection, now, None)
        durations.append(time.perf_counter() - started)
        assert read.found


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
    window of the round is timed within the bound, and the round reaches the ready ones in the window after the keys
    before them divided by the window (`hubdecide._FINISHED_AFTER`), at `WINDOWS_PER_SWEEP` windows per sweep. Before, a
    window read on until it had that many that qualify, so one call read all keys that did not."""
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
    for name in hubdecide.FINISHED_STATEMENTS:
        hubdecide._FINISHED_AFTER[name] = (first, 1000)  # before the ones without a task link
    # the 5,000 without a task link, then the 48 repositories between without fresh facts
    walked(hub, now, measured, "a round past 5,000 without a task link and 12,000 without facts", LINKLESS + 12_000)


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_the_statement_of_the_hubs_decision_stays_below_the_maximum(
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
        name = "every finished pull request, the first cold call included"
        read = read_in(connection, now, measured, name)
        assert len(read.found) == hubdecide.DECIDE_PER_PASS  # the seed's links are found: the statements do their work
        print("ms the first cold window", round(measured[f"{name}: a window"][0] * 1000, 1))
        assert read_in(connection, now, measured, "the pull requests of one build", pulls).found
    merging(owner, hub, now, scene_, database=migrated_db, measured=measured)
    stopped(owner, hub, now, scene_, database=migrated_db, measured=measured)
    of_a_member(owner, hub, now, scene_, database=migrated_db, measured=measured)
    # the usual state of production: few or no finished pull requests among many open ones (Review 2 of #2083 at
    # aa7aca36: without the partial index `core_pull_finished` the statement read every open pull request then)
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number <> 4",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        # one finished pull request per repository is left
        assert read_in(connection, now, measured, "few finished pull requests (50)").found
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number = 4", (str(scene_.org),)
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        assert read_in(connection, now, measured, "no finished pull request").found == []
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
        assert read_in(connection, now, measured, "every finished draft").found
        assert read_in(connection, now, measured, "the drafts of one build", pulls).found
    owner.execute(
        "UPDATE hub.core_pull SET review2_result = 'defects' WHERE org_id = %s AND number %% 4 = 0 AND number <> 4",
        (str(scene_.org),),
    )
    quiet(migrated_db, "hub.core_pull")
    with hub.pool.connection() as connection:
        assert read_in(connection, now, measured, "few finished drafts (50)").found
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


def full_list(now: datetime) -> None:
    """`WAITING_MAX` entries in every state of the list - due now, due again, waiting, live -, each with a link of one
    of 50 workgroups and a decided link, as sweeps leave them."""
    hubdecide.WAITING.clear()
    repo = uuid4()
    second = timedelta(seconds=1)
    for number in range(hubdecide.WAITING_MAX):
        state = number % 4
        hubdecide.WAITING[(repo, number)] = hubdecide.Waiting(
            now - number * second,
            next(hubdecide._TURNS),
            again=state == 1,
            until=None if state in {0, 3} else now + (number % 120 - 60) * second,
            live=state == 3,
            wgs=frozenset({f"wg-{number % 50}"}),
            decided=frozenset({(f"wg-{number % 50}", 1, f"tag-{number}")}),
        )


@pytest.mark.timing
def test_the_work_on_the_waiting_list_stays_below_the_maximum(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #4209 at ac436270, finding 4d: what a pass, a build and a writer do on the full waiting list
    (`WAITING_MAX` entries) under `_WAITING_LOCK` - put a sweep's 500 finds in past the bound (`_enter`, `_bounded`),
    take the due ones (`_taken`), settle `SCAN_LIMIT` pull requests (`_settle`), wake a workgroup and every pull request
    (`again`) - each call within the maximum, the first one included. Memory only: no statement."""
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    now = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
    measured: dict[str, list[float]] = {}
    full_list(now)
    finds = {(uuid4(), number): now for number in range(hubdecide.WINDOWS_PER_SWEEP * hubdecide.FINISHED_WINDOW_LIMIT)}
    measure(measured, "a sweep's finds past the bound", lambda: hubdecide._enter(finds, now))
    assert len(hubdecide.WAITING) == hubdecide.WAITING_MAX
    full_list(now)
    taken = measure(measured, "the due ones", lambda: hubdecide._taken(now))
    assert len(taken) == hubdecide.SCAN_LIMIT
    read = hubdecide.Read(taken=taken, pulled=dict.fromkeys(taken, now), examined={pull: set() for pull in taken})
    measure(measured, "settled", lambda: hubdecide._settle(read, set(), set(), now, hubdecide._generation()))
    measure(measured, "a workgroup woken", lambda: hubdecide.again(wg="wg-7"))
    measure(measured, "every one woken", lambda: hubdecide.again(every=True))
    hubdecide.WAITING.clear()
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
