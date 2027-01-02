"""The new hub work of PR-LINK-PULLS (ADR-1316 D-2) within the maximum (KONZEPT E-87, ADR-1191 section 6), at the volume
of `test_pr_stale_people_timing` - 1000 tasks, 620 open links and 6000 that ended - with every link named in the clear
(`hub.pr_link_pull`), half of the tasks closed, `INVOLVED` involvement rows per link and every `ADOPTED_EVERY`-th
open link adopted by an open task (every test, the job's statements too: they read the involvement rows of every closed
task's link). Each case prints its median, p95, slowest call and slowest statement (`report`):

- the settling statement of the job `pulls.linked` in its own transaction, begin to the end of its commit: a pass that
  settles `SETTLE_MAX` links, and the steady state with nothing to settle;
- the statement of the due pull requests of the read (`linked.due`);
- `linked.spread` naming `SETTLE_MAX` links of groups marked same, and with nothing to name (`groups`);
- `POST /v1/workgroups/{wg}/pr-links/pulls` with `linked.NAMES_MAX` (50) items, each a stored name and its audit row;
- `GET /v1/device/core-repos` with 1000 repositories the installation reaches;
- each other transaction of the job under the names lock: a claim of `REPOS_PER_PASS` repositories of
  `PULLS_PER_QUERY` pull requests, one repository's answers and its failures, a hold of the whole claim, `unreadable`
  for the job's own organization and for every other one (`UNREAD_MAX` rows each, every cause new), the keeping of the
  installation's 1000 repositories, and the cause frames of `UNREAD_MAX` links;
- a `pull_request` delivery's hand-off (`handoff.hand_off`) of a named pull request;
- `POST /v1/device/pr-involvement` naming a pull request in the clear (a new link and its naming row);
- with every closed task's link unread past the bound: the open list with its figures (`GET /v1/workgroups/{wg}/
  pr-links?state=unknown`), the single link read and the involvement read of such a link, and the bound's pass
  (`contexts.pr_watch_untold`: its scan, and one link's transaction once its reason is audited).

Every call must stay within the bound, the warm-up calls too; there is one round and no repetition. Last, every writer
that takes the names lock waits behind its longest holder (`Writers`). Marked `timing`: it runs only in a measuring
run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import contextlib
import itertools
import statistics
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from agent_hub import github_access
from agent_hub.contexts import jobs, watch
from agent_hub.crypto import context
from agent_hub.db.pool import transaction
from agent_hub.http import maximum, timing
from agent_hub.pulls import handoff, linked
from agent_hub.pulls.github_app import GitHubApp, RateGuard
from agent_hub.sessions.effects import Effects
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, link_pass
from tests.platform.hub.contexts.test_pr_involvement import done, sealed
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

TASKS, OPEN, ENDED = 1000, 620, 6000
REPOS = 20
WARMUP, RUNS = 5, 40
BUDGET_MS = maximum.DEFAULT_MS
TAG = "substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A'"
"""The tag of the `i`-th link of `seed` (of the form of `hub.pr_link_pull.tag`)."""
SEEDED = ("hub.task", "hub.pr_link", "hub.pr_link_watch", "hub.pr_link_pull", "hub.pr_involvement")
INVOLVED = 20
"""Involvement rows per link of `seed` (132,400 rows): `_DUE`, `_UNREACHED`, `_SETTLE` and the reads read them for
every closed task's link (`watch.WATCHER`)."""
ADOPTED_EVERY = 10
"""Every tenth open link (by its number) is adopted: an open task pushed to its pull request (`seed`), so a closed
task's link of it is the watching device's and the job leaves it out."""


def seed(checkpoints: Checkpoints, model: str) -> None:
    """`TASKS` tasks - copies of the real task row `model` a session opened -, every second closed; `OPEN` open links
    and `ENDED` links with an outcome over them; every link named (`REPOS` repositories outside the core list) and read
    open; `INVOLVED` involvement rows of its own task per link, and one more of an open task for every
    `ADOPTED_EVERY`-th open link (adopted). Only the test's own SQL: the session's requests run before, outside the
    marker of fixture setup."""
    scene, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    desk.execute(
        "INSERT INTO hub.task SELECT (jsonb_populate_record(NULL::hub.task, to_jsonb(t) || jsonb_build_object("
        "'id', (%s::uuid[])[i], 'number', NULL, 'request_operation_id', NULL,"
        " 'rank', t.rank || lpad(i::text, 4, '0') || 'z'))).* FROM hub.task t, generate_series(1, %s) i"
        " WHERE t.id = %s",
        [new_id() for _ in range(TASKS - 1)],  # UUIDv7 as every task's (an audit row names it)
        TASKS - 1,
        model,
    )
    tasks = [str(row[0]) for row in desk.rows("SELECT id FROM hub.task WHERE wg_id = %s ORDER BY id", scene.wg)]
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = ANY(%s::uuid[])", tasks[1::2])
    now = hub.clock()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at, outcome, outcome_at,"
        f" outcome_seen_at) SELECT %s, 1, {TAG}, (%s::uuid[])[1 + i %% %s], %s, %s - make_interval(secs => i),"
        " CASE WHEN i > %s THEN 'merged' END, CASE WHEN i > %s THEN %s END, CASE WHEN i > %s THEN %s END"
        " FROM generate_series(1, %s) i",
        scene.wg,
        tasks,
        len(tasks),
        scene.writer.id,
        now,
        OPEN,
        OPEN,
        now,
        OPEN,
        now,
        OPEN + ENDED,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at, state, github_at,"
        f" read_at, tried_at) SELECT %s, 1, {TAG}, %s, 'example-org/repo-' || (i %% %s), i, 'device', %s,"
        " 'open', %s, %s, %s FROM generate_series(1, %s) i",
        scene.wg,
        scene.org,
        REPOS,
        now,
        now,
        now,
        now,
        OPEN + ENDED,
    )
    sealed_body = "S" * 378 + "Q"
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT gen_random_uuid(), l.wg_id, l.epoch, l.tag, l.task_id, gen_random_uuid(), 'pushed', %s,"
        " l.created_at + make_interval(secs => n), l.created_at + make_interval(secs => n)"
        " FROM hub.pr_link l, generate_series(1, %s) n WHERE l.wg_id = %s",
        sealed_body,
        INVOLVED,
        scene.wg,
    )
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT gen_random_uuid(), p.wg_id, p.epoch, p.tag, %s, gen_random_uuid(), 'pushed', %s, %s, %s"
        " FROM hub.pr_link_pull p WHERE p.number <= %s AND p.number %% %s = 0",
        tasks[0],  # an open task (every second one is closed, from the second on)
        sealed_body,
        now,
        now,
        OPEN,
        ADOPTED_EVERY,
    )
    for table in SEEDED:
        desk.execute(f"ANALYZE {table}")


