"""U-HUB-contexts, U-HUB-pulls (timing, ADR-1191): how long a route of the Agent API waits for the writers of a core
repository's heads (`agent_hub.pulls.locks`), on a real PostgreSQL.

A device's involvement row and a task that is created, closed or opened again take the repository's claim lock and then
write the rows of its pull requests, in the case of the task all of them under the global audit lock. A push, the first
page of a reconciliation and the read of a pull request hold such rows, the read also the claim lock, until their
transaction ends. So the length of each hold is part of the time of these routes, whose maximum is 500 ms for every
single request.

Volume: `OPEN` open pull requests into `develop`, all of them ready to merge with a current merge state, so that a
move of the base writes every one of them and changes its class, and `ENDED` ended ones; a coordinated repository whose
light checks the platform runs; three listed branches and the read pull request with `CHECKS` checks each. That is
about three times the most open pull requests the hub's own repository had (360, `agent_hub.automerge.hubfacts`).
Beside them `FORMER` branches that were listed once and keep their row, and the numbers of `MOVED` other branches that
were pushed once (`agent_hub.pulls.moves`): one for every pull request and about three times as many again, since
neither table loses a row.

Each round starts one holder in the hub's own code and, the moment it holds the rows, all at once: the report of a
device that names a pull request (`POST /v1/device/pr-involvement`), the close of a task that worked on `LINKS` of them
(`POST /v1/tasks/{task}/close`), the prompt that opens another such task again (`POST /v1/tasks/{task}/prompts`), the
creation of a task that the titles of `LINKS` others name (`POST /v1/tasks`) and the read of another pull request, which
waits for the heads. The four of the Agent API wait for the holder and one after the other for the audit lock.

Each time counts from before the holder's locking statement: a request that reached the first row the moment it was
locked waits for that statement too. So a figure is the longest a request can wait for this hold, not the time of the
request that was sent. It ends with the answer: the scheduler's worker places the session of a created or reopened task
after it, as in production beside the other requests, and the client does not wait for it (`scheduler_hold.unwaited`).

Before the first round every connection of the hub's pool is opened and warmed as the served hub does before it serves
(`warm`), so no request plans under the audit lock what the served hub has planned at its start.

The figures measured in a test VM of 2 cores, before and after the holds were shortened, with and without that
warm-up: see ADR-3826, fifth amendment, point 2.

A test of the software fails for no time (ADR-3753): this one judges what is stored, prints each figure with whether it
is within the maximum, and hands the slowest route of each round to the row `WORK core_heads.routes_beside_holders` of
the response times (`tests/platform/hub/measured.py`), which alone judges it. Only in a measuring run it also fails over
`BOUND_MS`; such a run fails every hub statement over its maximum besides, the default or the higher one of its
request (`tests.platform.hub.statement_budget`), and a wait for a lock is one. No statement is taken out of that
count."""

from __future__ import annotations

import itertools
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.automerge import heads
from agent_hub.coordinator import light
from agent_hub.crypto import context
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import configure_warm, open_pool, transaction
from agent_hub.http import limits as http_limits
from agent_hub.http import maximum
from agent_hub.operations import limits
from agent_hub.pulls import handoff, locks, moves, reader, store, tasks
from agent_hub.pulls.graphql import Branch, Check, Page, Pull
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.webhooks import store as webhooks
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import done, sealed
from tests.platform.hub.contexts.test_pr_link_pull_timing import Slowest
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measured import measured
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler_hold import unwaited

