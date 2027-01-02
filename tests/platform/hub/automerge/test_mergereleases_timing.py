"""U-HUB-automerge (timing, ADR-1153, amendment of 2026-12-30; ADR-1191 sections 1 and 2, rule E-87): `GET` and `PUT
.../merge-release` of a pull request and of a task answer every single call within its maximum in the hub's process, and
every database statement of them stays within it, for a pull request with as many task links as `LINKS` beside
50,000 releases of other pull requests and tasks; the saves also while another transaction holds the global audit lock
again and again.

Measured as the routes of the merge rules (`test_mergerules_timing.py`). Every figure is printed before it is checked.

And the statements that ask of many pull requests whether a release lets a clean Review 1 merge (`mergerules.RELEASED`),
where that costs most: no repository has a rule for Review 1, so the question is asked of every row, and few pull
requests are released, over the volume of the merge owners (`test_merge_owners_timing.py`: 50 repositories with 1,000
open pull requests each, 12,500 of them with a clean Review 1 and no Review 2):

- `hubdecide._REVIEWED_ONCE` and `hubdecide._UNLINKED_REVIEWED`, every window of a whole round over them (`round_of`),
  which finds only released ones, those released by themselves behind all others included;
- the order of the facts builds, `hubfacts.due` with `mergerules.NAMED` in it, over two repositories whose 2,000 open
  pull requests all have a clean Review 1 and are due;
- `mergereleases.store`, which stores what the page of a pull request shows, for whole pages of the job
  `coordinator.next_steps`;
- the pages of the job `automerge.merge_after` after an event (`mergestore`), read and stored in one transaction.

They judge no time (ADR-3753): the slowest call of each goes to `tests/platform/hub/measured.py` as its piece of work,
and the row `WORK <name>` of the response times judges it. Synthetic data only."""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import (
    asked,
    hubdecide,
    hubfacts,
    mergereleases,
    mergestore,
    selfmerge,
    unlinked,
)
from agent_hub.coordinator import nextstore
from agent_hub.http import limits, timing
from agent_hub.pulls import frames
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.automerge.test_merge_owners_timing import closed, seeded
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.measured import measured as measured_work
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_pull_overview_lock_timing import Holder
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS = 100
HELD_CALLS = 20
"""Saves of each kind while the audit lock is held."""
WARM = 10
OTHERS = 50_000
LINKS = 200
"""The task links of the measured pull request, each of a task that was released once and taken back but the last."""
OWNER, NAME, NUMBER, GITHUB_ID = "example-org", "timed", 7, 4242
"""Apart, so that `scripts/measure_response_time.py` finds the route in the path below."""
TASKS = f"""
WITH made AS (
  INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
  SELECT {V7}, %(org)s, %(wg)s, %(admin)s, 'working', %(now)s, %(now)s, %(now)s FROM generate_series(1, {LINKS}) i
  RETURNING id
), linked AS (
  INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at, pull_id)
  SELECT id, %(org)s, %(repo)s, {NUMBER}, id, id, 'adopted', 'operation', %(now)s, {GITHUB_ID} FROM made
)
INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at)
SELECT id, %(org)s, false, %(admin)s, %(now)s FROM made
"""
OTHER_PULLS = f"""
INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at)
SELECT gen_random_uuid(), i, %(org)s, true, %(admin)s, %(now)s FROM generate_series(1, {OTHERS}) i
"""
OTHER_TASKS = f"""
INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at)
SELECT gen_random_uuid(), %(org)s, true, %(admin)s, %(now)s FROM generate_series(1, {OTHERS}) i
"""
TABLES = ("hub.core_pull_task", "hub.core_pull_merge_release", "hub.task_merge_release")


def _read(browser: Any, path: str) -> Callable[[int], None]:
    def call(_index: int) -> None:
        response = browser.get(path)
        assert response.status_code == 200, response.text

    return call


