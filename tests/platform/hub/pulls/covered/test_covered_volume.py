"""Every statement of the covered repositories (ADR-4518) at the size of the page: 150 repositories with 1,000 open pull
requests and 30,000 ended ones, their tasks, links and review records, and 20,000 stored deliveries; the read of stored
bodies at its largest, 8 deliveries of 256 KiB each in one statement; and what a request reads of the repositories
outside the figures, the one row the job stored, beside the repositories of the first page of the states.

The passes run as the jobs do, over the hub's own recording of every statement (`agent_hub.http.timing`). A statement
over its bound (ADR-1191) is reported by the statement budget of the hub's tests
(`tests/platform/hub/statement_budget.py`); the slowest run of each statement goes to a row of measured work
(`tests/platform/hub/measured.py`, `measured-work.csv`), which the list of the response times judges at its maximum:
`WORK covered.statements_at_size` for the statements of the job `pulls.covered_repos`, of the reader and of a request,
with whole batches of deliveries that add rows, change rows and retire rows (`batches_that_write`);
`WORK covered.pass_beside_requests` for the pass that changes every repository while requests register pull requests;
`WORK covered.created_job` for the job `pulls.covered_created`; `WORK covered.release_kept` for the registration of a
release pull request. What must hold on every machine is asserted: each statement ran, and none of them read all pull
requests."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg.types.json import Jsonb

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, Pull, Repo
from agent_hub.http import timing
from agent_hub.pulls import shown, states
from agent_hub.pulls import store as core_store
from agent_hub.pulls.covered import created, delivery, reader, repos, store
from agent_hub.pulls.github_app import AppCredentials, GitHubApp
from agent_hub.pulls.sync import new_id
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.covered.support import HOME, ORG, World, fact
from tests.platform.hub.pulls.covered.test_covered_reader import ready
from tests.platform.hub.pulls.github_double import FakeRepo, GitHub
from tests.platform.hub.quiet import quiet

REPOS, OPEN, ENDED, DELIVERIES = 150, 1000, 30_000, 20_000
TABLES = ("covered_repo", "covered_pull", "task", "pr_link", "pr_link_pull", "pull_record_pull", "pull_record")
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
TAG = "rpad(md5({n}::text), 42, 'x') || 'A'"
SEED = f"""
INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, changed_at, read_at, asked_at, due_at, mergeable, mergeable_current, ci, rollup)
SELECT {V7}, r.org_id, r.id, n, lpad(to_hex(n), 8, '0') || ' - Change ' || n, 'dev-one', false, '{{ci}}',
  CASE WHEN n <= {OPEN} THEN 'open' ELSE 'merged' END, 'main', 'feature-' || n, lpad(to_hex(n), 40, '0'),
  %(now)s, %(now)s, %(now)s, %(now)s, %(now)s - interval '10 minutes', CASE WHEN n <= {OPEN} THEN %(now)s END,
  'clean', true, 'success', 'SUCCESS'
FROM (SELECT id, org_id, row_number() OVER (ORDER BY full_name) - 1 AS k FROM hub.covered_repo) r
JOIN generate_series(1, {OPEN + ENDED}) n ON n %% {REPOS} = r.k;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT (lpad(to_hex(n), 8, '0') || '-0000-7000-8000-000000000001')::uuid, %(org)s, %(org)s, %(org)s, 'working',
  %(now)s, %(now)s, %(now)s FROM generate_series(1, {OPEN + ENDED}) n;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT %(org)s, 1, {TAG.format(n="n")}, (lpad(to_hex(n), 8, '0') || '-0000-7000-8000-000000000001')::uuid,
  gen_random_uuid(), %(now)s FROM generate_series(1, {OPEN + ENDED}) n WHERE n %% 3 = 0;
INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)
SELECT %(org)s, 1, {TAG.format(n="p.number")}, p.org_id, c.full_name, p.number, 'device', %(now)s
FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.number %% 3 = 0;
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at, updated_at)
SELECT {V7}, p.org_id, p.org_id, c.full_name, p.number, p.head_sha,
  (lpad(to_hex(p.number), 8, '0') || '-0000-7000-8000-000000000001')::uuid, %(now)s, %(now)s, %(now)s
FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.number %% 2 = 0;
INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, q.org_id, q.wg_id, q.id, q.number, 'review', q.head_sha, gen_random_uuid(), q.task_id, %(now)s, k, 1,
  ARRAY['model-a'], 0, 0, 0 FROM hub.pull_record_pull q CROSS JOIN generate_series(1, 2) k;
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, repository, headers, body, size, digest,
  received_at)