BOUND_MS = maximum.DEFAULT_MS
"""The maximum of the routes of this test, none of which has a written higher one, and of every statement under them."""
ROUNDS = 10
OPEN, ENDED, CHECKS, LINKS = 1_000, 5_000, 100, 50
FORMER, MOVED = 500, 25_000
ASKED = 200
"""How often each statement a read asks of the branches is measured."""
NAME = "example-org/core"
BRANCHES = ("develop", "main", "staging")
ROUTES = ("involvement", "close", "reopen", "create")
SEEDED = (
    *("hub.core_pull", "hub.core_pull_task", "hub.core_check", "hub.task"),
    *("hub.core_branch", "hub.core_base_move"),
)
FORMERLY = (
    "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, unlisted_at, head_sha)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, 'release/' || n, %(now)s, %(now)s, lpad(to_hex(n), 40, 'f')"
    " FROM generate_series(1, %(former)s) n"
)
NUMBERED = (
    "INSERT INTO hub.core_base_move (repo_id, name, org_id, moved, moved_at)"
    " SELECT %(repo)s, CASE WHEN n <= %(former)s THEN 'release/' ELSE 'task/' END || n, %(org)s, n, %(now)s"
    " FROM generate_series(1, %(moved)s) n"
)
READY = (
    "UPDATE hub.core_pull SET mergeable_current = true, class = 'merge_ready', merge_ready = true"
    " WHERE repo_id = %s AND state = 'open' AND base = 'develop'"
)
"""Every open pull request ready again, as its next read leaves it."""
PULLS = (
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, closed_at, mergeable, mergeable_current, ci, review1_result, review1_head_sha,"
    " review1_on_head, review2_result, review2_head_sha, review2_on_head, class, counted, merge_ready, release,"
    " read_at, written_by) SELECT gen_random_uuid(), %(org)s, %(repo)s, n, 'Invented change ' || n, 'dev-one', false,"
    " CASE WHEN n <= %(open)s THEN 'open' ELSE 'closed' END, 'develop', 'feature-' || n, s.sha, %(now)s, %(now)s,"
    " CASE WHEN n > %(open)s THEN %(now)s::timestamptz END, 'clean', n <= %(open)s, 'success', 'no_defect', s.sha,"
    " true, 'no_defect', s.sha, true, CASE WHEN n <= %(open)s THEN 'merge_ready' ELSE 'waiting' END, true,"
    " n <= %(open)s, false, %(now)s, 'reconcile' FROM generate_series(1, %(all)s) n"
    " CROSS JOIN LATERAL (SELECT lpad(to_hex(n), 40, '0') AS sha) s"
)
WORKED = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, n, %(task)s, gen_random_uuid(), 'pushed', 'operation', %(now)s"
    " FROM generate_series(%(first)s::integer, %(last)s::integer) n"
)
CLOSED_AGAIN = (
    "UPDATE hub.task SET state = 'closed', closed_at = now() WHERE state <> 'closed'"
    " AND id IN (SELECT task_id FROM hub.core_pull_task WHERE number = %s)"
)
CLAIMED = "SELECT count(*) FROM hub.core_pull WHERE repo_id = %s AND claimed AND number BETWEEN %s AND %s"
TITLED = (
    "UPDATE hub.core_pull SET title = %s || ' - Invented change ' || number"
    " WHERE repo_id = %s AND number BETWEEN %s AND %s"
)
NAMED = "SELECT count(*) FROM hub.core_pull WHERE repo_id = %s AND responsible_task = %s"


@dataclass(frozen=True)
class Took:
    """One round in ms from before the holder's locking statement: that statement, the whole hold, and each of the
    others by name."""

    locking: float
    held: float
    waited: dict[str, float]