@pytest.mark.timing
def test_the_routes_of_the_releases_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    hub = desk.hub
    seed = Seed(hub.pool, desk.org, hub.clock())
    repo = seed.repo(f"{OWNER}/{NAME}")
    seed.pull(repo, NUMBER, node_id="PR_timed", github_id=GITHUB_ID)
    task = seed.task(str(desk.wg), str(scene.admin.id))
    values = {"org": scene.org, "wg": desk.wg, "admin": scene.admin.id, "now": hub.clock(), "repo": repo}
    for statement in (TASKS, OTHER_PULLS, OTHER_TASKS, f"ANALYZE {', '.join(TABLES)}"):
        owner.execute(statement, values)  # the seed, outside the hub's figures
    # the task of the measured save also holds a link, so its release is the one the pull request's answer names
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at,"
        " pull_id) VALUES (%(id)s, %(org)s, %(repo)s, %(number)s, %(task)s, %(id)s, 'created', 'operation',"
        " %(now)s, %(github_id)s)",
        {**values, "id": seed.id(), "number": NUMBER, "task": task, "github_id": GITHUB_ID},
    )
    quiet(migrated_db, *TABLES)
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    paths = {
        "pull": f"/v1/orgs/{scene.org}/pulls/{OWNER}/{NAME}/{NUMBER}/merge-release",
        "task": f"/v1/tasks/{task}/merge-release",
    }
    measured: dict[str, list[float]] = {}

    def save(path: str, *, changing: bool) -> Callable[[int], None]:
        def call(index: int) -> None:
            wanted = "review1" if changing and index % 2 == 0 else "inherit"  # an even count ends with `inherit`
            response = scene.admin.browser.put(path, json={"merge_after": wanted})
            assert response.status_code == 200, response.text
            assert response.json()["merge_after"] == wanted

        return call

    def measure(name: str, call: Callable[[int], None], count: int) -> None:
        durations = []
        for index in range(count):
            before = len(timer.seen)
            call(index)
            assert len(timer.seen) == before + 1
            durations.append(timer.seen[-1])
        measured[name] = durations

    for path in paths.values():
        for index in range(WARM):
            _read(scene.reader.browser, path)(index)
            save(path, changing=True)(index)
    gc.collect()
    for name, path in paths.items():
        measure(f"{name}, read", _read(scene.reader.browser, path), CALLS)
        measure(f"{name}, changing", save(path, changing=True), CALLS)
        measure(f"{name}, unchanged", save(path, changing=False), CALLS)
    with Holder(migrated_db, AUDIT_LOCK).holds_running():
        for name, path in paths.items():
            measure(f"{name}, changing, audit lock held", save(path, changing=True), HELD_CALLS)
            measure(f"{name}, unchanged, audit lock held", save(path, changing=False), HELD_CALLS)
    # changing saves last: the newest successful answer of each route is a change (`scripts/measure_response_time.py`)
    for name, path in paths.items():
        measure(f"{name}, changing, last", save(path, changing=True), 2)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    statements = [item for item in found.snapshot().statements if "merge-release" in item.owner]
    assert statements, [item.owner for item in found.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.owner, item.shape.text[:80])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), over
    slow = [
        (item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements if item.largest >= BOUND_SECONDS
    ]
    assert slow == []


Pull = tuple[UUID, int]
DUE_CALLS = 50
"""Calls of each form of `hubfacts.due`, none left out as a warm-up."""
STORE_PAGES = 50
"""Pages of the job of each case of `mergereleases.store`, none left out as a warm-up."""
REVIEWED = """
UPDATE hub.core_pull SET review2_on_head = false, review2_result = NULL, ci = 'success', base = 'develop',
  release = false, created_at = created_at - interval '1 day', node_id = 'PR_' || r.github_id || '_' || number,
  github_id = r.github_id * 10000 + number
FROM (SELECT id, github_id FROM hub.core_repo) r(repo, github_id)
WHERE r.repo = repo_id AND org_id = %(org)s AND number %% 4 = 0
"""
"""Every finished pull request of the seed has a clean Review 1 alone, into `develop`, GitHub's IDs as the mirror's row
names them, and is older than the operations of its tasks."""
NAMED_BY_ID = """
ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER;
UPDATE hub.core_pull_task ct SET pull_id = p.github_id FROM hub.core_pull p WHERE p.repo_id = ct.repo_id
  AND p.number = ct.number AND p.org_id = %(org)s AND p.number %% 4 = 0 AND ct.source = 'operation'
  AND ct.role IN ('created', 'adopted');
ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER
"""
"""Their creations and adoptions named them by GitHub's ID, as an operation does (`mergerules.TASK_RELEASE`)."""
MIRRORED = """
UPDATE hub.gh_pull SET created_at = created_at - interval '1 day' WHERE owner = 'dfxswiss' AND number %% 4 = 0
"""
"""The mirror's rows of them keep the same creation time."""
RELEASED_PULLS = """
INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at, pull_node_id)
SELECT repo_id, number, org_id, true, %(org)s, %(now)s, node_id FROM hub.core_pull
WHERE org_id = %(org)s AND number %% 4 = 0 AND number %% 50 <> 0 ORDER BY repo_id DESC, number DESC LIMIT 5
RETURNING repo_id, number
"""
"""Five released pull requests, the last ones in the order of the keys that a task wrote to (`timing_links`), so all
others lie before them."""
RELEASED_TASK = """
INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at)
SELECT task_id, org_id, true, %(org)s, %(now)s FROM hub.core_pull_task WHERE org_id = %(org)s AND number %% 4 = 0
AND source = 'operation' AND pull_id IS NOT NULL ORDER BY task_id LIMIT 1
"""
"""One released task; it created or adopted the pull request of the same number in every repository."""
RELEASED_ONES = """
SELECT p.repo_id, p.number FROM hub.core_pull p WHERE p.org_id = %(org)s AND p.number %% 4 = 0 AND (
  EXISTS (SELECT 1 FROM hub.core_pull_merge_release m WHERE m.repo_id = p.repo_id AND m.number = p.number)
  OR EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.task_merge_release m ON m.task_id = ct.task_id
    WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND ct.source = 'operation' AND ct.pull_id = p.github_id))
"""
LINKED_TASKS, LINKED_PULLS = 50, 500
MANY_LINKS = f"""
ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER;
WITH made AS (
  INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
  SELECT {V7}, %(org)s, %(org)s, %(org)s, 'working', %(now)s, %(now)s, %(now)s
  FROM generate_series(1, {LINKED_TASKS}) i RETURNING id
), released AS (
  INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at)
  SELECT id, %(org)s, true, %(org)s, %(now)s FROM made
)
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at, pull_id)
SELECT {V7}, %(org)s, p.repo_id, p.number, m.id, {V7}, r.role, 'operation', %(now)s, p.github_id FROM made m
CROSS JOIN (SELECT repo_id, number, github_id FROM hub.core_pull WHERE org_id = %(org)s AND number %% 4 = 0
  ORDER BY repo_id, number LIMIT {LINKED_PULLS}) p CROSS JOIN (VALUES ('created'), ('adopted')) r(role);
ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER
"""
"""A page of released tasks that each have 1,000 links, two to each of 500 pull requests."""
ENDED_ONES = """
UPDATE hub.core_pull SET state = 'merged', merged_at = updated_at, closed_at = updated_at
WHERE org_id = %(org)s AND number %% 4 = 1
"""
"""A quarter of the seed's pull requests, all of them open before, ended: 250 pages that pass over the open ones."""
ALL_DUE = """
UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = false,
  review2_result = NULL, ci = 'success', draft = false, mergeable = 'clean' WHERE repo_id = ANY(%(repos)s);
UPDATE hub.core_pull_facts SET built_at = %(now)s - interval '8 minutes' WHERE repo_id = ANY(%(repos)s)
"""
"""Every pull request of the repositories has a clean Review 1 alone and facts that expire (`hubfacts.RENEW_S`)."""


def released(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, str, Any, tuple[set[Pull], set[Pull]]]:
    """The volume of the module docstring with the switch `hub_self_merge` on: the hub, the organization, the time and
    the released pull requests with a clean Review 1, those released by themselves and all of them."""
    hub, _scene, org, now = seeded(checkpoints, owner, migrated_db, monkeypatch)
    values = {"org": org, "now": now}
    owner.execute(REVIEWED, values)
    owner.execute(MIRRORED, values)
    for statement in NAMED_BY_ID.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    five = {(repo, int(number)) for repo, number in owner.execute(RELEASED_PULLS, values).fetchall()}
    owner.execute(RELEASED_TASK, values)
    quiet(migrated_db, "hub.core_pull", *TABLES)
    monkeypatch.setattr(selfmerge, "_BOUND", [True])
    assert owner.execute("SELECT count(*) FROM hub.core_merge_rule WHERE org_id = %s", (org,)).fetchone() == (0,)
    ones = {(repo, int(number)) for repo, number in owner.execute(RELEASED_ONES, values).fetchall()}
    assert len(five) == 5
    assert five < ones, "the released task has no pull request"
    return hub, org, now, (five, ones)


def round_of(
    connection: psycopg.Connection[Any], statement: str, window: int, params: dict[str, Any]
) -> tuple[set[Pull], list[float]]:
    """The windows of `statement` from the start until a short one ends the round, as the sweeps read them: the pull
    requests the round finds and the seconds of every call, the first cold one included."""
    text = statement.replace("{pulls}", "").replace("{window}", str(window))
    found: set[Pull] = set()
    durations: list[float] = []
    after = hubdecide.FINISHED_START
    while True:
        started = time.perf_counter()
        rows = connection.execute(text, {**params, "after_repo": after[0], "after_number": after[1]}).fetchall()
        durations.append(time.perf_counter() - started)
        found |= {(row[0], int(row[1])) for row in rows if row[3] is True}
        if len(rows) < window:
            return found, durations
        after = (rows[-1][0], int(rows[-1][1]))


def tell(work: str, name: str, durations: list[float]) -> None:
    print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)], "calls", len(durations))
    measured_work(work, max(durations), name)