class Slowest:
    """The slowest hub statement while the timed calls of a case run, as the hub's own timing records it
    (`agent_hub.http.timing.TIMINGS.statement`, every statement of the hub's connections): its milliseconds and shape.
    `report` prints it with the case and starts the next case anew."""

    def __init__(self) -> None:
        self.ms, self.sql = 0.0, ""
        self.lock = threading.Lock()

    @contextlib.contextmanager
    def during(self) -> Iterator[None]:
        original = timing.TIMINGS.statement

        def statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
            with self.lock:
                if seconds * 1000 > self.ms:
                    self.ms, self.sql = seconds * 1000, shape.text
            original(owner, shape, seconds, *limit)

        vars(timing.TIMINGS)["statement"] = statement
        try:
            yield
        finally:
            vars(timing.TIMINGS).pop("statement", None)

    def taken(self) -> str:
        found, self.ms, self.sql = f"{self.ms:.1f} ms ({self.sql[:80]})", 0.0, ""
        return found


SLOWEST = Slowest()


def measured(call: Callable[[], object], before: Callable[[], object] | None = None) -> list[float]:
    """The milliseconds of `RUNS` calls after `WARMUP`, sorted; `before` runs untimed before each call, the calls under
    `SLOWEST`. One round, no repetition: every call, the warm-up ones too, must stay within the bound, so no slow call
    is measured away."""
    timings: list[float] = []
    for index in range(WARMUP + RUNS):
        if before is not None:
            before()
        with SLOWEST.during():
            start = time.perf_counter()
            call()
            took = (time.perf_counter() - start) * 1000
        assert took <= BUDGET_MS, f"call {index + 1} of {WARMUP + RUNS}: {took:.1f} ms"
        if index >= WARMUP:
            timings.append(took)
    return sorted(timings)