class Bench:
    """The seeded repository, its three holders and those that wait for them (module docstring)."""

    def __init__(self, ops: Ops, pool: Any, owner: Any) -> None:
        self.ops, self.pool, self.owner, self.hub = ops, pool, owner, ops.hub
        self.scene = ops.scene
        self.seed = Seed(ops.hub.pool, str(self.scene.org), ops.hub.clock())
        self.count = itertools.count(1)
        self.shas = itertools.count(16**20)
        self.repo = self.seed.repo(
            NAME, github_id=4242, default_branch="main", private=False, reader="ok", reconcile_seconds=60
        )
        for name in BRANCHES:
            self.seed.branch(self.repo, name, head_sha=self.sha())
        now = ops.hub.clock()
        values = {"org": self.seed.org, "repo": self.repo, "open": OPEN, "all": OPEN + ENDED, "now": now}
        owner.execute(PULLS, values)
        for statement in (FORMERLY, NUMBERED):
            owner.execute(statement, {**values, "former": FORMER, "moved": MOVED})
        self.task, self.session = "", ""
        self.reader = reader.Reader(None, queue=DirtyQueue(clock=time.monotonic))
        self.context = SimpleNamespace(pool=pool, clock=ops.hub.clock)
        self.holding: threading.Thread | None = None
        self.asked: list[float] = []
        self.locked = threading.Event()

    def sha(self) -> str:
        return f"{next(self.shas):040x}"

    def listed(self) -> store.Repo:
        with transaction(self.pool) as connection:
            return next(repo for repo in store.listed(connection) if repo.full_name == NAME)

    def checks(self) -> tuple[Check, ...]:
        now = self.hub.clock()
        return tuple(
            Check("check_run", f"check-{n}", "CI", "completed", "success", next(self.shas) % 2**60, now, now)
            for n in range(CHECKS)
        )

    def signal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Whoever holds now notes the time before its first locking statement (`asked`), tells it once it locked the
        rows (or, the read, the claims) and goes on at once."""

        def told(module: Any, name: str) -> None:
            original = getattr(module, name)

            def call(*args: Any, **more: Any) -> Any:
                mine = threading.current_thread() is self.holding
                if mine and not self.asked:
                    self.asked.append(time.perf_counter())
                found = original(*args, **more)
                if mine:
                    self.locked.set()
                return found

            monkeypatch.setattr(module, name, call)

        told(handoff, "_pulls")
        told(store, "lock_pulls")
        told(tasks, "lock_claims")

    # the holders: each prepares what costs no time of the hold and returns the hub's own work

    def push(self) -> Callable[[], object]:
        repo = self.listed()
        with transaction(self.pool) as connection:
            row = connection.execute(
                "SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'", (repo.id,)
            ).fetchone()
        assert row is not None
        payload = {
            **{"ref": "refs/heads/develop", "before": row[0], "after": self.sha(), "forced": False},
            "repository": {"full_name": NAME, "id": 4242},
        }

        def hold() -> None:
            with transaction(self.pool) as connection:
                assert webhooks.relay_lock(connection)  # the first statement of a relayed step (`relay.relay_one`)
                reads = handoff.hand_off_safely(connection, "push", payload, next(self.count), self.hub.clock())
            assert len(reads) == OPEN + 1

        return hold

    def reconciliation(self) -> Callable[[], object]:
        repo, now = self.listed(), self.hub.clock()
        with transaction(self.pool) as connection:
            ask, mark = heads.wanted(connection, repo.id, now=now), moves.newest(connection, repo.id)
        branches = tuple(Branch(name, self.sha(), "SUCCESS", self.checks()) for name in BRANCHES)
        page = Page(4242, False, (), None, "main", 3, branches, default_tip=branches[1].head_sha)

        def hold() -> None:
            written = self.reader._write_first(self.context, repo, page, now, ask=ask, answers={}, mark=mark)
            assert written is not None, "a later reconciliation wrote the repository before this one"
            assert len(written[1]) == OPEN

        return hold

    def read(self, number: int = 2) -> Callable[[], object]:
        repo, now, checks = self.listed(), self.hub.clock(), self.checks()
        head = f"{number:040x}"
        pull = Pull(
            number=number,
            title=f"Invented change {number} read {next(self.count)}",
            author="dev-one",
            draft=False,
            labels=(),
            state="open",
            base="develop",
            head=f"feature-{number}",
            head_sha=head,
            base_sha=head,
            merged_by=None,
            created_at=now,
            updated_at=now,
            merged_at=None,
            closed_at=None,
            review_decision=None,
            mergeable="MERGEABLE",
            rollup=None,
            comment_count=0,
            comments=(),
            comments_cursor=None,
            checks=checks,
            checks_cursor=None,
        )

        def write() -> None:
            with transaction(self.pool) as connection:
                mark = moves.newest(connection, repo.id)
            with transaction(self.pool) as connection:
                store.write_pull(connection, repo, pull, store.Context(seen=mark), cause="read", now=now)

        return write

    # those that wait

    def involvement(self, number: int) -> Callable[[], object]:
        operation = done(self.ops, self.session, "github.create_pull_request")
        tag = context.pr_link_tag(context.pr_link_key(WK), NAME, number)
        _task, wg = self.scene.sessions[self.session]
        body = {
            "session_id": self.session,
            "operation_id": operation,
            "epoch": 1,
            "tag": tag,
            "role": "created",
            "sealed": sealed(self.task, f"device:{self.session}", tag=tag, wg=wg),
            "pull": {"repo": NAME, "number": number},
        }
        client = self.ops.fleet.client(self.ops.device)

        def report() -> None:
            response = client.post("/v1/device/pr-involvement", json=body, extensions=NOT_CONTRACT)
            assert response.status_code == 200, response.text

        return report

    def worked(self, state: str, first: int) -> str:
        """A task in `state` that pushed to `LINKS` pull requests from the number `first` on."""
        task = self.seed.task(self.scene.wg, self.scene.writer.id, state=state, session=None)
        values = {"org": self.seed.org, "repo": self.repo, "task": task, "now": self.hub.clock()}
        self.owner.execute(WORKED, {**values, "first": first, "last": first + LINKS - 1})
        return task

    def close(self, task: str) -> Callable[[], object]:
        def request() -> None:
            response = self.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
            assert response.status_code == 200, response.text

        return request

    def reopen(self, task: str) -> Callable[[], object]:
        event = self.ops.desk.prompt_event(self.scene.writer, task)

        def request() -> None:
            response = self.ops.desk.prompt(self.scene.writer, task, event)
            assert response.status_code == 200, response.text

        return request

    def named(self, first: int) -> str:
        """The ID of a task still to be created that the titles of `LINKS` pull requests from `first` on name; the first
        eight characters of no other task's."""
        millis = int(self.hub.clock().timestamp() * 1000) - (next(self.count) << 20)
        task = uuid7(millis)
        self.owner.execute(TITLED, (task[:8], self.repo, first, first + LINKS - 1))
        return task

    def create(self, task: str) -> Callable[[], object]:
        events = self.ops.desk.task_events(self.scene.writer, task)

        def request() -> None:
            response = self.ops.desk.create(self.scene.writer, task, events=events)
            assert response.status_code == 200, response.text

        return request

    def once(self, holder: Callable[[], Callable[[], object]]) -> Took:
        """One round: the holder, and all that wait for it started the moment it holds."""
        self.hub.clock.advance(1)
        self.owner.execute(READY, (self.repo,))
        number = OPEN - next(self.count) % (OPEN // 4)
        # the first pull requests of the three tasks, apart from each other and from `number`
        naming, closing, opening = OPEN // 8, OPEN // 4, OPEN // 2
        new = self.named(naming)
        waiting = {
            "involvement": self.involvement(number),
            "close": self.close(self.worked("working", closing)),
            "reopen": self.reopen(self.worked("closed", opening)),
            "create": self.create(new),
            "read": self.read(3),
        }
        assert (self.claimed(closing), self.claimed(opening), self.responsible(new)) == (LINKS, 0, 0)
        hold = holder()
        ended: dict[str, float] = {}
        failures: list[BaseException] = []

        def run(name: str, work: Callable[[], object]) -> None:
            try:
                work()
            except BaseException as error:
                failures.append(error)
                self.locked.set()
            ended[name] = time.perf_counter()

        self.locked.clear()
        self.asked.clear()
        self.holding = threading.Thread(target=run, args=("held", hold))
        self.holding.start()
        assert self.locked.wait(30), "the holder never locked the rows"
        locked = time.perf_counter()
        threads = [threading.Thread(target=run, args=item) for item in waiting.items()]
        with unwaited():
            for thread in threads:
                thread.start()
            for thread in [*threads, self.holding]:
                thread.join(60)
        assert failures == []
        assert (self.claimed(closing), self.claimed(opening), self.responsible(new)) == (0, LINKS, LINKS)
        self.owner.execute(CLOSED_AGAIN, (opening,))
        [began] = self.asked
        waited = {name: (at - began) * 1000 for name, at in ended.items()}
        return Took((locked - began) * 1000, waited.pop("held"), waited)

    def claimed(self, first: int) -> int:
        return int(self.owner.execute(CLAIMED, (self.repo, first, first + LINKS - 1)).fetchone()[0])

    def responsible(self, task: str) -> int:
        return int(self.owner.execute(NAMED, (self.repo, task)).fetchone()[0])


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> Iterator[Ops]:
    for kind in http_limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(http_limits.PER_MINUTE, kind, 10_000_000)
    monkeypatch.setattr(light, "platform_runs", lambda repo: True)
    state = checkpoints.outbox.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(checkpoints.scene.org)))
    limits.configure()
    yield Ops(checkpoints.outbox, fleet)
    limits.configure()
    state.hub = original


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    """The connections of the hub's background work, beside those of its routes."""
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=3, max_size=3)
    try:
        yield opened
    finally:
        opened.close()


