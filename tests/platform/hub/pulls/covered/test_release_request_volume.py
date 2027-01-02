"""The whole request `POST /v1/device/pr-involvement` that registers a release pull request (ADR-4675), at the size of
the page of the covered repositories (ADR-4518, ADR-1191 section 6; to-do 01a2d475-bc83-756e-974b-30777d2d7d4c): 150
repositories of the session's organization with 1,000 open pull requests and 30,000 ended ones, their links and
the platform's records of them.

`tests/platform/hub/pulls/covered/test_covered_volume.py` measures what the request runs for the pull request
(`created.keep`) on a connection of its own. Here a device sends the request to a hub, and the figure is the hub's own
of each whole request (`agent_hub.http.timing`, the figure of its line `hub.request`): the device's sign-in, the
session, the audit lock, the rows of the pull request and the audit entry. Each kind of registration is measured by
itself: in a repository the hub covers, in one it has no row of, as a replay, of a pull request a delivery wrote
already, and inside a running insert of a job that adds the row of the same name with `repos.WRITE` others, both ways
of `test_covered_volume.inside_inserts`. The slowest request of each kind and the slowest run of each of its
statements go to the row `WORK covered.release_request` of the list of the response times, which judges them at its
maximum; the test judges no time (ADR-3753)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.operations import limits
from agent_hub.pulls.covered import repos
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.conftest import (
    checkpoints,
    desk,
    fleet,
    fresh_chains,
    fresh_state,
    outbox,
    published,
    task_signals,
    world,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measured import measured
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.covered.test_covered_volume import INSERT_ROUNDS, INSERTS, insert
from tests.platform.hub.quiet import quiet

REPOS, OPEN, ENDED = 150, 1000, 30_000
ROUNDS = 20
ROUTE = "POST /v1/device/pr-involvement"
WORK = "covered.release_request"
HEAD = "c" * 40
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
TAG = "rpad(md5({n}::text), 42, 'x') || 'A'"
SEED = f"""
INSERT INTO hub.covered_repo (id, org_id, full_name, state, due_at, first_seen_at)
SELECT {V7}, %(org)s, 'second-org/app-' || n, 'covered', %(now)s, %(now)s FROM generate_series(0, {REPOS - 1}) n;
INSERT INTO hub.installation_reach (org_id, repos, read_at)
SELECT %(org)s, array_agg('second-org/app-' || n), %(now)s FROM generate_series(0, {REPOS - 1}) n;
INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, changed_at, read_at, asked_at, due_at, mergeable, mergeable_current, ci, rollup)
SELECT {V7}, r.org_id, r.id, n, lpad(to_hex(n), 8, '0') || ' - Change ' || n, 'dev-one', false, '{{ci}}',
  CASE WHEN n <= {OPEN} THEN 'open' ELSE 'merged' END, 'main', 'feature-' || n, lpad(to_hex(n), 40, '0'),
  %(now)s, %(now)s, %(now)s, %(now)s, %(now)s - interval '10 minutes', CASE WHEN n <= {OPEN} THEN %(now)s END,
  'clean', true, 'success', 'SUCCESS'
FROM (SELECT id, org_id, row_number() OVER (ORDER BY full_name) - 1 AS k FROM hub.covered_repo
  WHERE org_id = %(org)s) r