SELECT n, 'd-' || n, %(hook)s, 'push', NULL, 'second-org/app-' || n %% {2 * REPOS}, '{{}}', '{{}}', 2,
  decode(repeat('00', 32), 'hex'), %(now)s FROM generate_series(1, {DELIVERIES}) n
"""


BIG = (
    "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, repository, headers, body, size,"
    " digest, received_at) VALUES (%(seq)s, %(id)s, %(hook)s, 'push', NULL, %(repository)s, '{}', %(body)s, %(size)s,"
    " decode(repeat('00', 32), 'hex'), %(now)s)"
)


NAMED_BIG = "SELECT count(*) FROM hub.covered_repo WHERE full_name LIKE 'second-org/big-%%' AND github_id IS NOT NULL"


def big_body(ident: int) -> bytes:
    """A stored body of exactly `repos.BODY_MAX` bytes that names GitHub's ID `ident` of its repository."""
    frame = json.dumps({"repository": {"id": ident}, "pad": ""}).encode()
    return json.dumps({"repository": {"id": ident}, "pad": "x" * (repos.BODY_MAX - len(frame))}).encode()


def hook_of(world: World) -> UUID:
    found: UUID = world.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    return found


def longest_read_of_bodies(world: World, now: Any) -> None:
    """The longest read of stored bodies: `repos.READ` deliveries of `repos.BODY_MAX` bytes each in one statement."""
    seqs = [DELIVERIES + number for number in range(1, repos.READ + 1)]
    for seq in seqs:
        body = big_body(seq)
        assert len(body) == repos.BODY_MAX
        named = {"seq": seq, "id": f"big-{seq}", "hook": hook_of(world), "body": body, "size": len(body), "now": now}
        world.writer.execute(BIG, {**named, "repository": f"second-org/big-{seq}"})
    with world.pool.connection() as connection:
        connection.autocommit = True
        for _call in range(3):
            assert repos._ids(connection, seqs) == {seq: seq for seq in seqs}