@pytest.mark.timing
def test_the_selections_that_ask_for_a_release_are_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A round of each selection over 12,500 pull requests with a clean Review 1, no rule and few releases. Before, the
    release was a condition of the window of `_UNLINKED_REVIEWED`: each call walked every one of them."""
    hub, org, now, (five, ones) = released(checkpoints, owner, migrated_db, monkeypatch)
    params: dict[str, Any] = {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S)}
    with hub.pool.connection() as connection:
        found, durations = round_of(connection, hubdecide._REVIEWED_ONCE, hubdecide.FINISHED_WINDOW_LIMIT, params)
    tell("merge_releases.reviewed_once", "hubdecide._REVIEWED_ONCE, no rule", durations)
    assert five <= found <= ones
    params |= unlinked.left_alone(None)
    for case in ("the seed's links", "no pull request linked"):
        if case.startswith("no"):
            closed(owner, migrated_db, org, now)
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute(hubdecide.NO_JIT)
            found, durations = round_of(
                connection, hubdecide._UNLINKED_REVIEWED, hubdecide.UNLINKED_ASKED_LIMIT, params
            )
        tell("merge_releases.unlinked_reviewed", f"hubdecide._UNLINKED_REVIEWED, no rule, {case}", durations)
        assert found <= ones
        if case.startswith("no"):  # an open link decides the others
            assert five <= found


@pytest.mark.timing
def test_the_store_of_what_the_page_shows_is_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`mergereleases.store` for pages as the job `coordinator.next_steps` hands them over, `nextstore.PAGE` pull
    requests each: every row new, every row changed, and nothing changed as in nearly every pass."""
    hub, org, now, (_five, ones) = released(checkpoints, owner, migrated_db, monkeypatch)
    # the released ones first, so that a page writes them too
    rows = owner.execute("SELECT id, repo_id, number FROM hub.core_pull WHERE org_id = %s ORDER BY id", (org,))
    listed = sorted(rows.fetchall(), key=lambda row: ((row[1], int(row[2])) not in ones, row[0]))
    size = nextstore.PAGE
    pages = [[row[0] for row in listed[start : start + size]] for start in range(0, STORE_PAGES * size, size)]
    for case, written in (("new", size), ("changed", size), ("unchanged", 0)):
        if case == "changed":
            owner.execute("UPDATE hub.core_pull_merge_after SET releasable = NOT releasable")
        durations = []
        for page in pages:
            with hub.pool.connection() as connection, connection.transaction():
                started = time.perf_counter()
                changed = mergereleases.store(connection, page, now)
                durations.append(time.perf_counter() - started)
            assert len(changed) == written
        tell("merge_releases.store", f"mergereleases.store, {size} pull requests, {case}", durations)
    released_ = owner.execute("SELECT count(*) FROM hub.core_pull_merge_after WHERE level IN ('pull', 'task')")
    assert released_.fetchone() != (0,)


