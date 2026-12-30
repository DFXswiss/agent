"""The ordered, filtered and counted lists of linked pull requests answer within the maximum (KONZEPT E-87, ADR-1191
section 6; contracts/changes/LISTS-LINKED-PULLS.md): `GET /v1/workgroups/{wg}/pr-links` with `sort`, `kept`, `auto`,
`total` and `people` - the preview of 10 rows of a page in each order, alone, with each person and with an age, every
page of a list page in each order, alone and with an age, and every page of it with each filter in the order `need` -,
the total of every link a workgroup ever had, the total of a task's list with more links than a page holds, and the
preview of the open obligations.

The volume is the one of `test_pr_age_filter_timing` (620 open links over 1000 tasks of several persons and agents,
beside 6000 links that ended, with involvement rows), here with `INVOLVED` involvement rows for every link and every
second task closed (docs/platform/hub-call-inventory/V36.md: only for a link of a closed task the hub looks for an open
task that works on it, and on this volume the planner hashed every involvement row for that look), a kept state for
three of four open links and a stored auto-merge state for every third. The open lists are measured twice: on this
volume, and with `BESIDE` further workgroups of the same links and involvement rows beside it, where the planner probes
the index instead and the number of the looks decides the time. `MORE` further ended links come after the open lists
are measured: with them in the table the planner no longer chose the first plan, and the open lists would not be held to
it. Last, one open task gets
links of its own and works on links of closed tasks (`task_links`), more than a page holds. The obligations are the
volume of `test_merge_obligations_timing`, and once more with `ENDED` further ended obligations of the workgroup itself,
in random order of the rows: 20,000 obligations of one workgroup, 200 of them open, whose list and total never read the
ended ones (`hub.merge_obligation_open`).

Each request is measured once, from the client's call to its answer through the hub app, and every single one must hold
the bound - no percentile and no second round (ADR-1191 section 2); one read of the preview before is checked and not
measured. The hub's own recording of every statement (`agent_hub.http.timing`) must hold the bound as well, and the test
prints the figures the pull request names. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests
marked `timing`")."""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import store
from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, held_open, link_pass, merge_account
from tests.platform.hub.contexts.test_merge_obligations_timing import LINKS, OPEN_EVERY
from tests.platform.hub.contexts.test_merge_obligations_timing import SEEDED as OBLIGATIONS_SEEDED
from tests.platform.hub.contexts.test_merge_obligations_timing import seed as obligations_seed
from tests.platform.hub.contexts.test_pr_age_filter_timing import involve
from tests.platform.hub.contexts.test_pr_stale_people_timing import OPEN, SEEDED, seed
from tests.platform.hub.quiet import quiet

BOUND_MS = maximum.of_ms("GET /v1/workgroups/{wg}/pr-links")
RUNS = 20
"""Measured reads of each preview."""
LIMIT = 50
"""Rows per page of a list page."""
INVOLVED = 20
"""Involvement rows per link (132,400 rows)."""
TAG = "substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A'"
"""The tag of the `i`-th link, of the contract's form: only such a link has involvement rows (`involve`)."""
BESIDE = 4
"""Further workgroups with the links and involvement rows of the measured one (662,000 involvement rows in all)."""
MORE = 6000
"""Links that ended beside those of `seed`."""
OWN = 200
"""Open links the measured task gets, and as many that ended."""
ADOPTED = 100
"""Open links of closed tasks the measured task worked on last, so its list holds them as well."""
ROUTE = "GET /v1/workgroups/{wg}/pr-links"
PREVIEW = {"state": "open", "limit": "10", "total": "true", "people": "10"}
ENDED = 17_000
"""Ended obligations the workgroup gets beside the 3,000 of `obligations_seed`, each with its merged link."""
Read = Callable[[dict[str, str]], tuple[dict[str, Any], float]]