def report(name: str, took: list[float]) -> None:
    """One line per case for the log: median, p95 and slowest call, and the slowest statement of its timed calls."""
    p95 = took[-(-len(took) * 95 // 100) - 1]
    print(
        f"{name}: p50 {statistics.median(took):.1f} ms, p95 {p95:.1f} ms, max {took[-1]:.1f} ms,"
        f" slowest statement {SLOWEST.taken()}"
    )


@pytest.fixture
def seeded(checkpoints: Checkpoints, migrated_db: HubDatabase) -> str:
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    with statement_budget.fixture_setup("seeded"):
        seed(checkpoints, task)
    quiet(migrated_db, *SEEDED)
    return task


@pytest.mark.timing
def test_the_jobs_statements_within_the_maximum(checkpoints: Checkpoints, seeded: str) -> None:
    hub, desk, scene = checkpoints.outbox.hub, checkpoints.outbox.desk, checkpoints.scene
    later = timedelta(seconds=linked.RECHECK_OPEN_S + 1)

    def due() -> None:
        with transaction(hub.pool) as connection:
            assert len(linked.due(connection, str(scene.org), hub.clock() + later)) == linked.REPOS_PER_PASS

    took = measured(due)
    report("due pull requests", took)
    assert took[-1] <= BUDGET_MS
    # the open links' pull requests read merged: the settling writes them (the test's own SQL, untimed)
    desk.execute("UPDATE hub.pr_link_pull SET state = 'merged' WHERE number <= %s", OPEN)
    settled: list[int] = []

    def settle() -> None:
        with transaction(hub.pool) as connection:
            settled.append(len(linked.settle(connection, hub.clock())))

    def unsettle() -> None:
        # the links a settling wrote, back to no watch row (the test's own SQL, untimed)
        desk.execute("DELETE FROM hub.pr_link_watch WHERE wg_id = %s", scene.wg)

    took = measured(settle, unsettle)
    assert set(settled) == {linked.SETTLE_MAX}
    report("settling 200 links", took)
    assert took[-1] <= BUDGET_MS
    unsettle()
    while settled[-1]:
        settle()
    took = measured(settle)
    assert set(settled[-RUNS:]) == {0}
    report("settling, nothing to settle", took)
    assert took[-1] <= BUDGET_MS


def unname(database: HubDatabase, wg: str, tags: list[str]) -> None:
    """The naming rows of `tags` removed as the test database's superuser (the test's own SQL, untimed): the hub's own
    role has no DELETE on `hub.pr_link_pull`, and gets none for a test."""
    with database.admin() as admin:
        admin.execute("DELETE FROM hub.pr_link_pull WHERE wg_id = %s AND tag = ANY(%s)", (wg, tags))


def groups(
    checkpoints: Checkpoints, database: HubDatabase, above: int = 0, leave_out: list[str] | None = None
) -> list[str]:
    """`linked.SETTLE_MAX` open links of closed tasks whose pull request's number is above `above` and whose tag is not
    in `leave_out`, marked same, each with a named link that ended (the test's own SQL, untimed), their names removed:
    the most `linked.spread` names in a pass; their tags."""
    desk, wg = checkpoints.outbox.desk, checkpoints.scene.wg
    desk.execute(
        'WITH u AS (SELECT l.epoch, l.tag, row_number() OVER (ORDER BY l.tag COLLATE "C") AS n FROM hub.pr_link l'
        " JOIN hub.task t ON t.id = l.task_id JOIN hub.pr_link_pull p ON p.wg_id = l.wg_id AND p.epoch = l.epoch"
        " AND p.tag = l.tag WHERE l.wg_id = %s AND t.state = 'closed' AND l.outcome IS NULL AND p.number > %s"
        " AND l.tag <> ALL(%s::text[])),"
        ' r AS (SELECT l.tag, row_number() OVER (ORDER BY l.tag COLLATE "C") AS n FROM hub.pr_link l'
        " WHERE l.wg_id = %s AND l.outcome IS NOT NULL)"
        " UPDATE hub.pr_link l SET same_epoch = 1, same_tag = r.tag FROM u JOIN r ON r.n = u.n"
        " WHERE l.wg_id = %s AND l.epoch = u.epoch AND l.tag = u.tag AND u.n <= %s",
        wg,
        above,
        leave_out or [],
        wg,
        wg,
        linked.SETTLE_MAX,
    )
    tags = [
        str(row[0]) for row in desk.rows("SELECT tag FROM hub.pr_link WHERE wg_id = %s AND same_tag IS NOT NULL", wg)
    ]
    assert len(tags) == linked.SETTLE_MAX
    unname(database, wg, tags)
    desk.execute("ANALYZE hub.pr_link")
    desk.execute("ANALYZE hub.pr_link_pull")
    return tags


@pytest.mark.timing
def test_spread_within_the_maximum(checkpoints: Checkpoints, seeded: str, migrated_db: HubDatabase) -> None:
    """`linked.spread` (Review 1 of cfcaa94e): a pass that names `SETTLE_MAX` links of groups marked same (the read of
    its candidates without a lock, then the insert under the names lock), and the steady state with nothing to name
    (the read alone), each in its own transaction, begin to the end of its commit."""
    hub, wg = checkpoints.outbox.hub, checkpoints.scene.wg
    tags = groups(checkpoints, migrated_db)
    named: list[int] = []

    def spread() -> None:
        with transaction(hub.pool) as connection:
            named.append(linked.spread(connection, hub.clock()))

    def unnamed() -> None:
        # the names a call stored, removed again (the test's own SQL, untimed)
        unname(migrated_db, wg, tags)

    took = measured(spread, unnamed)
    assert set(named) == {linked.SETTLE_MAX}
    report("spread, naming 200 links", took)
    assert took[-1] <= BUDGET_MS
    named.clear()
    took = measured(spread)
    assert set(named) == {0}
    report("spread, nothing to name", took)
    assert took[-1] <= BUDGET_MS


@pytest.mark.timing
def test_the_routes_within_the_maximum(checkpoints: Checkpoints, seeded: str) -> None:
    scene = checkpoints.scene
    numbers = itertools.count(1)
    # links of the request's own form, made through the route of a person's link
    task = seeded
    tags = [context.pr_link_tag(context.pr_link_key(WK), "o/r", number) for number in range(1, linked.NAMES_MAX + 1)]
    for tag in tags:
        body = {"epoch": 1, "tag": tag, "sealed": "S" * 378 + "Q", "task_id": task}
        response = scene.writer.browser.post(f"/v1/workgroups/{scene.wg}/pr-links", json=body, extensions=NOT_CONTRACT)
        assert response.status_code == 201, response.text
    path = f"/v1/workgroups/{scene.wg}/pr-links/pulls"

    def name() -> None:
        # each call names the 50 links anew (another number: a member's name replaces a member's)
        number = next(numbers)
        items = [{"epoch": 1, "tag": tag, "repo": "o/r", "number": number} for tag in tags]
        response = scene.writer.browser.post(path, json={"items": items}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text

    took = measured(name)
    report("POST pr-links/pulls (50 items)", took)
    assert took[-1] <= BUDGET_MS
    # the installation's 1000 repositories as the synchronizer keeps them (`hub.installation_reach`)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)",
        scene.org,
        sorted(f"example-org/repo-{index}" for index in range(1000)),
        checkpoints.outbox.hub.clock(),
    )
    state = checkpoints.outbox.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(scene.org)))
    try:
        client = checkpoints.client()

        def listed() -> None:
            response = client.get("/v1/device/core-repos", extensions=NOT_CONTRACT)
            assert response.status_code == 200, response.text
            assert len(response.json()["repositories"]) == 1000

        took = measured(listed)
        report("GET device/core-repos (1000)", took)
        assert took[-1] <= BUDGET_MS
    finally:
        state.hub = original