@pytest.fixture
def full(world: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> World:
    hook = world.hook("second-org")
    world.core(HOME)
    world.reach(HOME, *(f"second-org/app-{number}" for number in range(REPOS)))
    assert world.pass_() == REPOS
    given = {"org": ORG, "now": world.clock(), "hook": hook}
    for statement in SEED.split(";\n"):
        owner.execute(statement, given)
    quiet(migrated_db, *(f"hub.{table}" for table in TABLES), "hub.github_delivery_raw")
    return world


def told_twice(connection: Any, org: UUID, now: Any) -> None:
    """GitHub archives a repository and takes it out of the archive again, twice: the delivery's own statement, with
    the stored row of the repositories outside the figures in the same transaction."""
    # 70: GitHub's ID of it as the hub's row keeps it once it is listed (`store.write_listed` below)
    archived = gh.repository(Repo("Second-Org", "app-1", 70, 70, "Organization", True, "main", None, 0))
    for action in ("archived", "unarchived", "archived", "unarchived"):
        with connection.transaction():
            assert delivery.repository_told(connection, action, archived, now, now) == [org]


BATCH_ROWS = (
    "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, repository, headers, body, size,"
    " digest, received_at) SELECT %(after)s::bigint + n, 'v-' || (%(after)s::bigint + n)::text, %(hook)s,"
    " %(event)s::text, %(action)s::text, 'second-org/' || %(prefix)s::text || n::text, '{}', b.body,"
    " octet_length(b.body), decode(repeat('00', 32), 'hex'), %(now)s FROM generate_series(1, %(rows)s) n"
    " CROSS JOIN LATERAL (SELECT convert_to(CASE WHEN %(ids)s::boolean"
    " THEN jsonb_build_object('repository', jsonb_build_object('id', 50000 + n))::text ELSE '{}' END, 'UTF8')"
    " AS body) b"
)
"""One whole batch of stored deliveries after `after`, each of another repository of the covered owner; with `ids` each
body names GitHub's ID of its repository."""
WRITTEN_ROWS = (
    "SELECT count(*) FILTER (WHERE state = 'not_installed' AND github_id IS NULL),"
    " count(*) FILTER (WHERE state = 'not_installed' AND github_id IS NOT NULL),"
    " count(*) FILTER (WHERE state = 'retired') FROM hub.covered_repo WHERE full_name LIKE %s"
)
"""Of the repositories of a prefix: those a batch added, those a batch gave GitHub's ID, and the retired ones."""


def batches_that_write(full: World, owner: psycopg.Connection[Any]) -> None:
    """Four whole batches of `repos.BATCH` deliveries, each taken over by a pass of the job, and what each writes
    (to-do 01a2d475-bc83-76c0-a177-80a0a83120c6): `repos.BATCH` rows of names no installation reaches that the hub had
    no row of (`repos.SEEN_NEW`); GitHub's ID of each of them, read from `repos.BATCH` stored bodies (`repos.BODIES`,
    `repos.SEEN`); the deletion of each of them (`repos.HELD`, `repos.DELETED`); and the deletion of as many
    repositories the hub never had a row of, whose retired rows keep the deletion (`repos.KNOWN_NAMES`,
    `repos.SEEN_NEW`)."""
    deleted = {"event": "repository", "action": "deleted"}
    size = repos.BATCH
    stages: list[tuple[dict[str, Any], str, tuple[int, int, int]]] = [
        ({}, "vol-", (size, 0, 0)),
        ({"ids": True}, "vol-", (0, size, 0)),
        (deleted, "vol-", (0, 0, size)),
        (deleted, "gone-", (0, 0, size)),
    ]
    for given, prefix, expected in stages:
        (after,) = full.one("SELECT seq FROM hub.covered_cursor")
        named = {"event": "push", "action": None, "ids": False, **given, "prefix": prefix, "after": after}
        owner.execute(BATCH_ROWS, {**named, "hook": hook_of(full), "now": full.clock(), "rows": size})
        full.pass_(60)
        assert full.one("SELECT seq FROM hub.covered_cursor") == (after + size,)
        assert full.one(WRITTEN_ROWS, f"second-org/{prefix}%") == expected


def paused_and_back(connection: Any, org: UUID, now: Any) -> None:
    """The budget holds the reader before the first read of every repository of the page, and of none any more
    (`store.PAUSED`, which takes the rows it writes in the order of their names)."""
    every = [repo for _name, repo, _current in repos.countable(connection, org, now)]
    store.write_paused(connection, org, every)
    assert {reason for _name, reason in repos.pending(connection, org)} == {repos.BUDGET_PAUSE}
    store.write_paused(connection, org, [])
    assert {reason for _name, reason in repos.pending(connection, org)} == {repos.NOT_READ_YET}


def record(figures: timing.Timings, work: str, *ran: str) -> int:
    """Hand the slowest run of each statement of `figures` to the row `WORK <work>` (`measured`), the slowest first;
    how many statements. Each statement of `ran` is among them."""
    kept = sorted(figures.snapshot().statements, key=lambda item: item.largest, reverse=True)
    digests = {item.shape.digest for item in kept}
    for statement in ran:
        assert timing.shape_of(statement).digest in digests, statement
    for item in kept:
        measured(work, item.largest, "statement " + " ".join(item.shape.text.split())[:110])
    return len(kept)


def test_every_statement_at_the_size_of_the_page(
    full: World, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    now, org = full.clock(), UUID(ORG)
    with full.pool.connection() as connection:
        connection.autocommit = True
        for _call in range(3):
            assert len(repos.countable(connection, org, now)) == REPOS
            repos.unreadable(connection, org)
            assert len(repos.pending(connection, org)) == REPOS
            paused_and_back(connection, org, now)
            # what the job stores of the repositories outside the figures, and the one row a request reads of it
            assert repos.totals(connection, org) == (0, REPOS)
            shown.keep_outside(connection, org)
            assert shown.outside(connection, org, True)["pending_total"] == REPOS
            core = len(states._repos(connection, org, True))  # no covered one is reconciled yet
            ids = [row[0] for row in connection.execute(store.PAGES, (org,)).fetchall()]
            assert len(ids) == OPEN
            assert len(store.facts(connection, ids)) == OPEN
            readable = store.readable(connection, org)
            assert len(readable) == REPOS
            waiting = store.due(connection, org, [repo.id for repo in readable], now, 30)
            assert len(waiting) == 30
        by_id = {repo.id: repo for repo in readable}
        for repo_id, number in waiting:
            repo = by_id[repo_id]
            assert number in store.open_pulls(connection, repo)
            github = Repo("Second-Org", repo.full_name.partition("/")[2], 70, 70, "Organization", True, "main", None, 0)
            head = github.refs["refs/heads/feature"] = f"{number:040x}"
            changed = Pull(number, number, "Another title", None, "feature", "main", False, "open", "dev-one", 1000)
            at = int(now.timestamp()) + 60
            with connection.transaction():
                delivery.from_delivery(connection, "pull_request", gh.pull_request(github, changed, "edited", at), now)
            with connection.transaction():
                run = CheckRun(1, "test", head, "completed", "failure")
                delivery.from_delivery(connection, "check_run", gh.check_run(github, run, "completed", at), now)
            claim = store.claim(connection, repo, number, now)
            store.write_listed(connection, repo, github_id=70, private=True, default_branch="main", now=now)
            store.write_incomplete(connection, repo, now)
            store.write_reconciled(connection, repo, now, 300)
            store.write_gone(connection, repo, number, claim=claim, now=now)
        # the repositories of the first page of the states, with the reconciled ones among them
        assert len(states._repos(connection, org, True)) == core + len({repo_id for repo_id, _number in waiting})
        told_twice(connection, org, now)
    # the job: 40 batches of deliveries, the tasks and records of every open pull request, and a set that all changed
    full.pass_(60)
    assert full.one("SELECT seq FROM hub.covered_cursor") == (DELIVERIES,)
    assert len(full.unreadable()) == REPOS
    longest_read_of_bodies(full, now)
    full.reach(HOME, *(f"second-org/app-{number}" for number in range(REPOS, 2 * REPOS)))
    assert full.pass_(60) == 2 * REPOS
    # the pass read the same bodies for the names no installation reaches
    assert full.one(NAMED_BIG) == (repos.READ,)
    batches_that_write(full, owner)

    written = (repos.SEEN_NEW, repos.SEEN, repos.DELETED, repos.CURSOR, repos.KNOWN_NAMES, repos.HELD, store.PAUSED)
    assert record(figures, "covered.statements_at_size", *written) > 15


@pytest.mark.parametrize("name", ["DUE", "MARK_HEAD", "OPEN"])
def test_the_reads_of_a_pass_use_the_indexes_of_open_pull_requests(
    full: World, owner: psycopg.Connection[Any], name: str
) -> None:
    repo = full.repo("second-org/app-1")
    given: Any = {
        "DUE": {"org": ORG, "now": full.clock(), "repos": [repo.id], "limit": 30},
        "MARK_HEAD": {"repo": repo.id, "head": "0" * 40, "now": full.clock(), "every": 60},
        "OPEN": (repo.id,),
    }[name]
    statement = getattr(store, name)
    plan = "\n".join(row[0] for row in owner.execute("EXPLAIN " + statement, given).fetchall())
    assert "covered_pull_" in plan, plan
    assert "Seq Scan on covered_pull " not in plan, plan


WRITTEN = (
    "SELECT c.full_name, p.number FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id"
    " WHERE p.state = 'open' AND NOT p.platform ORDER BY p.number LIMIT 20 OFFSET %s"
)
"""Open pull requests a delivery or a read wrote, which the platform did not create so far; each in another
repository."""


def asks_github(full: World, rows: Sequence[tuple[str, int]]) -> reader.Reader:
    """A reader whose GitHub double has each of these pull requests (repository, number), open and reviewed."""
    github = GitHub()
    github.repos = {name: FakeRepo(github_id=70, private=True, pulls={number: ready(number)}) for name, number in rows}
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    app = GitHubApp(
        AppCredentials(app_id=42, installation_id=77, key=key),
        transport=github.transport(),
        clock=lambda: full.clock().timestamp(),
        api_url="https://api.github.test",
    )
    assert full.scope is not None
    return reader.Reader(app, full.scope)


def beside_full_reads(full: World, kept: Callable[[str, str, int], None]) -> list[float]:
    """A registration beside the reader's full read of the same pull request (`store.write_read`), 20 times: both
    begin together, each on a connection of its own, the reader's whole write transaction and the request's. The
    registration sets `platform` in the row the read writes, so it is the one that may wait for the other. How long
    each write transaction of the reader lasted, from its first statement to its commit; the registrations are timed
    by `kept`."""
    rows = [(str(name), int(number)) for name, number in full.writer.execute(WRITTEN, (20,)).fetchall()]
    asks, now = asks_github(full, rows), full.clock()
    full.writer.execute(  # GitHub's answer is the newer one, so the read writes all of it
        "UPDATE hub.covered_pull SET updated_at = 'epoch' WHERE state = 'open' AND number = ANY(%s)",
        ([number for _name, number in rows],),
    )
    holds: list[float] = []
    for name, number in rows:
        repo = full.repo(name)
        with full.writer.transaction():
            claim = store.claim(full.writer, repo, number, now)
        answer = asyncio.run(asks._pull(repo, number))
        assert answer is not None
        both = threading.Barrier(2)

        def read(repo: store.Repo = repo, answer: Any = answer, claim: store.Claim = claim, both: Any = both) -> None:
            with full.pool.connection() as connection:
                both.wait(5)
                began = time.perf_counter()
                with connection.transaction():
                    assert store.write_read(connection, repo, answer, asked=now, claim=claim, now=now)
                holds.append(time.perf_counter() - began)

        thread = threading.Thread(target=read)
        thread.start()
        both.wait(5)
        kept("beside the full read of the same pull request", name, number)
        thread.join(10)
    assert len(holds) == len(rows)  # a read that failed in its thread wrote no figure
    return holds


def writer_holds(full: World) -> dict[str, list[float]]:
    """How long a write transaction of the other writers lasts at this size, from its first statement to its commit:
    the reader's, which holds the row of the repository and that of the pull request (`store.write_gone`), and the
    relay's with a `pull_request` delivery, which holds the row of the pull request. The registration of a pull
    request whose row exists sets `platform` in that row and waits for such a transaction of the same pull request at
    most; no writer asks GitHub inside one."""
    now, org, holds = full.clock(), UUID(ORG), dict[str, list[float]]()
    with full.pool.connection() as connection:
        connection.autocommit = True
        by_id = {repo.id: repo for repo in store.readable(connection, org)}
        for repo_id, number in store.due(connection, org, list(by_id), now, 20):
            repo = by_id[repo_id]
            github = Repo("Second-Org", repo.full_name.partition("/")[2], 70, 70, "Organization", True, "main", None, 0)
            changed = Pull(number, number, "Another title", None, "feature", "main", False, "open", "dev-one", 1000)
            told = gh.pull_request(github, changed, "edited", int(now.timestamp()) + 60)
            started = time.perf_counter()
            with connection.transaction():
                delivery.from_delivery(connection, "pull_request", told, now)
            holds.setdefault("the relay", []).append(time.perf_counter() - started)
            claim = store.claim(connection, repo, number, now)
            started = time.perf_counter()
            with connection.transaction():
                assert store.write_gone(connection, repo, number, claim=claim, now=now)
            holds.setdefault("the reader", []).append(time.perf_counter() - started)
    return holds


NEW = 20
"""The repositories an installation reaches anew in `beside_a_pass`."""
FREE_ROWS = (
    "SELECT count(*) FROM (SELECT c.id FROM hub.covered_repo c WHERE c.full_name LIKE 'second-org/app-%%'"
    " FOR NO KEY UPDATE SKIP LOCKED) free"
)
"""How many rows of the repositories of the scene no other transaction holds."""


def beside_a_pass(
    full: World, monkeypatch: pytest.MonkeyPatch, kept: Callable[[str, str, int], None]
) -> timing.Timings:
    """Registrations beside a pass of the job `pulls.covered_repos` at this size (Review 2 of #5442, to-do
    01a2d40d-5ea0-71b7-a2e6-7aef4a94a589): an installation reaches `NEW` repositories the hub has no row of, and
    GitHub's list says something new of every other one, so the pass adds `NEW` rows and changes `REPOS`. It is
    stopped while it holds the rows it changes, all of them, and a release pull request is registered in each new
    repository, on a connection of its own. The pass added the rows of the new names in transactions of their own
    before, so the request waits for nothing. Red before: the pass added them in the transaction in which it holds the
    others, and the first registration waited for its end, here until the lock timeout. The statements of the pass
    itself are no part of the registration: they are recorded apart and returned, the figures of a pass that changes
    every repository of the page (`WORK covered.pass_beside_requests`)."""
    names = [f"second-org/new-{number}" for number in range(NEW)]
    asked, figures, look, passing = full.clock.advance(1), timing.TIMINGS, repos._others, timing.Timings()
    full.facts = {f"second-org/app-{number}": fact(github_id=1000 + number, asked_at=asked) for number in range(REPOS)}
    full.reach(HOME, *(f"second-org/app-{number}" for number in range(REPOS)), *names)
    stopped, resume = threading.Event(), threading.Event()

    def stopping(*given: Any) -> Any:
        found = look(*given)
        stopped.set()
        assert resume.wait(60)
        return found

    monkeypatch.setattr(repos, "_others", stopping)
    monkeypatch.setattr(timing, "TIMINGS", passing)
    thread = threading.Thread(target=full.pass_)
    thread.start()
    try:
        assert stopped.wait(60)
        with full.writer.transaction(force_rollback=True):
            held = REPOS - full.one(FREE_ROWS)[0]
        monkeypatch.setattr(timing, "TIMINGS", figures)
        for name in names:
            kept("beside a pass of the job that learned of its repository", name, 1)
    finally:
        monkeypatch.setattr(timing, "TIMINGS", passing)
        resume.set()
        thread.join(120)
        monkeypatch.setattr(repos, "_others", look)
        monkeypatch.setattr(timing, "TIMINGS", figures)
    assert not thread.is_alive()
    assert held == REPOS  # the pass held the row of every repository it changed while the requests were answered
    assert full.one("SELECT count(*) FROM hub.covered_repo WHERE github_id >= 1000") == (REPOS,)
    new = "SELECT count(*) FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id"
    assert full.one(new + " WHERE p.platform AND c.full_name LIKE 'second-org/new-%%'") == (NEW,)
    return passing


INSERTS = ("ADDED", "SEEN_NEW", "KEEP_NEW_REPO")
"""The statements with which a job adds the rows of new names, each in a transaction that does nothing after it:
`repos.ADDED` (`repos.add`), `repos.SEEN_NEW` (`repos.add_seen`) and `created.KEEP_NEW_REPO` (`created._step`)."""
INSERT_ROUNDS = 5
MINE_WAITED_FOR = (
    "SELECT count(*) FROM pg_catalog.pg_locks l WHERE NOT l.granted"
    " AND pg_catalog.pg_backend_pid() = ANY(pg_catalog.pg_blocking_pids(l.pid))"
)
"""How many backends wait for a lock this backend holds, by the database's own word of who blocks whom."""


def job_insert(connection: Any, org: UUID, statement: str, names: Sequence[str], now: Any) -> None:
    """One statement of a job that adds the rows of the new names `names` of the organization, as the job asks it."""
    if statement == "ADDED":
        rows = [repos._written(repos.Row(name, state=repos.COVERED), now) for name in names]
        active = sorted({repos.owner_of(name) for name in names})
        connection.execute(repos.ADDED, {"org": org, "now": now, "active": active, "rows": Jsonb(rows)})
    elif statement == "SEEN_NEW":
        seen = [
            {"id": new_id(now), "name": name, "github_id": None, "state": repos.NOT_INSTALLED, "at": None}
            for name in names
        ]
        connection.execute(repos.SEEN_NEW, {"org": org, "now": now, "rows": Jsonb(seen)})
    else:
        pulls = created._asked(connection, [(org, name, 1, now, now) for name in names], now, None)
        connection.execute(created.KEEP_NEW_REPO, created._repos_of(pulls, now, str(org)))


def insert(
    pool: Any,
    *,
    org: UUID,
    statement: str,
    names: Sequence[str],
    now: Any,
    both: threading.Barrier,
    inserted: threading.Event,
    lasted: list[float] | None,
) -> None:
    """The job's transaction of `inside_inserts`, on a connection of its own. With `lasted` it commits at once and
    adds how long it lasted; without, it commits once a backend waits for a lock it holds."""
    with pool.connection() as connection:
        both.wait(5)
        began = time.perf_counter()
        with connection.transaction():
            job_insert(connection, org, statement, names, now)
            inserted.set()
            ends = time.monotonic() + 10
            while lasted is None and not connection.execute(MINE_WAITED_FOR).fetchone()[0]:
                assert time.monotonic() < ends, "no registration waited for the job's insert"
                time.sleep(0.001)
        if lasted is not None:
            lasted.append(time.perf_counter() - began)


def inside_inserts(full: World, kept: Callable[[str, str, int], None]) -> dict[str, list[float]]:
    """A registration of a name inside a running insert of `repos.WRITE` rows of a job
    (to-do 01a2d46e-98cb-7f30-a87f-7dced3c6bd22), for each statement of `INSERTS`, `INSERT_ROUNDS` times each way; the
    registered name is the first one the insert writes.

    The row of a new name that is added and not committed makes the request's own insert of that name wait for the
    end of the job's transaction: that is the one wait of a registration for a job, and the job's transaction is this
    one statement. Two ways. Both begin together, each on a connection of its own, as they meet by chance: the request
    waits for what is left of the insert, at most all of it. And the request begins once the job's statement ended,
    and the job commits only when the database says that a backend waits for it: every such registration did wait for
    the uncommitted row. How long each insert transaction of the first way lasted, from its first statement to its
    commit, by statement: the longest wait a request can meet. The registrations are timed by `kept`."""
    now, holds = full.clock(), dict[str, list[float]]()
    for statement in INSERTS:
        for waited in (False, True):
            kind = f"{'behind' if waited else 'beside'} a job's insert of {repos.WRITE} rows ({statement})"
            for round_ in range(INSERT_ROUNDS):
                stem = f"second-org/ins-{statement.lower().replace('_', '-')}-{int(waited)}-{round_}"
                names = [f"{stem}-{number:03}" for number in range(repos.WRITE)]
                both, inserted = threading.Barrier(2), threading.Event()
                lasted = None if waited else holds.setdefault(statement, [])
                job = {"org": UUID(ORG), "statement": statement, "names": names, "now": now}
                given = {**job, "both": both, "inserted": inserted, "lasted": lasted}
                thread = threading.Thread(target=insert, args=(full.pool,), kwargs=given)
                thread.start()
                both.wait(5)
                if waited:
                    assert inserted.wait(10)
                kept(kind, names[0], 1)
                thread.join(20)
                assert not thread.is_alive()
    assert {statement: len(found) for statement, found in holds.items()} == dict.fromkeys(INSERTS, INSERT_ROUNDS)
    rows = "SELECT count(*) FROM hub.covered_repo WHERE full_name LIKE 'second-org/ins-%%'"
    assert full.one(rows) == (len(INSERTS) * 2 * INSERT_ROUNDS * repos.WRITE,)
    return holds


def test_the_registration_of_a_release_pull_request_at_the_size_of_the_page(
    full: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What `POST /v1/device/pr-involvement` runs for a release pull request (`created.keep`, ADR-4675) at the same
    size, each call a transaction of a connection of its own as the request has it: in a repository the hub covers, in
    one it has no row of, as a replay, and while a write transaction of the reader holds the row of the repository
    (`store.hold`) - the request takes no lock of that row, so it does not wait for it. Every call and the slowest run
    of each statement go to the row `WORK covered.release_kept`; the statement of the job that brings a retired
    repository back (`created.REVIVED`) is among them. A call that waited for the held row ends at its lock timeout.
    A pull request whose row a delivery wrote already gets `platform` in that row, the one lock of a row that exists;
    how long another writer's transaction holds such a row is measured with it (`writer_holds`), and so is a
    registration that begins together with the reader's full read of the same pull request (`beside_full_reads`).
    The registrations in repositories a pass of the job `pulls.covered_repos` learned of a moment ago, while that
    pass still holds the rows of all others, are the next kind (`beside_a_pass`); the statements of that pass go to the
    row `WORK covered.pass_beside_requests`. The last kind is the one wait for a job a registration has: for the
    insert of a job that adds the row of the same name with `repos.WRITE` others (`inside_inserts`)."""
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: None)
    now, org, head = full.clock(), UUID(ORG), "c" * 40
    calls: dict[str, list[float]] = {}

    def kept(kind: str, name: str, number: int, new: bool = True) -> None:
        started = time.perf_counter()
        with full.pool.connection() as request, request.transaction():
            request.execute("SET LOCAL lock_timeout = '2s'")
            assert created.keep(request, org, (name, number), head, now=now, home=ORG) is new
        calls.setdefault(kind, []).append(time.perf_counter() - started)

    for number in range(20):
        kept("a covered repository", f"second-org/app-{number}", 900_000 + number)
        kept("a repository without a row", f"third-org/new-{number}", 1)
        kept("a replay", f"second-org/app-{number}", 900_000 + number, new=False)
    for name, number in full.writer.execute(WRITTEN, (0,)).fetchall():
        kept("a pull request a delivery wrote already", name, number)
    reads = beside_full_reads(full, kept)
    with full.writer.transaction():
        store.hold(full.writer, full.repo("second-org/app-1"))
        for number in range(20):
            kept("beside the reader's hold", "second-org/app-1", 910_000 + number)
    assert full.one("SELECT count(*) FROM hub.covered_pull WHERE platform AND read_at IS NULL") == (60,)
    with full.pool.connection() as connection:
        for _call in range(3):
            assert connection.execute(created.REVIVED, created.revived_by(now, ORG)).fetchall() == []
    holds = writer_holds(full)
    passing = beside_a_pass(full, monkeypatch, kept)  # every repository is another one by GitHub's ID afterwards
    inserts = inside_inserts(full, kept)  # last: it adds thousands of rows of repositories
    for statement, found in inserts.items():
        said = f"the longest of {len(found)} insert transactions of {repos.WRITE} rows of a job ({statement})"
        measured("covered.release_kept", max(found), said)
    for item in passing.snapshot().statements:
        measured("covered.pass_beside_requests", item.largest, "statement " + " ".join(item.shape.text.split())[:90])
    for kind, found in calls.items():
        measured("covered.release_kept", max(found), f"the slowest of {len(found)} registrations in {kind}")
    measured("covered.release_kept", max(reads), f"the longest of {len(reads)} full reads the reader wrote")
    for kind, found in holds.items():
        measured("covered.release_kept", max(found), f"the longest of {len(found)} write transactions of {kind}")
    for item in figures.snapshot().statements:
        measured("covered.release_kept", item.largest, "statement " + " ".join(item.shape.text.split())[:90])


REGISTRATIONS = f"""
INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)
SELECT {V7}, l.wg_id, l.epoch, l.tag, l.task_id, l.session_id, 'created', %(sealed)s, %(at)s, %(at)s
FROM hub.pr_link l
"""
ENDING = """
UPDATE hub.covered_repo c SET only_created = true, github_id = 7000 + k.k
FROM (SELECT id, row_number() OVER (ORDER BY full_name) AS k FROM hub.covered_repo) k WHERE k.id = c.id;
UPDATE hub.covered_pull p SET state = 'closed', due_at = NULL
FROM (SELECT id, row_number() OVER (ORDER BY full_name) AS k FROM hub.covered_repo) k
WHERE k.id = p.repo_id AND k.k % 2 = 0 AND p.state = 'open'
"""
"""The hub keeps only what the platform created of every repository, each with an ID of GitHub, and every open pull
request of every second repository ended."""
UNCREATED = (
    "SELECT count(*) FROM hub.covered_repo c WHERE NOT EXISTS (SELECT 1 FROM hub.covered_pull p"
    " WHERE p.repo_id = c.id AND p.platform AND p.state = 'open')"
)
"""The repositories without an open pull request the platform created."""


def test_the_take_over_of_every_pull_request_the_platform_created(
    full: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job `pulls.covered_created` (ADR-4675) at the same size: a third of all pull requests is one of a session.
    Then the hub keeps only what the platform created of every repository, and every open pull request of every
    second one ended: a pass retires each repository without an open pull request the platform created, more than
    half of them (`created.RETIRED`), and looks for another row of the same repository by GitHub's ID for each.
    The slowest run of each statement goes to the row `WORK covered.created_job`.

    The registrations are seeded here, after the quiet step of the scene (`full`), and they are more than ten thousand
    rows: the database is made quiet again before the first timed statement (`quiet`), so the figure holds no
    checkpoint and no autovacuum of this seed."""
    owner.execute(REGISTRATIONS, {"sealed": "I" * 378 + "Q", "at": full.clock() - timedelta(days=1)})
    quiet(migrated_db, "hub.pr_involvement")
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    registered = (OPEN + ENDED) // 3
    passes = (OPEN + ENDED) // (created.BATCH * created.BATCHES) + 2
    for expected in (registered, 0):  # another process walks over all of them again and takes in none twice
        monkeypatch.setattr(created, "STATE", created._State())
        assert sum(created.run_job(full.context) for _pass in range(passes)) == expected
    for statement in ENDING.split(";\n"):
        owner.execute(statement)
    assert created.run_job(full.context) == 0
    (retired,) = full.one("SELECT count(*) FROM hub.covered_repo WHERE state = 'retired'")
    assert full.one(UNCREATED) == (retired,)
    assert REPOS // 2 <= retired < REPOS
    record(figures, "covered.created_job", created.RETIRED)
    given = {"at": created.EPOCH, "id": created.NOBODY, "limit": created.BATCH}
    plan = "\n".join(row[0] for row in owner.execute("EXPLAIN " + created.INVOLVED, given).fetchall())
    assert "pr_involvement_created" in plan, plan