def warm(pool: Any) -> None:
    """Every connection of the hub's pool opened and warmed (`configure_warm`), as the served hub opens and warms every
    connection of its lanes before it serves (`agent_hub.db.pool.open_served_pool`); the pool of the tests opens them
    cold, during its first requests. What the requests of the seed prepared is dropped first: the served hub warms new
    connections."""
    opened = [pool.getconn() for _ in range(pool.max_size)]
    for connection in opened:
        with connection.transaction():
            connection.execute("DEALLOCATE ALL", prepare=False)
        configure_warm(connection)
    for connection in opened:
        pool.putconn(connection)


def bench_of(ops: Ops, pool: Any, owner: Any, monkeypatch: pytest.MonkeyPatch) -> Bench:
    bench = Bench(ops, pool, owner)
    bench.task, bench.session = ops.session()
    bench.signal(monkeypatch)
    return bench


def test_the_routes_beside_each_holder_of_the_heads_end_and_store_their_rows(
    ops: Ops, pool: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, small in {"OPEN": 40, "ENDED": 3, "CHECKS": 2, "LINKS": 5, "FORMER": 3, "MOVED": 9}.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    bench = bench_of(ops, pool, owner, monkeypatch)
    for holder in (bench.push, bench.reconciliation, bench.read):
        bench.once(holder)
    links = owner.execute(
        "SELECT count(*) FROM hub.core_pull_task WHERE repo_id = %s AND role = 'created'", (UUID(bench.repo),)
    ).fetchone()
    assert links == (3,)


def test_what_a_read_asks_of_the_branches_finds_a_move_among_many(
    ops: Ops, pool: Any, owner: Any, monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    """The mark of a read and its comparison (`moves.NEWEST`, `moves.SINCE`) over every branch that was listed or pushed
    once. Each time is printed; the rows above contain both statements and judge them."""
    for name, small in {"OPEN": 40, "ENDED": 3}.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    bench = bench_of(ops, pool, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    repo = bench.listed()

    def timed(what: str, ask: Callable[[Any], object]) -> None:
        took = []
        for _ in range(ASKED):
            with transaction(pool) as connection:
                began = time.perf_counter()
                ask(connection)
                took.append((time.perf_counter() - began) * 1000)
        print(f"{what}, {FORMER} former branches, {MOVED} numbers: {max(took):.1f} / {sorted(took)[ASKED // 2]:.1f} ms")

    with transaction(pool) as connection:
        mark = moves.newest(connection, repo.id)
        assert moves.since(connection, repo.id, [*BRANCHES, "release/7"], mark) == frozenset()
    timed("the mark", lambda connection: moves.newest(connection, repo.id))
    timed("one base", lambda connection: moves.since(connection, repo.id, ("develop",), mark))
    timed("the listed branches", lambda connection: moves.since(connection, repo.id, BRANCHES, mark))
    with transaction(pool) as connection:
        locks.lock_heads(connection, repo.id)
        moves.move(connection, repo.id, repo.org_id, "release/7", ops.hub.clock())
    with transaction(pool) as connection:
        assert moves.since(connection, repo.id, [*BRANCHES, "release/7"], mark) == {"release/7"}


def test_a_route_that_waits_for_the_heads_of_a_repository_stays_within_its_maximum(
    ops: Ops, pool: Any, owner: Any, monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    bench, over = bench_of(ops, pool, owner, monkeypatch), []
    quiet(migrated_db, *SEEDED)
    warm(ops.hub.pool)
    for name, holder in {"push": bench.push, "reconciliation": bench.reconciliation, "read": bench.read}.items():
        slowest, rounds = Slowest(), []
        for _ in range(ROUNDS):
            with slowest.during():
                rounds.append(bench.once(holder))
        print(f"behind a {name} of {OPEN} open pull requests, {ROUNDS} rounds, slowest / median in ms:")
        columns = {"locking": [found.locking for found in rounds], "hold": [found.held for found in rounds]}
        columns |= {key: [found.waited[key] for found in rounds] for key in rounds[0].waited}
        for key, values in columns.items():
            print(f"  {key}: {max(values):.1f} / {sorted(values)[len(values) // 2]:.1f}")
        if slowest.ms > BOUND_MS:
            over.append(f"a statement beside the {name}: {slowest.ms:.1f} ms")
        print(f"  slowest statement: {slowest.taken()}")
        over += [
            f"{key} behind the {name}: {max(columns[key]):.1f} ms" for key in ROUTES if max(columns[key]) > BOUND_MS
        ]
        # row `WORK core_heads.routes_beside_holders`, judged there alone
        measured("core_heads.routes_beside_holders", max(max(columns[key]) for key in ROUTES) / 1000, f"a {name}")
    print(f"over {BOUND_MS:.0f} ms: {', '.join(over) or 'nothing'}")
    assert not (over and statement_budget.JUDGES), over