JOIN generate_series(1, {OPEN + ENDED}) n ON n %% {REPOS} = r.k;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT %(wg)s, 1, {TAG.format(n="n")}, %(task)s, gen_random_uuid(), %(now)s
FROM generate_series(1, {OPEN + ENDED}) n WHERE n %% 3 = 0;
INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)
SELECT %(wg)s, 1, {TAG.format(n="p.number")}, p.org_id, c.full_name, p.number, 'device', %(now)s
FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.org_id = %(org)s AND p.number %% 3 = 0;
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at, updated_at)
SELECT {V7}, p.org_id, %(wg)s, c.full_name, p.number, p.head_sha, %(task)s, %(now)s, %(now)s, %(now)s
FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.org_id = %(org)s AND p.number %% 2 = 0
"""
"""The page of the session's organization, as `test_covered_volume.SEED` builds it for its own."""
HOOK = (
    "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, retired_at, kind, app_id)"
    " VALUES (%s, 'second-org', %s, %s, %s, NULL, 'owner', NULL)"
)
SEEDED = ("covered_repo", "covered_pull", "pr_link", "pr_link_pull", "pull_record_pull")
WRITTEN = (
    "SELECT c.full_name, p.number FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id"
    " WHERE p.org_id = %s AND p.state = 'open' AND NOT p.platform ORDER BY p.number LIMIT %s"
)
"""Open pull requests a delivery or a read wrote, which the platform did not create so far."""
__all__ = [
    "checkpoints",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "outbox",
    "published",
    "task_signals",
    "world",
]
"""The fixtures of the contexts suites (`tests/platform/hub/contexts/conftest.py`), taken as
`tests/platform/hub/records/test_outside_timing.py` takes them: for this module alone, whose `world` is theirs and not
that of the covered repositories."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Iterator[Ops]:
    """The hub whose core organization is the session's: a device's row names its pull request in the clear there."""
    found = Ops(checkpoints.outbox, fleet)
    state = found.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(found.scene.org)))
    yield found
    state.hub = original


def test_the_whole_request_that_registers_a_release_pull_request_at_the_size_of_the_page(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    org, now = UUID(str(ops.desk.org)), ops.hub.clock()
    owner.execute(HOOK, (uuid4(), b"\x01" * 32, now, uuid4()))
    for statement in SEED.split(";\n"):
        owner.execute(statement, {"org": org, "wg": ops.desk.wg, "task": task, "now": now})
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    kinds: dict[str, timing.Timings] = {}

    def registered(kind: str, name: str, number: int, replayed: bool = False) -> None:
        """One whole request of a device, recorded by the hub with the requests of its kind alone."""
        monkeypatch.setattr(timing, "TIMINGS", kinds.setdefault(kind, timing.Timings()))
        pull = {"repo": name, "number": number, "head_sha": HEAD}
        assert involve(ops, session, new_id(), "created", pull=pull, release=True) == (200, {"replayed": replayed})

    for number in range(ROUNDS):
        registered("in a covered repository", f"second-org/app-{number}", 900_000 + number)
        registered("in a repository without a row", f"third-org/new-{number}", 1)
        registered("as a replay", f"second-org/app-{number}", 900_000 + number, replayed=True)
    for name, number in ops.desk.rows(WRITTEN, org, ROUNDS):
        registered("of a pull request a delivery wrote already", str(name), int(number))
    inside_inserts(ops, org, now, registered)
    kept = "SELECT count(*) FROM hub.covered_pull WHERE org_id = %s AND platform"
    assert ops.desk.rows(kept, org) == [(3 * ROUNDS + len(INSERTS) * 2 * INSERT_ROUNDS,)]
    for kind, figures in kinds.items():
        snapshot = figures.snapshot()
        [request] = [one for one in snapshot.routes if f"{one.method} {one.route}" == ROUTE]
        assert snapshot.failures == 0
        measured(WORK, request.largest, f"the slowest of {request.count} whole requests {kind}")
        for item in snapshot.statements:
            if item.owner == ROUTE:
                measured(WORK, item.largest, f"{kind}: statement " + " ".join(item.shape.text.split())[:90])


def inside_inserts(ops: Ops, org: UUID, now: Any, registered: Callable[[str, str, int], None]) -> None:
    """A whole request that registers a name inside a running insert of `repos.WRITE` rows of a job, for each
    statement with which a job adds rows and both ways (`test_covered_volume.inside_inserts`): beside the insert, both
    beginning together, and behind it, where the job commits only once the database says that a backend waits for
    it."""
    for statement in INSERTS:
        for waited in (False, True):
            kind = f"{'behind' if waited else 'beside'} a job's insert of {repos.WRITE} rows ({statement})"
            for round_ in range(INSERT_ROUNDS):
                stem = f"second-org/ins-{statement.lower().replace('_', '-')}-{int(waited)}-{round_}"
                names = [f"{stem}-{number:03}" for number in range(repos.WRITE)]
                both, inserted = threading.Barrier(2), threading.Event()
                lasted: list[float] | None = None if waited else []
                job = {"org": org, "statement": statement, "names": names, "now": now}
                given = {**job, "both": both, "inserted": inserted, "lasted": lasted}
                thread = threading.Thread(target=insert, args=(ops.hub.pool,), kwargs=given)
                thread.start()
                both.wait(5)
                if waited:
                    assert inserted.wait(10)
                registered(kind, names[0], 1)
                thread.join(20)
                assert not thread.is_alive()
                assert waited or lasted