def facts(owner: psycopg.Connection[Any], checkpoints: Checkpoints) -> None:
    """The kept and the auto-merge states of the open links (module docstring)."""
    scene = checkpoints.scene
    owner.execute(
        "CREATE TEMP TABLE open_link AS SELECT row_number() OVER (ORDER BY l.tag) AS n, l.epoch, l.tag"
        " FROM hub.pr_link l WHERE l.wg_id = %s AND l.outcome IS NULL AND NOT EXISTS (SELECT 1 FROM hub.pr_link_watch w"
        " WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag)",
        (scene.wg,),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since)"
        " SELECT %s, epoch, tag, s.state, CASE WHEN s.state = 'conflict' THEN repeat('A', 43) END, now(), now(),"
        " CASE WHEN s.state = 'conflict' THEN now() - make_interval(mins => n::int) END FROM open_link,"
        " LATERAL (SELECT (ARRAY['clean', 'conflict', 'checking'])[(n %% 4)::int] AS state) s WHERE n %% 4 > 0",
        (scene.wg,),
    )
    owner.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at)"
        " SELECT %s, epoch, tag, CASE WHEN n %% 2 = 0 THEN 'waiting' ELSE 'stopped' END,"
        " CASE WHEN n %% 2 = 0 THEN 'checks' END, 0, now() FROM open_link WHERE n %% 3 = 0",
        (scene.wg,),
    )
    merge_account(checkpoints)  # so the hub can act on what waits, and the figure `waiting` holds it
    owner.execute("ANALYZE hub.pr_link_watch, hub.auto_merge_state")


def beside(owner: psycopg.Connection[Any], checkpoints: Checkpoints) -> None:
    """The links, kept states and involvement rows of the workgroup once more in each of `BESIDE` further ones."""
    others, wg = [str(uuid7()) for _ in range(BESIDE)], checkpoints.scene.wg
    owner.execute(  # real ones: the job stores figures for each
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) SELECT o, w.org_id, false, w.created_seq"
        " FROM hub.wg w, unnest(%s::uuid[]) o WHERE w.id = %s",
        (others, wg),
    )
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, sealed, created_at, outcome,"
        " outcome_at, outcome_seen_at, assignee_id) SELECT o, l.epoch, l.tag, l.task_id, l.session_id, l.linked_by,"
        " l.sealed, l.created_at, l.outcome, l.outcome_at, l.outcome_seen_at, l.assignee_id"
        " FROM hub.pr_link l, unnest(%s::uuid[]) o WHERE l.wg_id = %s",
        (others, wg),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since)"
        " SELECT o, w.epoch, w.tag, w.state, w.conflict_key, w.checked_at, w.polled_at, w.conflict_since"
        " FROM hub.pr_link_watch w, unnest(%s::uuid[]) o WHERE w.wg_id = %s",
        (others, wg),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT gen_random_uuid(), o, i.epoch, i.tag, i.task_id, i.session_id, i.role, i.sealed, i.at, i.created_at"
        " FROM hub.pr_involvement i, unnest(%s::uuid[]) o WHERE i.wg_id = %s",
        (others, wg),
    )


def ended(owner: psycopg.Connection[Any], checkpoints: Checkpoints) -> None:
    """`MORE` further links that ended (module docstring)."""
    scene = checkpoints.scene
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, sealed, created_at, outcome,"
        " outcome_at, outcome_seen_at) SELECT l.wg_id, l.epoch, substr(md5('more' || l.tag) || md5(l.tag), 1, 43),"
        " l.task_id, l.session_id, l.linked_by, l.sealed, l.created_at - interval '30 days', 'merged', now(), now()"
        " FROM hub.pr_link l WHERE l.wg_id = %s ORDER BY l.created_at, l.tag LIMIT %s",
        (scene.wg, MORE),
    )
    owner.execute("ANALYZE hub.pr_link")