def released_tasks(connection: psycopg.Connection[Any]) -> tuple[list[tuple[UUID, bool]], list[float]]:
    """The rows of every page of `mergestore._RELEASED_TASKS`, and the seconds of each."""
    after = mergestore.NOWHERE
    seen: list[float] = []
    tasks: list[tuple[UUID, bool]] = []
    while len(tasks) % mergestore.PAGE == 0:
        started = time.perf_counter()
        values = {"after": after, "page": mergestore.PAGE}
        rows = connection.execute(mergestore._RELEASED_TASKS, values).fetchall()
        seen.append(time.perf_counter() - started)
        if not rows:
            break
        tasks += rows
        after = rows[-1][0]
    return tasks, seen


@pytest.mark.timing
def test_the_pages_an_event_asks_for_are_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page of the job `automerge.merge_after` as its pass runs it, read and stored in one transaction: of two
    repositories with 1,000 open pull requests each, of a released task, of one pull request, and, as after a queue that
    ran over, of every pull request that ended and of every release beside 50,000 others of each kind, in the end with
    50 released tasks that each have 1,000 links; each once with every answer new and once with none changed, as after
    most events. And the statement that reads the released tasks, over all of them."""
    hub, org, now, (five, _ones) = released(checkpoints, owner, migrated_db, monkeypatch)
    context = hub.app.state.hub
    durations: list[float] = []
    page = mergestore._page

    def timed(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        try:
            return page(*args, **kwargs)
        finally:
            durations.append(time.perf_counter() - started)

    monkeypatch.setattr(mergestore, "_page", timed)
    monkeypatch.setattr(frames, "send", lambda _orgs: None)
    [(task,)] = owner.execute("SELECT task_id FROM hub.task_merge_release WHERE released").fetchall()
    for statement in (OTHER_PULLS, OTHER_TASKS):
        owner.execute(statement, {"org": org, "admin": org, "now": now})
    quiet(migrated_db, *TABLES)
    keys = sorted(five)
    repos = sorted({repo for repo, _number in keys})[:1]
    others = owner.execute("SELECT id FROM hub.core_repo WHERE NOT (id = ANY(%s)) ORDER BY id LIMIT 1", (repos,))
    repos += [row[0] for row in others.fetchall()]
    asks: dict[str, Callable[[], None]] = {
        "a repository": lambda: asked.repos(repos),
        "a task": lambda: asked.task(task, UUID(org)),
        "one pull request": lambda: asked.pulls(keys),
        "every release": lambda: asked.ask([(asked.RELEASES,)]),
        "every ended one": lambda: asked.ask([(asked.ENDED,)]),
    }
    many = f"every release, {LINKED_TASKS} tasks with {2 * LINKED_PULLS} links each"
    asks[many] = asks["every release"]
    ended = 0
    for name, ask in asks.items():
        if name == "every ended one":
            ended = owner.execute(ENDED_ONES, {"org": org}).rowcount
            quiet(migrated_db, "hub.core_pull")
        if name == many:
            for statement in MANY_LINKS.split(";"):
                owner.execute(statement, {"org": org, "now": now} if "%(" in statement else None)
            quiet(migrated_db, *TABLES)
        for case in ("changed", "unchanged"):
            if case == "changed":
                owner.execute("UPDATE hub.core_pull_merge_after SET releasable = NOT releasable")
            asked.ASKED.clear()
            durations.clear()
            ask()
            mergestore.run_job(context)
            assert durations
            if name == "every ended one":
                assert len(durations) == ended // mergestore.PAGE + 1 > 1, "a page of the ended ones is missing"
            tell("merge_releases.asked", f"a page of mergestore, {name}, {case}", list(durations))
    with hub.pool.connection() as connection:
        tasks, seen = released_tasks(connection)
    assert sum(linked for _task, linked in tasks) == LINKED_TASKS + 1
    tell("merge_releases.asked", "mergestore._RELEASED_TASKS, a page", seen)


@pytest.mark.timing
def test_the_order_of_the_facts_builds_that_asks_for_a_release_is_measured(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`hubfacts.due` on a renewal's turn, of the reader (`urgent` and not) and of the job `pulls.ready` (`told`), over
    two repositories with 2,000 due pull requests; with the switch `hub_self_merge` off, which asks for no release, only
    printed to compare."""
    hub, org, now, (_five, ones) = released(checkpoints, owner, migrated_db, monkeypatch)
    repos = [
        row[0]
        for row in owner.execute(
            "SELECT id FROM hub.core_repo WHERE org_id = %s ORDER BY id DESC LIMIT 2", (org,)
        ).fetchall()
    ]
    for statement in ALL_DUE.split(";"):
        owner.execute(statement, {"repos": repos, "now": now})
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_facts")
    forms: dict[str, dict[str, Any]] = {
        "urgent": {"urgent": True},
        "not urgent": {"urgent": False},
        "told": {"told": []},
        "told, awaited": {"told": [], "awaited": True},
    }
    for on in (False, True):
        monkeypatch.setattr(selfmerge, "_BOUND", [on])
        with hub.pool.connection() as connection:
            for name, form in forms.items():
                durations = []
                for _ in range(DUE_CALLS):
                    started = time.perf_counter()
                    due = hubfacts.due(connection, now, 10, repos=repos, renew=True, **form)
                    durations.append(time.perf_counter() - started)
                label = f"hubfacts.due, a renewal's turn, {name}, hub_self_merge {on}"
                if on:
                    tell("merge_releases.facts_due", label, durations)
                    assert {(pull.repo_id, pull.number) for pull in due} & ones, name
                else:
                    print("ms max/p99/median", label, [round(value, 1) for value in figures(durations)])