REACHED = sorted(f"example-org/repo-{index}" for index in range(1000))
"""The installation's repositories of the fixture `reach`: the seed's 20 repositories among them."""


@pytest.fixture
def reach(checkpoints: Checkpoints, seeded: str, migrated_db: HubDatabase) -> str:
    """The seed with the installation's 1000 repositories kept (`hub.installation_reach`), so a delivery of a seeded
    repository belongs to the scene's organization."""
    with statement_budget.fixture_setup("reach"):
        checkpoints.outbox.desk.execute(
            "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)",
            checkpoints.scene.org,
            REACHED,
            checkpoints.outbox.hub.clock(),
        )
        checkpoints.outbox.desk.execute("UPDATE hub.pr_link_pull SET tried_at = NULL")  # every row due
    quiet(migrated_db, "hub.installation_reach", "hub.pr_link_pull")
    return seeded


@pytest.fixture
def unread(checkpoints: Checkpoints, seeded: str, migrated_db: HubDatabase) -> str:
    """The seed with every closed task's link without an outcome past the bound and its named pull request unread
    (`failed`), but the adopted ones (the watching device's): the links the open list, its figures and the bound's
    pass show with their cause."""
    desk = checkpoints.outbox.desk
    with statement_budget.fixture_setup("unread"):
        desk.execute(
            "UPDATE hub.pr_link SET created_at = created_at - interval '1 hour' WHERE wg_id = %s", checkpoints.scene.wg
        )
        desk.execute(
            "UPDATE hub.pr_link_pull p SET read_error = 'failed'"
            " FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
            " WHERE l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag AND l.outcome IS NULL"
            " AND t.state = 'closed' AND p.number %% %s <> 0",
            ADOPTED_EVERY,
        )
    quiet(migrated_db, "hub.pr_link", "hub.pr_link_pull")
    return seeded


@pytest.fixture
def foreign(checkpoints: Checkpoints, seeded: str, migrated_db: HubDatabase) -> str:
    """The seed with every open link's named pull request one of two other organizations' (a member there named it):
    more than `UNREAD_MAX` due rows of other organizations."""
    with statement_budget.fixture_setup("foreign"):
        checkpoints.outbox.desk.execute(
            "UPDATE hub.pr_link_pull SET tried_at = NULL,"
            " org_id = CASE WHEN number <= %s THEN (%s::uuid[])[1 + number %% 2] ELSE org_id END",
            OPEN,
            [new_id(), new_id()],
        )
    quiet(migrated_db, "hub.pr_link_pull")
    return seeded


