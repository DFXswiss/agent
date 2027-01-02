"""U-HUB-pull-overview (timing, ADR-1516, rule E-87): 50 repositories with 1,000 open pull requests each and the
organization's setting at its 50 entries; 200 calls of each route of the open pull request overview - the counts, with
and without the filter by responsible person, a page of one repository's open pull requests, the setting, an unchanged
save and a save that changes the list of the core organization (which writes no list since ADR-1191 V51: the job
`pulls.sync_overview` follows within a second) - through the hub app as a member's or an admin's signed request, on a
real PostgreSQL. Each request is measured whole (signature, rights, audit, statement, encoding); every single request
stays below the maximum in the hub's process (the owner's rule counts each request, never a percentile), and the p95 and
the maximum per request are printed as the figures of ADR-1191 section 6."""

from __future__ import annotations

import statistics
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub import github_access
from agent_hub.coordinator import nextstep, nextstore
from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import every, frames, handoff, overview, shown, store, sync
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
WAITING, OTHER_ORGS = 100_000, 1000
"""Rows waiting in `hub.audit_read_wait` (reads of a long hold of the audit lock) and waiting overview rows of other
organizations: the save's ordering question (`readwait._EARLIER`) must read none of them (ADR-1191 V51)."""
LIMIT_SECONDS = maximum.DEFAULT_SECONDS
"""The bound of every single request and statement (ADR-1191)."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
PULLS_SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s, %(now)s, %(now)s, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author-' || (n %% 20), n %% 5 = 0, ARRAY['label'],
  CASE WHEN n %% 10 = 0 THEN 'merged' ELSE 'open' END, 'develop', 'feature-' || n, repeat('b', 40), %(now)s, %(now)s,
  'success', 'waiting', true, false, false, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n WHERE r.org_id = %(org)s;
"""
"""The repositories and pull requests of one organization at the volume."""
SEED = (
    PULLS_SEED
    + f"""
INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)
SELECT %(now)s, 'hub', 'read.me', 'ok', '{{}}'::jsonb FROM generate_series(1, {WAITING});
INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, org_id, target_kind, target_id, detail)
SELECT %(now)s, 'hub', 'org.pull_overview', 'ok', o.id, 'org', o.id::text, '{{"before_count": 0, "count": 1}}'::jsonb
FROM (SELECT {V7} AS id FROM generate_series(1, {OTHER_ORGS})) o;
ANALYZE hub.core_repo, hub.core_pull, hub.audit_read_wait;
"""
)
SAVED_AT_ONCE = 3
"""The organizations saved in the same moment, each at the volume and its setting at 50 entries: the job settles them
one after the other, so the settlement of the last one ends only after those before it (Review 2 of #4932)."""
OTHER_SETTING = (
    "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%(org)s, %(repos)s, %(by)s, %(now)s)"
)
HISTORY = 3000
"""The person's closed tasks beside the working one: a person's tasks of years, every one a task of the filter."""
CLAIMED = 10
"""The repositories whose every open pull request has a task link (`claimed`): 9,000 pull requests the filter by
responsible person looks at, half of them each person's."""
CLAIMS = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
VALUES (%(mine)s, %(org)s, %(wg)s, %(reader)s, 'working', %(now)s, %(now)s, %(now)s),
  (%(theirs)s, %(org)s, %(wg)s, %(writer)s, 'working', %(now)s, %(now)s, %(now)s);
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)
SELECT {V7}, %(org)s, %(wg)s, %(reader)s, 'closed', %(now)s, %(now)s, %(now)s, %(now)s
FROM generate_series(1, {HISTORY});
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, CASE WHEN p.number %% 2 = 0 THEN %(mine)s ELSE %(theirs)s END::uuid,
  {V7}, 'created', 'operation', %(now)s
FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id
WHERE r.org_id = %(org)s AND p.state = 'open' AND r.full_name IN (SELECT 'example-org/repo-' || n FROM
  generate_series(1, {CLAIMED}) n);
ANALYZE hub.task, hub.core_pull_task, hub.core_pull;
"""
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.audit_read_wait", "hub.task", "hub.core_pull_task")
"""The tables `SEED` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
SETTING = [f"example-org/repo-{r}" for r in range(1, REPOS + 1)]


FACTS = ("hub.core_pull_shown", "hub.core_pull_figure", "hub.core_pull_person_figure", "hub.core_pull_counted")
"""The tables `counted` fills."""
BATCH = 1000
REPOS_OF = "SELECT id, repo_id FROM hub.core_pull WHERE org_id = %s AND state = 'open'"
SAVES = 20
"""The saves during a running pass (`test_a_save_during_a_running_pass_is_settled_within_one_second`)."""