def task_links(owner: psycopg.Connection[Any], checkpoints: Checkpoints, task: str) -> None:
    """`OWN` open and `OWN` ended links of the workgroup become the task's, and it worked last on them and on `ADOPTED`
    open links of closed tasks (`agent_hub.contexts.watch.watching_sql`), `INVOLVED` times on each."""
    wg = checkpoints.scene.wg
    owner.execute(
        "CREATE TEMP TABLE task_link AS (SELECT epoch, tag, true AS own FROM open_link ORDER BY n LIMIT %s)"
        " UNION ALL (SELECT epoch, tag, true FROM hub.pr_link WHERE wg_id = %s AND outcome IS NOT NULL"
        " ORDER BY created_at DESC, tag LIMIT %s)",
        (OWN, wg, OWN),
    )
    owner.execute(
        "INSERT INTO task_link SELECT o.epoch, o.tag, false FROM open_link o JOIN hub.pr_link l ON l.wg_id = %s"
        " AND l.epoch = o.epoch AND l.tag = o.tag JOIN hub.task t ON t.id = l.task_id"
        " WHERE t.state = 'closed' AND NOT EXISTS (SELECT 1 FROM task_link k WHERE k.epoch = o.epoch AND k.tag = o.tag)"
        " ORDER BY o.n LIMIT %s",
        (wg, ADOPTED),
    )
    owner.execute(
        "UPDATE hub.pr_link l SET task_id = %s FROM task_link k"
        " WHERE k.own AND l.wg_id = %s AND l.epoch = k.epoch AND l.tag = k.tag",
        (task, wg),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT gen_random_uuid(), i.wg_id, i.epoch, i.tag, %s, i.session_id, i.role, i.sealed,"
        " i.at + interval '1 day', i.created_at FROM hub.pr_involvement i JOIN task_link k USING (epoch, tag)"
        " WHERE i.wg_id = %s",
        (task, wg),
    )


def ended_obligations(owner: psycopg.Connection[Any], checkpoints: Checkpoints) -> None:
    """`ENDED` further merged links of the workgroup, each with an obligation that is met, in random order."""
    for statement in (
        "CREATE TEMP TABLE past AS SELECT overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid AS id,"
        " substr(md5('past' || i) || md5(i::text), 1, 42) || 'w' AS tag, i FROM generate_series(1, %(ended)s) i",
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        " outcome_seen_at) SELECT %(wg)s::uuid, 1, p.tag, t.id, p.id, now() - make_interval(mins => p.i), 'merged',"
        " now(), now() FROM past p JOIN (SELECT id, row_number() OVER (ORDER BY id) AS n, count(*) OVER () AS tasks"
        " FROM hub.task WHERE wg_id = %(wg)s::uuid) t ON t.n = 1 + p.i %% t.tasks ORDER BY p.tag",
        "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, opened_at) SELECT p.id, t.org_id,"
        " l.wg_id, l.task_id, 1, p.tag, now() FROM past p JOIN hub.pr_link l ON l.wg_id = %(wg)s::uuid AND l.epoch = 1"
        " AND l.tag = p.tag JOIN hub.task t ON t.id = l.task_id ORDER BY p.tag",
        "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2)"
        " SELECT id, s, now(), (ARRAY['facts', 'instructed', 'facts', 'met'])[s],"
        " CASE WHEN s IN (1, 3) THEN 'device' END, CASE WHEN s IN (1, 3) THEN 'ok' END,"
        " CASE s WHEN 1 THEN 'missing' WHEN 3 THEN 'clean' END FROM past, generate_series(1, 4) s ORDER BY tag, s",
        "ANALYZE hub.pr_link, hub.merge_obligation, hub.merge_obligation_step, hub.merge_obligation_open",
    ):
        owner.execute(statement, {"wg": checkpoints.scene.wg, "ended": ENDED})