class Job:
    """The job's transactions of `test_the_jobs_other_transactions_within_the_maximum` on the seed, each in a
    transaction of its own as `pulls.linked` runs them; `fresh` makes every row due again and claims it (untimed)."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.hub, self.desk, self.org = checkpoints.outbox.hub, checkpoints.outbox.desk, str(checkpoints.scene.org)
        self.later = self.hub.clock() + timedelta(seconds=linked.RECHECK_CLOSED_S + 1)
        self.mark = uuid4()
        self.work: list[tuple[str, list[int]]] = []
        self.answers = itertools.count(1)

    def due_again(self) -> None:
        # only the rows a call tried (the fixture made every row untried): the test's own SQL, untimed
        self.desk.execute("UPDATE hub.pr_link_pull SET tried_at = NULL, claim_id = NULL WHERE tried_at IS NOT NULL")

    def unread_again(self) -> None:
        # the rows a call recorded, due and without a cause again, so each call's 250 causes appear (untimed)
        self.desk.execute(
            "UPDATE hub.pr_link_pull SET tried_at = NULL, claim_id = NULL, read_error = NULL WHERE tried_at IS NOT NULL"
        )

    def fresh(self) -> None:
        self.due_again()
        self.mark = uuid4()
        with transaction(self.hub.pool) as connection:
            self.work = linked.claim(connection, self.org, self.later, mark=self.mark)
        assert len(self.work) == linked.REPOS_PER_PASS

    def claim(self) -> None:
        with transaction(self.hub.pool) as connection:
            assert len(linked.claim(connection, self.org, self.later, mark=uuid4())) == linked.REPOS_PER_PASS

    def answer(self) -> None:
        repo, numbers = self.work[0]
        stamp = self.later + timedelta(seconds=next(self.answers))  # newer than the stored state: accepted
        reads = [linked.Read(number, "open", stamp) for number in numbers]
        with transaction(self.hub.pool) as connection:
            assert linked.store_reads(connection, self.org, repo, reads, self.later, mark=self.mark) == len(numbers)

    def fail(self) -> None:
        repo, numbers = self.work[0]
        reads = [linked.Read(number, error="failed") for number in numbers]
        with transaction(self.hub.pool) as connection:
            linked.store_reads(connection, self.org, repo, reads, self.later, mark=self.mark)

    def hold(self) -> None:
        app = cast(GitHubApp, SimpleNamespace(guard=RateGuard()))
        with transaction(self.hub.pool) as connection:
            linked.hold_reads(connection, self.org, self.work, app, self.later, mark=self.mark)

    def unreadable(self, *, own: bool) -> Callable[[], None]:
        def call() -> None:
            causes: list[linked.Link] = []
            with transaction(self.hub.pool) as connection:
                linked.unreadable(connection, self.org, "not_installed", self.later, own=own, causes=causes)
            assert len(causes) == linked.UNREAD_MAX

        return call


@pytest.mark.timing
def test_the_jobs_other_transactions_within_the_maximum(checkpoints: Checkpoints, reach: str) -> None:
    job = Job(checkpoints)
    for name, call, before in (
        ("claim (5 repositories of 50)", job.claim, job.due_again),
        ("one repository's 50 answers", job.answer, job.fresh),
        ("one repository's 50 failures", job.fail, job.fresh),
        ("a hold of the claim (250)", job.hold, job.fresh),
        ("unreadable, the own organization (250)", job.unreadable(own=True), job.unread_again),
    ):
        took = measured(call, before)
        report(name, took)
        assert took[-1] <= BUDGET_MS, name
    scope = github_access.Scope(job.org)
    scope.set_installed(frozenset(REACHED))

    def keep() -> None:
        linked.STATE.kept = (0, 0)
        with transaction(job.hub.pool) as connection:
            linked.keep_installed(connection, scope.org_id, scope.answered())

    took = measured(keep)
    report("keep_installed (1000 repositories)", took)
    assert took[-1] <= BUDGET_MS
    stamps = itertools.count(1)

    def deliver() -> None:
        stamp = (job.later + timedelta(seconds=next(stamps))).isoformat()
        payload = {
            "repository": {"full_name": "example-org/repo-1"},
            "pull_request": {"number": 21, "state": "closed", "merged": False, "updated_at": stamp},
        }
        with transaction(job.hub.pool) as connection:
            handoff.hand_off(connection, "pull_request", payload, 1, job.later)

    took = measured(deliver)
    report("a delivery's hand-off", took)
    assert took[-1] <= BUDGET_MS
    linked.STATE.kept = (0, 0)


@pytest.mark.timing
def test_unreadable_for_every_other_organization_within_the_maximum(checkpoints: Checkpoints, foreign: str) -> None:
    job = Job(checkpoints)
    took = measured(job.unreadable(own=False), job.unread_again)
    report("unreadable, every other organization (250)", took)
    assert took[-1] <= BUDGET_MS


@pytest.mark.timing
def test_the_reads_of_unread_links_within_the_maximum(checkpoints: Checkpoints, unread: str) -> None:
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    keys = [
        (UUID(str(row[0])), int(row[1]), str(row[2]))
        for row in desk.rows(
            "SELECT p.wg_id, p.epoch, p.tag FROM hub.pr_link_pull p WHERE p.read_error IS NOT NULL ORDER BY p.tag"
        )
    ]
    assert len(keys) > linked.UNREAD_MAX
    tag = keys[0][2]
    browser = scene.writer.browser
    link_pass(checkpoints)
    for name, path in (
        ("the open list with its figures", f"/v1/workgroups/{scene.wg}/pr-links?state=open"),
        ("the list of the unknown links", f"/v1/workgroups/{scene.wg}/pr-links?state=unknown"),
        ("the single link read", f"/v1/workgroups/{scene.wg}/pr-links/1/{tag}"),
        ("the involvement read", f"/v1/workgroups/{scene.wg}/pr-involvement/1/{tag}"),
    ):

        def get(path: str = path) -> None:
            response = browser.get(path, extensions=NOT_CONTRACT)
            assert response.status_code == 200, response.text

        took = measured(get)
        report(name, took)
        assert took[-1] <= BUDGET_MS, name
    status = browser.get(f"/v1/workgroups/{scene.wg}/pr-links?state=open", extensions=NOT_CONTRACT).json()
    assert status["counts"]["unknown"] >= len(keys)

    def frames() -> None:
        with hub.pool.connection() as connection:
            linked.cause_frames(connection, Effects(), keys[: linked.UNREAD_MAX], hub.clock())

    took = measured(frames)
    report("cause frames of 250 links", took)
    assert took[-1] <= BUDGET_MS
    job = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    started = time.perf_counter()
    with SLOWEST.during():
        audited = jobs.pr_watch_untold(job)
    took_ms = (time.perf_counter() - started) * 1000
    print(f"the bound's first pass: {audited} links audited in {took_ms:.1f} ms, slowest statement {SLOWEST.taken()}")
    assert audited >= len(keys)

    def scan() -> None:
        with transaction(hub.pool) as connection:
            assert watch.untold_scan(connection, now=hub.clock(), online_seconds=120)[0] == []

    took = measured(scan)
    report("the bound's scan", took)
    assert took[-1] <= BUDGET_MS

    def one() -> None:
        with transaction(hub.pool) as connection:
            watch.untold_link(connection, keys[0], now=hub.clock(), online_seconds=120, effects=Effects())

    took = measured(one)
    report("the bound's transaction of one audited link", took)
    assert took[-1] <= BUDGET_MS


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Iterator[Ops]:
    state = checkpoints.outbox.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(checkpoints.scene.org)))
    yield Ops(checkpoints.outbox, fleet)
    state.hub = original


@pytest.mark.timing
@pytest.mark.parametrize("adopted", [False, True], ids=["new-link", "adoption-taken-over"])
def test_the_involvement_route_naming_a_pull_request_within_the_maximum(
    seeded: str, ops: Ops, *, adopted: bool
) -> None:
    """A creation with a new link, and one that takes over the link another task's adoption made before."""
    _task, session = ops.session()
    _other, adopter = ops.session()
    numbers = itertools.count(1)
    asked: list[tuple[int, str]] = []

    def send(one: str, role: str, number: int, operation: str) -> None:
        tag = context.pr_link_tag(context.pr_link_key(WK), "example-org/repo-1", number)
        task, wg = ops.scene.sessions[one]
        body: dict[str, Any] = {
            "session_id": one,
            "operation_id": operation,
            "epoch": 1,
            "tag": tag,
            "role": role,
            "sealed": sealed(task, f"device:{one}", tag=tag, wg=wg),
            "pull": {"repo": "example-org/repo-1", "number": number},
        }
        response = ops.fleet.client(ops.device).post("/v1/device/pr-involvement", json=body, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text

    def before() -> None:
        number = next(numbers)
        if adopted:
            send(adopter, "adopted", number, done(ops, adopter, "github.create_pull_request"))
        asked.append((number, done(ops, session, "github.create_pull_request")))

    def involve() -> None:
        send(session, "created", *asked[-1])

    took = measured(involve, before)
    report(f"POST device/pr-involvement with pull{', an adoption taken over' if adopted else ''}", took)
    assert took[-1] <= BUDGET_MS
    links = ops.desk.rows("SELECT count(*) FROM hub.pr_link WHERE session_id = ANY(%s::uuid[])", [adopter])
    assert links == [(0,)]


HELD_BY_MEMBERS = 100
"""The open links (numbers 1 to 100 of the seed) a member named in the fixture `members`: the first 50 the holder of
`test_every_names_lock_waiter_behind_its_longest_holder_within_the_maximum` renames, the other 50 a waiting member's
request."""


@pytest.fixture
def members(checkpoints: Checkpoints, reach: str, migrated_db: HubDatabase) -> str:
    """The seed with the installation's repositories kept (`reach`) and `HELD_BY_MEMBERS` open links named by a member,
    each with a watch row a rename sets back to `checking` (the most rows a member's request writes)."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    with statement_budget.fixture_setup("members"):
        desk.execute(
            "UPDATE hub.pr_link_pull SET source = 'member', named_by = %s WHERE number <= %s",
            scene.writer.id,
            HELD_BY_MEMBERS,
        )
        desk.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
            " SELECT wg_id, epoch, tag, 'closed', now(), now() FROM hub.pr_link_pull WHERE number <= %s"
            " ON CONFLICT DO NOTHING",
            HELD_BY_MEMBERS,
        )
    quiet(migrated_db, "hub.pr_link_pull", "hub.pr_link_watch")
    return reach


class Contention:
    """One holder of the names lock (`linked.NAMES_LOCK`) in a thread of its own, in its real transaction, and the
    waiters started the moment the holder's own `linked.lock_names` returned (no sleep anywhere): a waiter's time
    includes its wait for the rest of the holder's transaction, its commit included."""

    def __init__(self, checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub, self.desk = checkpoints.outbox.hub, checkpoints.outbox.desk
        self.held: list[float] = []
        self.holding: threading.Thread | None = None
        self.locked = threading.Event()
        original = linked.lock_names

        def lock_names(connection: Any) -> None:
            original(connection)
            if threading.current_thread() is self.holding:
                self.locked.set()  # the holder goes on at once; only the waiters start now

        monkeypatch.setattr(linked, "lock_names", lock_names)

    def once(self, hold: Callable[[Any], object], waiters: list[Callable[[], object]]) -> list[float]:
        """The milliseconds of each waiter, started together once the holder holds the lock (the first on this thread,
        the others on threads of their own); asserts that the waiters started while the holder still held it."""
        failures: list[BaseException] = []
        ended: list[float] = []

        def holder() -> None:
            try:
                with transaction(self.hub.pool) as connection:
                    hold(connection)
            except BaseException as caught:
                failures.append(caught)
            ended.append(time.perf_counter())

        self.locked.clear()
        self.holding = threading.Thread(target=holder)
        self.holding.start()
        assert self.locked.wait(10), "the holder never took the names lock"
        start = time.perf_counter()
        took: dict[int, float] = {}

        def timed(index: int, waiter: Callable[[], object]) -> None:
            try:
                waiter()
            except BaseException as caught:
                failures.append(caught)
            took[index] = (time.perf_counter() - start) * 1000

        others = [threading.Thread(target=timed, args=(index, w)) for index, w in enumerate(waiters) if index]
        for other in others:
            other.start()
        timed(0, waiters[0])
        for other in [*others, self.holding]:
            other.join(30)
        assert failures == [], failures
        assert ended, "the holder did not end"
        assert ended[0] > start, "no waiter overlapped the holder"
        self.held.append((ended[0] - start) * 1000)
        return [took[index] for index in range(len(waiters))]

    def measured(
        self, hold: Callable[[Any], object], waiter: Callable[[], object], before: Callable[[], object]
    ) -> list[float]:
        """`measured` for one waiter behind `hold`: every call within the bound, the warm-up ones too."""
        timings: list[float] = []
        for index in range(WARMUP + RUNS):
            before()
            with SLOWEST.during():  # the holder's and the waiter's statements, the wait for the lock among them
                took = self.once(hold, [waiter])[0]
            assert took <= BUDGET_MS, f"call {index + 1} of {WARMUP + RUNS}: {took:.1f} ms"
            if index >= WARMUP:
                timings.append(took)
        return sorted(timings)


class Writers:
    """Every writer of the naming rows of `test_every_names_lock_waiter_behind_its_longest_holder_within_the_maximum`,
    as the hub runs it: the holders take a connection of their transaction (`Contention.once`), the waiters run
    whole."""

    def __init__(self, checkpoints: Checkpoints, ops: Ops, database: HubDatabase) -> None:
        self.scene, self.hub, self.ops, self.database = checkpoints.scene, checkpoints.outbox.hub, ops, database
        self.job = Job(checkpoints)
        self.user, self.wg, self.org = UUID(self.scene.writer.id), UUID(self.scene.wg), str(self.scene.org)
        rows = checkpoints.outbox.desk.rows(
            "SELECT tag, repo FROM hub.pr_link_pull WHERE number <= %s ORDER BY number", HELD_BY_MEMBERS
        )
        self.held, self.asked = rows[:50], rows[50:]
        self.numbers, self.stamps, self.involved = (
            itertools.count(100_000),
            itertools.count(1),
            itertools.count(500_000),
        )
        self.app = cast(GitHubApp, SimpleNamespace(guard=RateGuard()))
        self.task, self.session = ops.session()
        self.operations: list[str] = []
        self.checkpoints, self.desk = checkpoints, checkpoints.outbox.desk
        self.grouped: list[str] | None = None

    # the holders (each in the holder's transaction)

    def spread(self, connection: Any) -> None:
        """The job's naming of 200 links of groups marked same: its insert under the names lock."""
        assert linked.spread(connection, self.hub.clock()) == linked.SETTLE_MAX

    def unspread(self) -> None:
        # the groups made at the first call, none of the members' links (left out by tag: the renames gave them numbers
        # from 100000 on), and the names `spread` stored removed again before every call (the test's own SQL, untimed);
        # `spread` holds last, so the other holders and waiters run on every closed task's link named, and its last
        # call leaves them named
        if self.grouped is None:
            members = [str(tag) for tag, _repo in [*self.held, *self.asked]]
            self.grouped = groups(self.checkpoints, self.database, above=HELD_BY_MEMBERS, leave_out=members)
            return
        unname(self.database, str(self.wg), self.grouped)

    def rename(self, connection: Any) -> None:
        """The longest request: a member's request renaming 50 links, each with its watch row."""
        items = [linked.Naming(1, str(tag), str(repo), next(self.numbers)) for tag, repo in self.held]
        found = linked.named_by_member(
            connection, self.user, self.wg, items, now=self.hub.clock(), effects=Effects(), online_seconds=120
        )
        assert found["named"] == len(items)

    def unread(self, connection: Any) -> None:
        """The job's longest: 250 causes recorded without a request to GitHub."""
        linked.unreadable(connection, self.org, "not_installed", self.job.later, own=True)

    def held_claim(self, connection: Any) -> None:
        """The job's hold of a whole claim (250 pull requests)."""
        linked.hold_reads(connection, self.org, self.job.work, self.app, self.job.later, mark=self.job.mark)

    def delivery(self, connection: Any) -> None:
        stamp = (self.job.later + timedelta(seconds=next(self.stamps))).isoformat()
        payload = {
            "repository": {"full_name": "example-org/repo-1"},
            "pull_request": {"number": 201, "state": "closed", "merged": False, "updated_at": stamp},
        }
        handoff.hand_off(connection, "pull_request", payload, 1, self.job.later)

    # the waiters (each whole)

    def operation(self) -> None:
        self.operations.append(done(self.ops, self.session, "github.create_pull_request"))

    def report_pull(self) -> None:
        """A device's report naming a pull request (`POST /v1/device/pr-involvement`)."""
        number = next(self.involved)
        tag = context.pr_link_tag(context.pr_link_key(WK), "example-org/repo-1", number)
        _task, wg_id = self.ops.scene.sessions[self.session]
        body: dict[str, Any] = {
            "session_id": self.session,
            "operation_id": self.operations[-1],
            "epoch": 1,
            "tag": tag,
            "role": "created",
            "sealed": sealed(self.task, f"device:{self.session}", tag=tag, wg=wg_id),
            "pull": {"repo": "example-org/repo-1", "number": number},
        }
        client = self.ops.fleet.client(self.ops.device)
        response = client.post("/v1/device/pr-involvement", json=body, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text

    def member_request(self) -> None:
        """A member's request renaming the other 50 links (`POST /v1/workgroups/{wg}/pr-links/pulls`)."""
        items = [{"epoch": 1, "tag": tag, "repo": repo, "number": next(self.numbers)} for tag, repo in self.asked]
        path = f"/v1/workgroups/{self.scene.wg}/pr-links/pulls"
        response = self.scene.writer.browser.post(path, json={"items": items}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text

    def whole(self, call: Callable[[Any], object]) -> Callable[[], None]:
        def run() -> None:
            with transaction(self.hub.pool) as connection:
                call(connection)

        return run

    def answers(self, connection: Any) -> None:
        """One repository's answers of the claim (a rename may have moved some of its rows meanwhile)."""
        repo, claimed = self.job.work[0]
        reads = [
            linked.Read(number, "open", self.job.later + timedelta(seconds=next(self.stamps))) for number in claimed
        ]
        linked.store_reads(connection, self.org, repo, reads, self.job.later, mark=self.job.mark)

    def claim(self, connection: Any) -> None:
        linked.claim(connection, self.org, self.job.later, mark=uuid4())

    def pairs(self) -> list[tuple[str, Callable[[Any], object], str, Callable[[], object], Callable[[], object]]]:
        """`(holder, hold, waiter, wait, before)`: every waiter behind every holder it can meet. The job's transactions
        never wait for each other: `claim` and `unreadable` try `LOCK_KEY` (a second pass gets nothing instead of
        waiting), and one pass runs its transactions one after another."""
        job = self.job

        def nothing() -> None:
            pass

        requests = [
            ("POST device/pr-involvement", self.report_pull, self.operation),
            ("POST pr-links/pulls (50)", self.member_request, nothing),
            ("a delivery's hand-off", self.whole(self.delivery), nothing),
        ]
        passes = [
            ("claim", self.whole(self.claim), job.due_again),
            ("one repository's answers", self.whole(self.answers), job.fresh),
            ("a hold of the claim", self.whole(self.held_claim), job.fresh),
            ("unreadable (250)", self.whole(self.unread), job.unread_again),
        ]
        holders = [
            ("a member's rename of 50", self.rename, nothing, requests + passes),
            ("unreadable (250)", self.unread, job.unread_again, requests),
            ("a hold of 250", self.held_claim, job.fresh, requests),
            ("spread naming 200", self.spread, self.unspread, requests),
        ]
        found: list[tuple[str, Callable[[Any], object], str, Callable[[], object], Callable[[], object]]] = []
        for holder, hold, prepare, waiters in holders:
            for waiter, wait, before in waiters:

                def both(prepare: Callable[[], object] = prepare, before: Callable[[], object] = before) -> None:
                    prepare()
                    before()

                found.append((holder, hold, waiter, wait, both))
        return found


@pytest.mark.timing
def test_every_names_lock_waiter_behind_its_longest_holder_within_the_maximum(
    checkpoints: Checkpoints, members: str, ops: Ops, monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    """ADR-1191 section 2 (every wait inside the hub counts): every request and job transaction that takes the names
    lock, started the moment a real holder holds it, at this volume; the holders are the longest of each kind - a
    member's request renaming 50 links (each with its watch row), `unreadable` recording 250 causes, a hold of a
    claim of 250 pull requests and `spread` naming 200 links (a delivery's hand-off holds it for under a millisecond:
    a waiter here, no holder worth a wait). Each waiter's time includes its wait for the rest of the holder's
    transaction; its statements fall under the statement budget like every hub statement (`Writers.pairs`). Last,
    three waiters at once behind the member's rename: a device's report, a delivery and the job's `unreadable` - one of
    each writer that runs on its own schedule (the devices, the relay, the job); more members' requests at the same
    moment are not realistic (a member runs `pr name` once per workgroup)."""
    writers, lock = Writers(checkpoints, ops, migrated_db), Contention(checkpoints, monkeypatch)
    for holder, hold, waiter, wait, before in writers.pairs():
        lock.held.clear()
        took = lock.measured(hold, wait, before)
        report(f"{waiter} behind {holder}", took)
        print(f"  the holder held it for at most {max(lock.held):.1f} ms after the waiter started")
        assert took[-1] <= BUDGET_MS
    queue: list[list[float]] = []
    three: list[Callable[[], object]] = [
        writers.report_pull,
        writers.whole(writers.delivery),
        writers.whole(writers.unread),
    ]
    for index in range(WARMUP + RUNS):
        writers.operation()
        writers.job.unread_again()
        with SLOWEST.during():
            took = lock.once(writers.rename, three)
        assert max(took) <= BUDGET_MS, f"round {index + 1}: {took}"
        if index >= WARMUP:
            queue.append(took)
    # the slowest statement of the three waiters' rounds is printed with the first of them
    for column, name in enumerate(("POST device/pr-involvement", "a delivery's hand-off", "unreadable (250)")):
        report(f"{name}, one of three waiters behind a member's rename of 50", sorted(row[column] for row in queue))