def settled(
    pool: Any,
    org: UUID,
    now: datetime,
    worked: list[UUID],
    *,
    whole: list[float] | None = None,
    together: tuple[UUID, ...] = (),
) -> float:
    """The end of a pass of the job `coordinator.next_steps` for the organization, as the job runs it: the settlement
    with every figure counted again, of the pass that worked out `worked`; with `whole` the one of the job
    `coordinator.saved_settings` after a save, which works nothing out (`nextstore.settle_saved`), run by that job
    itself, with the organizations `together` saved in the same moment after it. The longest of its statements in
    seconds, each measured at the hub (`agent_hub.http.timing`); `whole` gets the seconds of the job's whole run."""
    figures = timing.Timings()
    saving = whole is not None
    end = timing.owned("job", nextstore.SAVED_JOB if saving else nextstore.JOB.name, shown.settle)
    context: Any = SimpleNamespace(pool=pool, clock=lambda: now)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timing, "TIMINGS", figures)
        if saving:
            patch.setattr(shown, "settle", end)
            patch.setattr(nextstore, "wake", lambda name, after=0.0: False)  # no job loop runs in a test
            nextstore.SAVED.put([org, *together])
            started = time.perf_counter()
            nextstore.settle_saved(context)
            if whole is not None:
                whole.append(time.perf_counter() - started)
            assert nextstore.SAVED.take() == []  # settled in its one run
        else:
            nextstore._written(context, [org], lambda connection: end(connection, org, now, worked=worked))
    found = figures.snapshot()
    assert found.failures == 0
    kept = sorted(found.statements, key=lambda one: one.largest, reverse=True)
    for one in kept[:3]:
        print(f"  settle: {one.largest * 1000:5.1f} ms of {one.count}: {one.shape.text[:90]!r}")
    return kept[0].largest


def paged(owner: psycopg.Connection[Any], org: str, now: datetime) -> list[UUID]:
    """The facts and steps of every open pull request of the organization, stored page by page as the pages of a pass
    store them (`shown.store`, with its flag `counted`), in the caller's transaction. The open pull requests."""
    opened = "SELECT id FROM hub.core_pull WHERE org_id = %s AND state = 'open' ORDER BY id"
    pulls = [row[0] for row in owner.execute(opened, (org,)).fetchall()]
    for start in range(0, len(pulls), BATCH):
        facts = shown.facts(owner, pulls[start : start + BATCH], records=True)
        work = nextstep.Next(nextstep.IDLE, nextstep.NO_TASK).json(now)
        step = shown.Step(actor="author", work=work, outside=work, wgs=())
        shown.store(owner, facts, dict.fromkeys(facts, step), now)
    return pulls


def counted(owner: psycopg.Connection[Any], database: HubDatabase, org: str, now: datetime) -> list[UUID]:
    """The setting `SETTING` with the stored facts and figures of the volume, as the passes of the job
    `coordinator.next_steps` leave them (ADR-1516 section 13), written by the schema's owner and with one next actor:
    the job itself is measured at its own volume (`test_pulls_open_all_timing.py`), its end at this one
    (`test_every_statement_of_the_end_of_a_pass_stays_below_the_maximum`).
    The open pull requests."""
    ident = UUID(str(org))
    with owner.transaction():
        pulls = paged(owner, org, now)
        listed: dict[UUID, list[UUID]] = {}
        for pull, repo in owner.execute(REPOS_OF, (org,)).fetchall():
            listed.setdefault(repo, []).append(pull)
        # the pass's note for a settlement after a save (`shown.PROVEN`)
        shown.worked_out(owner, listed, pulls, now)
        shown.settle(owner, ident, now, worked=pulls)
    quiet(database, *FACTS, "hub.core_repo_worked")
    return pulls


def measure(request: Callable[[], httpx.Response]) -> list[float]:
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        response = request()
        durations.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
    return durations


def statements(desk: Desk) -> dict[str, list[float]]:
    """`CALLS` runs each of the statements ADR-1191 V51 adds to or changes behind a request, at this volume: the
    authorized list (`github_access.AUTHORIZED`), the reader's list (`store.listed`) and the webhook hand-off
    (`handoff.listed_repos`), each with `github_access.IN_EFFECT`, and the answer of `GET` and `PUT` with the list's
    state (`sync.answer`, the one statement `sync._ANSWER` the routes run since #4622)."""
    org = desk.scene.org
    config = desk.hub.app.state.hub.config
    found: dict[str, list[float]] = {}
    calls: dict[str, Callable[[psycopg.Connection[Any]], object]] = {
        "statement AUTHORIZED": lambda c: c.execute(github_access.AUTHORIZED, (org,)).fetchall(),
        "statement store.listed": store.listed,
        "statement handoff.listed_repos": lambda c: handoff.listed_repos(c, "example-org/repo-1"),
        "statement sync.answer": lambda c: sync.answer(c, config, UUID(str(org))),
    }
    with desk.hub.pool.connection() as connection:
        for name, call in calls.items():
            found[name] = []
            for _ in range(CALLS):
                started = time.perf_counter()
                call(connection)
                found[name].append(time.perf_counter() - started)
    return found