@contextmanager
def seeding(
    owner: psycopg.Connection[Any], checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """The seed writes as the owner of the tables, outside the hub's pool: its bulk statements are no hub statements."""
    with monkeypatch.context() as patched:
        patched.setattr(checkpoints.outbox.desk, "execute", lambda query, *params: owner.execute(query, params))
        yield


def quiet_pass(database: HubDatabase, checkpoints: Checkpoints, *tables: str) -> None:
    """One pass of the job between two quiet moments: its statements hold the bound as well, so the seed is written
    back before it (four index pages took 833 ms beside that, 0.1 ms each otherwise), and its rows before the reads."""
    quiet(database, *tables)
    link_pass(checkpoints)
    quiet(database, *tables)


def reader(checkpoints: Checkpoints) -> Read:
    path = f"/v1/workgroups/{checkpoints.scene.wg}/pr-links"

    def read(params: dict[str, str]) -> tuple[dict[str, Any], float]:
        start = time.perf_counter()
        response = checkpoints.scene.reader.browser.get(path, params=params, extensions=NOT_CONTRACT)
        took = (time.perf_counter() - start) * 1000
        assert response.status_code == 200, response.text
        return dict(response.json()), took

    return read


def pages(read: Read, query: dict[str, str], limit: int = LIMIT) -> tuple[int, list[float]]:
    """The number of the rows of a list and the time of each of its pages; the first page's `total` is that number where
    one is stored."""
    count = 0
    total: int | None = None
    took: list[float] = []
    cursor: str | None = None
    while True:
        params = {**query, "limit": str(limit), "total": "true", **({"cursor": cursor} if cursor else {})}
        answer, ms = read(params)
        took.append(ms)
        count += len(answer["items"])
        total = answer.get("total", total)
        cursor = answer["next_cursor"]
        if cursor is None:
            assert total in (count, None), query
            return count, took


def hold(figures: timing.Timings, measured: dict[str, list[float]]) -> None:
    """Print the slowest request of each kind and the slowest statement, and hold every one to the bound."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    kinds = "; ".join(f"{name} {len(took)}, slowest {max(took):.1f} ms" for name, took in measured.items())
    print(
        f"{ROUTE}: {kinds}; {sum(kept.count for kept in statements)} statements, the longest"
        f" {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
    )
    for name, took in measured.items():
        assert max(took) <= BOUND_MS, f"a read ({name}) took {max(took):.1f} ms ({sorted(took)})"
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"


def open_lists(read: Read, persons: list[str], measured: dict[str, list[float]]) -> None:
    """The previews in each order, alone, with an age and with each person, and every page of a list page in each order
    and with each filter."""
    for sort in store.SORTS:
        measured["previews"] += [read({**PREVIEW, "sort": sort})[1] for _ in range(RUNS)]
        measured["of an age"] += [read({**PREVIEW, "sort": sort, "age": "24h"})[1] for _ in range(RUNS)]
        measured["of a person"] += [read({**PREVIEW, "sort": sort, "person": person})[1] for person in persons]
        count, took = pages(read, {"state": "open", "sort": sort})
        assert count == OPEN
        aged, took_aged = pages(read, {"state": "open", "sort": sort, "age": "24h"})
        assert 0 < aged < OPEN
        measured["pages"] += took + took_aged
    sizes: list[int] = []
    for name, value in itertools.chain((("kept", one) for one in store.KEPT), (("auto", one) for one in store.AUTO)):
        count, took = pages(read, {"state": "open", "sort": "need", name: value})
        sizes.append(count)
        measured["pages"] += took
    assert max(sizes) < OPEN
    assert sum(size > 0 for size in sizes) == len(sizes) - 1, sizes  # no link is `merging`


@pytest.mark.timing
def test_the_ordered_and_filtered_open_lists_answer_within_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with seeding(owner, checkpoints, monkeypatch):
        task = seed(checkpoints, TAG)
    owner.execute(
        "UPDATE hub.task t SET state = 'closed', closed_at = now() FROM"
        " (SELECT id, row_number() OVER (ORDER BY id) AS n FROM hub.task WHERE wg_id = %s) c"
        " WHERE c.id = t.id AND c.n %% 2 = 0 AND t.id <> %s",
        (checkpoints.scene.wg, task),
    )
    involve(owner, checkpoints, INVOLVED)
    facts(owner, checkpoints)
    tables = ("hub.pr_involvement", "hub.core_pull", "hub.core_pull_task", "hub.core_repo", "hub.auto_merge_state")
    quiet_pass(migrated_db, checkpoints, *SEEDED, *tables)
    read = reader(checkpoints)
    first, _took = read({**PREVIEW, "sort": "need"})
    assert (len(first["items"]), first["total"], first["counts"]["open"]) == (10, OPEN, OPEN)
    assert first["items"][0]["watch"]["state"] == "conflict"
    persons = [entry["person_id"] for entry in first["open_people"]]
    assert len(persons) == first["open_people_total"] > 2
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    measured: dict[str, list[float]] = {"previews": [], "of a person": [], "of an age": [], "pages": [], "every": []}
    measured["of a task"] = []
    open_lists(read, persons, measured)
    beside(owner, checkpoints)
    with seeding(owner, checkpoints, monkeypatch):
        held_open(checkpoints)
    quiet_pass(migrated_db, checkpoints, *SEEDED, *tables)
    open_lists(read, persons, measured)
    ended(owner, checkpoints)
    quiet(migrated_db, "hub.pr_link")
    for _ in range(RUNS):
        answer, ms = read({"limit": "10", "total": "true"})
        assert "total" not in answer  # no figure of every link is stored, and none is counted (KONZEPT E-101)
        measured["every"].append(ms)
    task_links(owner, checkpoints, task)
    quiet_pass(migrated_db, checkpoints, "hub.pr_link", "hub.pr_involvement")
    for query, least in (({"task": task}, 2 * OWN + ADOPTED), ({"task": task, "state": "open"}, OWN + ADOPTED)):
        count, took = pages(read, query)
        assert count >= least > LIMIT, query
        measured["of a task"] += took
        for limit in ("10", str(LIMIT)):
            for _ in range(RUNS):
                answer, ms = read({**query, "limit": limit, "total": "true"})
                assert len(answer["items"]) == min(int(limit), count)
                # the list of the task has a stored total, its list by state has none
                assert answer.get("total", "absent") == ("absent" if "state" in query else count)
                measured["of a task"].append(ms)
    hold(figures, measured)


@pytest.mark.timing
def test_the_preview_of_the_open_obligations_answers_within_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`?state=obligation&limit=10&total=true`, alone, with the person responsible for all of them and with an age some
    of them pass, and every page of the list in both orders with pages of 10 and of `LIMIT` rows, on 200 open
    obligations beside 20,000 of other workgroups, then beside `ENDED` further ended ones of the workgroup as well."""
    scene = checkpoints.scene
    obligations_seed(checkpoints, owner, [])
    # the seed's links are all of the last two hours: about half of them become two days older than the hub's time
    owner.execute(
        "UPDATE hub.pr_link SET created_at = %s - (now() - created_at) - interval '2 days'"
        " WHERE wg_id = %s AND ascii(tag) %% 2 = 0",
        (checkpoints.outbox.hub.clock(), scene.wg),
    )
    with seeding(owner, checkpoints, monkeypatch):
        held_open(checkpoints)
    quiet_pass(migrated_db, checkpoints, *OBLIGATIONS_SEEDED)
    read = reader(checkpoints)
    preview = {"state": "obligation", "limit": "10", "total": "true"}
    owed = (LINKS // 2) // OPEN_EVERY
    first, _took = read(preview)
    assert (len(first["items"]), first["total"]) == (10, owed)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    measured: dict[str, list[float]] = {"previews": [], "of a person": [], "of an age": [], "pages": []}

    def lists() -> None:
        for _ in range(RUNS):
            answer, ms = read(preview)
            assert answer["total"] == owed
            measured["previews"].append(ms)
            aged, ms = read({**preview, "age": "24h"})
            assert 10 < aged["total"] < owed
            measured["of an age"].append(ms)
            of_writer, ms = read({**preview, "person": scene.writer.id})
            assert of_writer["total"] == owed
            measured["of a person"].append(ms)
        for limit in (10, LIMIT):
            for query in ({"state": "obligation"}, {"state": "obligation", "sort": "oldest"}):
                count, took = pages(read, query, limit)
                assert count == owed
                measured["pages"] += took

    lists()
    ended_obligations(owner, checkpoints)
    quiet_pass(migrated_db, checkpoints, *OBLIGATIONS_SEEDED)
    lists()
    hold(figures, measured)