def seeded(desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase) -> dict[str, str]:
    """The volume of the module docstring; the IDs of the two tasks, of the workgroup and of their owners."""
    tasks = {
        "mine": "abcdef01-0000-7000-8000-000000000001",
        "theirs": "abcdef02-0000-7000-8000-000000000002",
        "wg": desk.scene.wg,
        "reader": str(desk.scene.reader.id),
        "writer": str(desk.scene.writer.id),
    }
    for statement in (SEED + CLAIMS).split(";"):
        if statement.strip():
            owner.execute(statement, {"org": desk.scene.org, "now": desk.hub.clock(), **tasks})
    quiet(database, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return tasks


NOTES = 20
"""The notes of a pass `noted` measures, each with a later listing, so each moves every row of
`hub.core_repo_worked`."""


def noted(pool: Any, now: datetime, orgs: int) -> list[float]:
    """The note at the end of a pass of `coordinator.next_steps` over every open pull request of the `orgs`
    organizations at the volume, all worked out (`nextstore._note_worked`: its transaction and its one statement
    `shown.WORKED`, without a lock since Review 1 of #5337), `NOTES` times with a listing one second later each. The
    seconds of each, whole; every repository is noted with the last listing."""
    context: Any = SimpleNamespace(pool=pool, clock=lambda: now)
    with pool.connection() as connection:
        rows = connection.execute(nextstore.OPEN).fetchall()
    worked: dict[UUID, set[UUID]] = {}
    for pull, org, _repo, _number in rows:
        worked.setdefault(org, set()).add(pull)
    found: list[float] = []
    for step in range(1, NOTES + 1):
        listed_at = now + timedelta(seconds=step)
        began = time.perf_counter()
        nextstore._note_worked(context, rows, worked, listed_at)
        found.append(time.perf_counter() - began)
    with pool.connection() as connection:
        last = connection.execute("SELECT count(*), min(worked_at) FROM hub.core_repo_worked").fetchall()
    assert last == [(REPOS * orgs, now + timedelta(seconds=NOTES))], last
    print("the note of a pass, whole, in ms:", [round(seconds * 1000, 1) for seconds in found])
    return found


def first_save(
    owner: psycopg.Connection[Any],
    database: HubDatabase,
    *,
    pool: Any,
    org: UUID,
    now: datetime,
    pulls: list[UUID],
    whole: list[float],
) -> float:
    """The first save of the setting at the volume: no row of the organization yet and no figure, the rows counted as
    the passes keep them for an organization without a page (`shown.precount`), so the run of the job
    `coordinator.saved_settings` after it counts every repository from the passes' note (`shown.PROVEN`) and every
    figure from the rows (Review 2 of #5163, Review 1 of #5545). The longest of its statements in seconds (`settled`),
    the whole run in `whole`."""
    for statement in ("DELETE FROM hub.core_pull_counted", "UPDATE hub.core_pull_figure SET value = 0"):
        owner.execute(statement)
    quiet(database, *FACTS)
    longest = settled(pool, org, now, pulls, whole=whole)
    found = owner.execute(
        "SELECT (SELECT count(*) FROM hub.core_pull_shown WHERE counted), uncounted, counted_at"
        " FROM hub.core_pull_counted WHERE org_id = %s",
        (org,),
    ).fetchall()
    assert found == [(len(pulls), 0, None)], found  # counted at once; no pass checked this setting's figures yet
    return longest


@pytest.mark.timing
def test_every_statement_of_the_end_of_a_pass_stays_below_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The settlement of the job `coordinator.next_steps` at the volume, every figure counted again: with nothing
    changed, at the first count, which counts each row, and after the setting lost its last repository and got it
    back. Then the run of the job `coordinator.saved_settings` after the first save of the setting, which counts every
    row from the passes' note (`shown.PROVEN`), after a save of a new order, after a save that added the
    last repository back, and after saves of `SAVED_AT_ONCE` organizations at the volume in the same moment, from the
    stored state (`nextstore.settle_saved`): each statement below the maximum, and the whole run below one second, so
    the page of each reads the saved setting with its counts within one second of the save (CONTRIBUTING E-105, Review 2
    of #4932)."""
    now, org = desk.hub.clock(), desk.scene.org
    seeded(desk, owner, migrated_db)
    saved = desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING})
    assert saved.status_code == 200, saved.text
    pulls = counted(owner, migrated_db, org, now)
    assert len(pulls) == REPOS * (PULLS - PULLS // 10)
    pool, ident = desk.hub.pool, UUID(str(org))
    took = {"no change": settled(pool, ident, now, pulls)}
    for change, setup in {
        "the first count": (
            "UPDATE hub.core_pull_shown SET counted = false",
            "UPDATE hub.core_pull_figure SET value = 0",
            "UPDATE hub.core_pull_counted SET repos = '[]'",
        ),
        "a repository less": ("UPDATE hub.core_pull_overview SET repos = repos[1:49]",),
        "a repository more": ("UPDATE hub.core_pull_overview SET repos = repos || 'example-org/repo-50'::text",),
    }.items():
        for statement in setup:
            owner.execute(statement)
        quiet(migrated_db, *FACTS)
        took[change] = settled(pool, ident, now, pulls)
    whole: list[float] = []
    took["after a first save"] = first_save(owner, migrated_db, pool=pool, org=ident, now=now, pulls=pulls, whole=whole)
    for change, statement in {
        "after a save of a new order": "UPDATE hub.core_pull_overview SET repos = repos[2:] || repos[1:1]",
        "after a save of a repository more": "UPDATE hub.core_pull_overview SET repos = repos[1:49]",
    }.items():
        owner.execute(statement)
        if change.endswith("more"):
            settled(pool, ident, now, pulls)  # the pass settled the setting without it
            owner.execute("UPDATE hub.core_pull_overview SET repos = repos || 'example-org/repo-50'::text")
        quiet(migrated_db, *FACTS)
        took[change] = settled(pool, ident, now, pulls, whole=whole)
    others = tuple(UUID(int=index) for index in range(1, SAVED_AT_ONCE))
    for other in others:
        asked = {"org": str(other), "now": now, "repos": SETTING, "by": str(desk.scene.admin.id)}
        for statement in PULLS_SEED.split(";"):
            if statement.strip():
                owner.execute(statement, asked)
        owner.execute(OTHER_SETTING, asked)
    owner.execute("ANALYZE hub.core_repo, hub.core_pull")
    quiet(migrated_db, *SEEDED)
    for other in others:
        counted(owner, migrated_db, str(other), now)
    owner.execute("UPDATE hub.core_pull_overview SET repos = repos[2:] || repos[1:1]")  # every organization saves
    quiet(migrated_db, *FACTS)
    took["after saves of several organizations"] = settled(pool, ident, now, pulls, whole=whole, together=others)
    [(rows,)] = owner.execute("SELECT count(*) FROM hub.core_pull_shown WHERE counted").fetchall()
    assert rows == len(pulls) * SAVED_AT_ONCE
    found = owner.execute("SELECT org_id, uncounted, counted_at, repos->0->>'name' FROM hub.core_pull_counted")
    # every repository counted, and the saved order stored by the job: the first organization saved a new order twice
    wanted = [(ident, 0, now, SETTING[2]), *((other, 0, now, SETTING[1]) for other in others)]
    assert sorted(found.fetchall()) == sorted(wanted)
    notes = noted(pool, now, SAVED_AT_ONCE)
    measured("coordinator.next_steps_note", max(notes), "the longest note of a pass, whole, at the volume")
    maxima = {name: round(seconds * 1000, 1) for name, seconds in took.items()}
    print("the longest statement of a settlement in ms:", maxima)
    saving = max(seconds for name, seconds in took.items() if name.startswith("after"))
    assert nextstore.SAVED_JOB == "coordinator.saved_settings"
    measured("coordinator.saved_settings", saving, "the longest statement of its runs after saves")
    wholes = [round(seconds * 1000, 1) for seconds in whole]
    print("the whole settlement after a save in ms:", wholes)
    job_summary(f"`routes/test_pull_overview_timing.py` (end of a pass), the longest statement in ms: {maxima}")
    job_summary(f"`routes/test_pull_overview_timing.py` (settlement after a save), the whole in ms: {wholes}")
    assert max(took.values()) < LIMIT_SECONDS, took
    assert max(whole) < 1.0, whole  # CONTRIBUTING E-105: within one second of the save


PAGES = "running pass"
"""The name of the thread of the running pass (`running_pass`), whose holds alone `timed_holds` measures."""
STARTED_SECONDS = 60
"""How long the test below waits for the running pass to hold its first pages before it fails: a pass that ended or
hangs must not hang the test (Review 2 of #5163)."""


def timed_holds(held: Callable[..., Any], holds: list[float]) -> Callable[..., Any]:
    """`shown.held` that adds the seconds each hold of a page of the running pass lasted to `holds`, whole: from the
    lock asked for, with the commit of its own transaction, to the end of its release, the unlock included (Review 2 of
    #5337). A page only tries the lock (no `wait_ms`), so the time asked for is the time taken, and no wait is in it.
    Only those of the thread `PAGES`, so no settlement after a save counts as a page (Review 2 of #5163); each
    settlement is measured whole by its caller."""

    @contextmanager
    def timed(connection: Any, orgs: Any, *, wait_ms: int = 0) -> Iterator[None]:
        began, taken = time.perf_counter(), False
        try:
            with held(connection, orgs, wait_ms=wait_ms):
                taken = True  # a try that another writer refused (`shown.Contended`) held nothing
                yield
        finally:
            if taken and threading.current_thread().name == PAGES:
                assert wait_ms == 0  # a page never waits in the queue: its hold is all of this
                holds.append(time.perf_counter() - began)

    return timed


def started(runner: threading.Thread, holds: list[float], pages: int) -> None:
    """Wait until the running pass held `pages` pages, at most `STARTED_SECONDS`; fail when it ended before."""
    deadline = time.monotonic() + STARTED_SECONDS
    while len(holds) < pages:
        assert runner.is_alive(), "the running pass ended before its pages"
        assert time.monotonic() < deadline, f"the running pass held {len(holds)} pages in {STARTED_SECONDS} s"
        time.sleep(0.01)


def running_pass(hub: Any, pulls: list[UUID], org: UUID, stop: threading.Event) -> None:
    """The pages of passes of `coordinator.next_steps` over the open pull requests `pulls` of the organization, back to
    back (`nextstore._page`), until `stop`."""
    while not stop.is_set():
        for start in range(0, len(pulls), nextstore.PAGE):
            if stop.is_set():
                return
            nextstore._page(hub, dict.fromkeys(pulls[start : start + nextstore.PAGE], org))


@pytest.mark.timing
def test_a_save_during_a_running_pass_is_settled_within_one_second(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Review 1 of #5163: a pass of `coordinator.next_steps` works out the pull requests of the volume page after page
    (`nextstore._page`, `nextstore.PAGE` each), back to back, and holds the organization during each (`shown.held`).
    `SAVES` saves of the setting come in the middle of it, each followed by the run of `coordinator.saved_settings` it
    wakes, which waits in the lock's queue for at most `shown.WAIT_MS`. Each page holds the organization for less than
    `shown.WAIT_MS`, measured whole from the lock asked for to the end of its release (`timed_holds`), so each
    settlement takes the lock at the end of a page in its first run; and each save, from its request to the end of that
    run, ends within one second (CONTRIBUTING E-105) while the pass goes on."""
    now, org = desk.hub.clock(), desk.scene.org
    seeded(desk, owner, migrated_db)
    admin, path = desk.scene.admin.browser, f"/v1/orgs/{org}/pull-overview"
    assert admin.put(path, json={"repos": SETTING}).status_code == 200
    pulls = counted(owner, migrated_db, org, now)
    hub, ident = desk.hub.app.state.hub, UUID(str(org))
    holds: list[float] = []
    saves: list[float] = []
    runs: list[int] = []
    stop = threading.Event()
    runner = threading.Thread(target=running_pass, args=(hub, pulls, ident, stop), name=PAGES, daemon=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(shown, "held", timed_holds(shown.held, holds))
        patch.setattr(nextstore, "wake", lambda name, after=0.0: False)  # no job loop runs in a test
        nextstore.SAVED.take()
        runner.start()
        try:
            started(runner, holds, 20)  # the pass runs
            for step in range(1, SAVES + 1):
                began = time.perf_counter()
                response = admin.put(path, json={"repos": SETTING[step:] + SETTING[:step]})
                assert response.status_code == 200, response.text
                nextstore.settle_saved(hub)
                runs.append(1)
                while nextstore.SAVED.take():  # noted again: the job's next run, as its wake after a pause starts it
                    nextstore.SAVED.put([ident])
                    time.sleep(nextstore.PAUSE_SECONDS)
                    nextstore.settle_saved(hub)
                    runs[-1] += 1
                saves.append(time.perf_counter() - began)
        finally:
            stop.set()
            runner.join(timeout=60)
    found = owner.execute("SELECT repos->0->>'name' FROM hub.core_pull_counted WHERE org_id = %s", (org,)).fetchall()
    assert found == [(SETTING[SAVES],)]  # the last saved order, settled
    ordered = sorted(holds)
    pages = {
        "median": round(statistics.median(ordered) * 1000, 1),
        "p95": round(ordered[int(len(ordered) * 0.95)] * 1000, 1),
        "most": round(ordered[-1] * 1000, 1),
        "count": len(ordered),
        "wait_ms": shown.WAIT_MS,
    }
    wholes = {"most": round(max(saves) * 1000, 1), "count": len(saves), "runs": max(runs)}
    print("a page of the running pass holds the organization, in ms:", pages)
    print("a save during the pass, from its request to its settlement, in ms:", wholes)
    job_summary(f"`routes/test_pull_overview_timing.py` (page of a running pass), its hold in ms: {pages}")
    job_summary(f"`routes/test_pull_overview_timing.py` (save during a running pass), to settled in ms: {wholes}")
    measured("coordinator.next_steps_page", max(holds), "the longest hold of the organization by a page of a pass")
    assert max(holds) < shown.WAIT_MS / 1000, pages
    assert max(runs) == 1, wholes  # each settlement took the lock in its first run, no wake after a pause was needed
    assert max(saves) < 1.0, wholes  # CONTRIBUTING E-105: within one second of the save


FIRST_SAVES = 5
"""The first saves the test below measures, each from no setting."""
UNSET = (
    "DELETE FROM hub.core_pull_overview WHERE org_id = %(org)s",
    "DELETE FROM hub.core_pull_counted WHERE org_id = %(org)s",
    "UPDATE hub.core_pull_shown SET counted = false",
    "UPDATE hub.core_pull_figure SET value = 0",
    "DELETE FROM hub.core_repo_worked WHERE org_id = %(org)s",
)
"""No setting, no row of the organization, no figure, no row counted and no note of a pass: the state before the passes
kept the rows of an organization without a page (`shown.precount`) and noted them with the last step (Review 2 of
#5545: the note never stands before its rows, so the save that follows finds both)."""


def precounted(pool: Any, org: UUID, now: datetime, pulls: list[UUID], figures: timing.Timings) -> list[float]:
    """The end of a pass for an organization without a page, `nextstore._precounted` itself: the flag `counted` of
    every row of a repository with a current read (`shown.precounting`, `shown.precount`), each statement
    measured at the hub. The seconds of each of its transactions whole, from the lock asked for to its release: each
    holds the organization, and a save waits behind it (Review 1 of #5545)."""
    context: Any = SimpleNamespace(pool=pool, clock=lambda: now)
    written = nextstore._written
    holds: list[float] = []
    with pool.connection() as connection:
        rows = [row for row in connection.execute(nextstore.OPEN).fetchall() if row[1] == org]

    def timed(*args: Any, **kwargs: Any) -> Any:
        began = time.perf_counter()
        try:
            return written(*args, **kwargs)
        finally:
            holds.append(time.perf_counter() - began)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timing, "TIMINGS", figures)
        patch.setattr(nextstore, "_written", timed)
        for name in ("precounting", "precount"):
            patch.setattr(shown, name, timing.owned("job", nextstore.JOB.name, getattr(shown, name)))
        nextstore._precounted(context, org, pulls, rows, now)
    with pool.connection() as connection:
        flagged = "SELECT count(*) FILTER (WHERE counted) FROM hub.core_pull_shown WHERE org_id = %s"
        assert connection.execute(flagged, (org,)).fetchall() == [(len(pulls),)]  # as the first pass leaves them
        notes = "SELECT count(*) FROM hub.core_repo_worked WHERE org_id = %s"
        assert connection.execute(notes, (org,)).fetchall() == [(REPOS,)]  # noted with the last step, after its rows
    return holds


def all_counted(owner: psycopg.Connection[Any], admin: Any, org: str, pulls: int) -> None:
    """Every row of the organization counts, none of its repositories is without a count, and the page reads the total
    of every open pull request."""
    found = owner.execute(
        "SELECT (SELECT count(*) FROM hub.core_pull_shown WHERE counted), uncounted FROM hub.core_pull_counted"
        " WHERE org_id = %s",
        (org,),
    ).fetchall()
    assert found == [(pulls, 0)], found
    counts = admin.get(f"/v1/orgs/{org}/pulls/open-counts")
    assert counts.status_code == 200, counts.text
    answer = counts.json()
    assert (answer["uncounted"], answer["total"]) == (0, pulls), (answer["uncounted"], answer["total"])


@pytest.mark.timing
def test_a_first_save_at_the_volume_tells_its_counts_within_one_second(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Review 2 of #5163, #5337 and #5545, Review 1 of #5545: the first save of the setting at the volume, whole - the
    admin's request `PUT`, then the one run of `coordinator.saved_settings` it wakes, which counts every repository
    from the passes' note (`shown.PROVEN`) and every figure from the rows the passes kept counted for the organization
    without a page (`shown.precount`, run here as the pass runs it and measured per statement), up to the one frame
    `pulls` with all counts (`frames.counted`) - within one second of the request, measured from the save to that last
    count (CONTRIBUTING E-105). No row is written before the frame: the run flips none. `FIRST_SAVES` times from no
    setting; then the page reads every count."""
    now, org = desk.hub.clock(), desk.scene.org
    seeded(desk, owner, migrated_db)
    admin, path = desk.scene.admin.browser, f"/v1/orgs/{org}/pull-overview"
    assert admin.put(path, json={"repos": SETTING}).status_code == 200
    pulls = counted(owner, migrated_db, org, now)  # the passes' note of every repository
    hub, ident = desk.hub.app.state.hub, UUID(str(org))
    pool = desk.hub.pool
    told: list[tuple[float, list[UUID]]] = []
    wholes: list[float] = []
    figures, kept = timing.Timings(), timing.Timings()
    holds: list[float] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(frames, "counted", lambda orgs: told.append((time.perf_counter(), list(orgs))))
        patch.setattr(nextstore, "wake", lambda name, after=0.0: False)  # no job loop runs in a test
        patch.setattr(shown, "settle", timing.owned("job", nextstore.SAVED_JOB, shown.settle))
        for _ in range(FIRST_SAVES):
            for statement in UNSET:
                owner.execute(statement, {"org": org})
            holds.extend(precounted(pool, ident, now, pulls, kept))
            quiet(migrated_db, *FACTS, "hub.core_pull_overview")
            nextstore.SAVED.take()
            told.clear()
            began = time.perf_counter()
            response = admin.put(path, json={"repos": SETTING})
            assert response.status_code == 200, response.text
            with pytest.MonkeyPatch.context() as timed:
                timed.setattr(timing, "TIMINGS", figures)
                assert nextstore.settle_saved(hub) == 1  # the one run the save woke
            assert [orgs for _at, orgs in told] == [[ident]], told  # one frame, with every count
            assert nextstore.SAVED.take() == []  # nothing left for another run
            wholes.append(told[-1][0] - began)  # from the save to the last count
    found_kept = kept.snapshot()
    assert found_kept.failures == 0
    longest_kept = max(one.largest for one in found_kept.statements)
    print(f"the passes' flags of an organization without a page, the longest statement: {longest_kept * 1000:.1f} ms")
    held_most = max(holds)
    print(f"  its transactions whole: {len(holds)}, the longest {held_most * 1000:.1f} ms")
    assert longest_kept < LIMIT_SECONDS  # ADR-1191: every statement of the pass below the maximum
    assert held_most < shown.WAIT_MS / 1000  # a save waits behind each step less than its bound in the lock's queue
    found_figures = figures.snapshot()
    assert found_figures.failures == 0
    for one in sorted(found_figures.statements, key=lambda one: one.largest, reverse=True)[:6]:
        print(f"  first save: {one.largest * 1000:6.1f} ms of {one.count}: {one.shape.text[:100]!r}")
    all_counted(owner, admin, org, len(pulls))
    taken = {"most": round(max(wholes) * 1000, 1), "each": [round(one * 1000, 1) for one in wholes]}
    print("a first save at the volume, from its request to the last count, in ms:", taken)
    job_summary(f"`routes/test_pull_overview_timing.py` (first save), from the save to the last count in ms: {taken}")
    assert max(wholes) < 1.0, taken  # CONTRIBUTING E-105: every count within one second of the save


def saved_in_the_sweep(
    hub: Any, admin: Any, org: UUID, rows: list[Any], pulls: list[UUID], *, settlement_first: bool
) -> dict[str, float]:
    """One first sweep of `nextstore._precounted` over the rows of the organization without a page and without any
    note, whose pages stored every row with its flag (`paged`), with the first save of the setting after its step out,
    before its last step: with `settlement_first` the run of `coordinator.saved_settings` the save woke follows at
    once, which notes it again and asks for no lock, else the last step. The seconds of the last step whole (`last`,
    from the lock asked for to its release: it notes, settles and holds the organization), from its start to the frame
    `pulls` (`note`), and from the save's request to that frame (`save`)."""
    written, flip = nextstore._written, shown._flip
    calls: list[tuple[float, float]] = []
    told: list[float] = []
    flips: list[bool] = []
    began: list[float] = []
    saving: list[bool] = []

    def timed(context: Any, orgs: Any, work: Any, **kwargs: Any) -> Any:
        if saving:  # the save's own settlement: no step of the sweep
            return written(context, orgs, work, **kwargs)
        start = time.perf_counter()
        found = written(context, orgs, work, **kwargs)
        calls.append((start, time.perf_counter()))
        if len(calls) == 2 and not began:  # the preparation and the step out: the step in, with every flag set, is last
            began.append(time.perf_counter())
            saving.append(True)
            try:
                response = admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING})
                assert response.status_code == 200, response.text
                if settlement_first:
                    assert nextstore.settle_saved(hub) == 0  # left to the preparation, asking for no lock
                    assert nextstore.SAVED.take() == [org]  # noted again for the run after its pause
            finally:
                saving.clear()
        return found

    def flipping(connection: Any, statement: Any, asked: Any) -> bool:
        flips.append(flip(connection, statement, asked))
        return flips[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(nextstore, "_written", timed)
        patch.setattr(shown, "_flip", flipping)
        patch.setattr(frames, "counted", lambda orgs: told.append(time.perf_counter()))
        patch.setattr(nextstore, "wake", lambda name, after=0.0: False)  # no job loop runs in a test
        nextstore.SAVED.take()
        nextstore._precounted(hub, org, pulls, rows, hub.clock())
        nextstore.SAVED.take()
    assert len(told) == 1, told  # the last step's frame, with every count
    assert flips
    assert not any(flips)  # no row flipped by a settlement, neither before the note nor with it
    last_start, last_end = calls[-1]
    return {"last": last_end - last_start, "note": told[0] - last_start, "save": told[0] - began[0]}


@pytest.mark.timing
def test_a_first_save_during_the_first_sweep_at_the_volume_comes_with_the_note_of_its_rows(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Review 2 of #5545 at 6c2198b and at 4bb34f7, at the volume: the pages of the first pass of an organization
    without a page store every row with the flag the first save wants (`shown.store`, `shown.LIKELY`), and the first
    save comes after the step out of the sweep that follows, before any note of a pass proves its rows, once with the
    settlement the save woke first and once with the last step first. No settlement flips a row meanwhile; the last
    step notes the repositories, settles the organization from that note and the rows and holds it for less than
    `shown.WAIT_MS`, every statement below the maximum; its frame brings every count within one second of the save's
    request, measured from that request (CONTRIBUTING E-105), where before the fix the rest of the sweep wrote every
    row after the save and took more than one second."""
    now, org = desk.hub.clock(), desk.scene.org
    seeded(desk, owner, migrated_db)
    admin, path = desk.scene.admin.browser, f"/v1/orgs/{org}/pull-overview"
    assert admin.put(path, json={"repos": SETTING}).status_code == 200
    pulls = counted(owner, migrated_db, org, now)
    hub, ident = desk.hub.app.state.hub, UUID(str(org))
    with desk.hub.pool.connection() as connection:
        rows = [row for row in connection.execute(nextstore.OPEN).fetchall() if row[1] == ident]
    figures = timing.Timings()
    found: dict[str, dict[str, float]] = {}
    flagged = "SELECT count(*) FILTER (WHERE counted) FROM hub.core_pull_shown WHERE org_id = %s"
    for settlement_first in (True, False):
        for statement in UNSET:
            owner.execute(statement, {"org": org})
        with owner.transaction():
            paged(owner, org, now)  # the pages of the first pass, before the save
        assert owner.execute(flagged, (org,)).fetchall() == [(len(pulls),)]  # each row with the flag of the save
        quiet(migrated_db, *FACTS, "hub.core_pull_overview", "hub.core_repo_worked")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(timing, "TIMINGS", figures)
            for name in ("precount", "settle"):
                patch.setattr(shown, name, timing.owned("job", nextstore.JOB.name, getattr(shown, name)))
            took = saved_in_the_sweep(hub, admin, ident, rows, pulls, settlement_first=settlement_first)
        found["settlement first" if settlement_first else "preparation first"] = took
        all_counted(owner, admin, org, len(pulls))
    snapshot = figures.snapshot()
    assert snapshot.failures == 0
    longest = max(one.largest for one in snapshot.statements)
    shown_ms = {name: {key: round(value * 1000, 1) for key, value in one.items()} for name, one in found.items()}
    print("a first save during the first sweep, in ms:", shown_ms, f"the longest statement {longest * 1000:.1f} ms")
    job_summary(f"`routes/test_pull_overview_timing.py` (first save during the first sweep), in ms: {shown_ms}")
    assert longest < LIMIT_SECONDS  # ADR-1191
    assert max(one["last"] for one in found.values()) < shown.WAIT_MS / 1000  # a save waits behind it in its bound
    assert max(one["save"] for one in found.values()) < 1.0  # CONTRIBUTING E-105: every count within 1 s of the save


@pytest.mark.timing
def test_every_request_of_every_route_of_the_overview_stays_below_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    now = desk.hub.clock()
    tasks = seeded(desk, owner, migrated_db)
    org = desk.scene.org
    setting, counts = f"/v1/orgs/{org}/pull-overview", f"/v1/orgs/{org}/pulls/open-counts"
    admin, reader = desk.scene.admin.browser, desk.scene.reader.browser
    state = desk.hub.app.state
    original = state.hub
    # the core organization throughout: the answer's `list_pending` is read in `sync._ANSWER` (ADR-1191 V51)
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(org)))
    flip = iter(range(CALLS))

    def changing() -> httpx.Response:
        # every save changes the order, so each one writes the row and its audit row (the job writes the list)
        step = 1 + next(flip) % (REPOS - 1)
        return admin.put(setting, json={"repos": SETTING[step:] + SETTING[:step]})

    listed = f"/v1/orgs/{org}/pulls/open-list"
    mine = {"wg": tasks["wg"], "person": tasks["reader"], "form": every.FORM}
    try:
        assert admin.put(setting, json={"repos": SETTING}).status_code == 200
        counted(owner, migrated_db, org, now)
        answer = reader.get(counts).json()["repos"]
        assert [row["repo"] for row in answer] == SETTING
        assert {row["open"] for row in answer} == {PULLS - PULLS // 10}
        first = reader.get(listed, params={"repo": "example-org/repo-1"}).json()
        assert (first["open"], len(first["pulls"]), first["more"]) == (
            PULLS - PULLS // 10,
            overview.OPEN_LIST_MAX,
            True,
        )
        by_person = {row["repo"]: row["open"] for row in reader.get(counts, params=mine).json()["repos"]}
        half = PULLS // 2 - PULLS // 10  # the even numbers (the reader's task) that are open (no tenth is)
        assert [by_person[f"example-org/repo-{r}"] for r in range(1, REPOS + 1)] == [half] * CLAIMED + [0] * (
            REPOS - CLAIMED
        )
        durations: dict[str, list[float]] = {
            "open-counts": measure(lambda: reader.get(counts)),
            # the preview of the page: 10 repositories and the figures of all (contracts/changes/LISTS-OPEN-PULLS.md)
            "open-counts of a preview": measure(lambda: reader.get(counts, params={"limit": "10"})),
            # the filter by responsible person over 9,000 claimed open pull requests (ADR-1516 section 6)
            "open-counts by person": measure(lambda: reader.get(counts, params=mine)),
            "open-list by person": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-1", **mine})),
            # the first page of a repository and a page deep in it (the owner's decision of 2026-12-19)
            "open-list": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-1"})),
            "open-list deep": measure(
                lambda: reader.get(listed, params={"repo": "example-org/repo-50", "after": "101"})
            ),
            "setting": measure(lambda: reader.get(setting)),
            "unchanged save": measure(lambda: admin.put(setting, json={"repos": SETTING})),
            "save of the core organization": measure(changing),
        }
        durations.update(statements(desk))
    finally:
        state.hub = original
    assert overview.MAX_REPOS == REPOS
    p95s = {name: round(statistics.quantiles(values, n=100)[94], 4) for name, values in durations.items()}
    maxima = {name: round(max(values) * 1000, 1) for name, values in durations.items()}
    print("p95 seconds:", p95s)
    print("per request, the maximum in ms:", maxima)
    job_summary(f"`routes/test_pull_overview_timing.py` (hub routes), per request the maximum in ms: {maxima}")
    # ADR-1191: every request and statement, not only the 95th percentile, stays below the maximum
    slow = {name: sum(1 for value in values if value >= LIMIT_SECONDS) for name, values in durations.items()}
    assert all(count == 0 for count in slow.values()), (slow, maxima)
