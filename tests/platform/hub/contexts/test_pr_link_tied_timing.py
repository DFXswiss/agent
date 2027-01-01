"""The statements that decide by the ties of a group (`agent_hub.pulls.held.TIED`, `TIE`), measured at volume with tied
groups in the seed (ADR-1191 section 6; the review to-dos of #4489): the read and the insert of `linked.spread`
(`_SPREAD_FOUND`, `_SPREAD`), the settling (`_SETTLE`), the take-back of a rename (`_TAKEN_BACK`), and of the stored
states the facts of a batch (`linkstates._facts_sql`), the links opened again (`linkstates._REOPENED`) and every
statement of the fill and of a pass. The figures go to the rows `WORK pulls.linked_tied` and
`WORK contexts.link_states_tied` of the response times, which alone judge them (ADR-3753); each is printed with its
name.

The scene is the one of `test_pr_link_pull_timing` (`seed`: 1000 tasks, half of them closed, 620 open links and 6000
that ended, every link named and read, 20 involvement rows per link) with what the hub's own records add in production:

- every repository of the names is a listed core repository whose reader is current, with a row of every named pull
  request: open for the open links and for every twelfth ended one (reopened), else closed or merged as its link ended
  (every second ended link is reported `closed`, the others `merged`);
- every involvement row of a link's own task has its task link (`hub.core_pull_task`, 132,400 rows), so every link is
  tied, to the pull request its group's name says;
- `GROUPS` open links of closed tasks are each marked same with a merged, named link and have no name of their own:
  the most `spread` names in a pass and `settle` settles, each group tied to one pull request;
- `WRONG` more open links of closed tasks are named as a merged pull request their tie contradicts: `settle` looks at
  their groups in every pass and stores nothing;
- `linked.NAMES_MAX` merged, named links have three links each marked same with them that have neither a name nor a
  tie and whose watch rows keep `merged`: the ends a rename of these names takes back.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.contexts import linkstates
from agent_hub.contexts.linkstates import LinkStates
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.pulls import linked
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_link_pull_timing import ENDED, OPEN, REPOS, SEEDED, seed, unname
from tests.platform.hub.contexts.test_pr_link_states_volume import CONFIG, Pool
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

WORK_LINKED = "pulls.linked_tied"
"""The row `WORK pulls.linked_tied` of the response times (`measured-work.csv`)."""
WORK_STATES = "contexts.link_states_tied"
"""The row `WORK contexts.link_states_tied` of the response times (`measured-work.csv`)."""
LINKS = OPEN + ENDED
GROUPS = linked.SETTLE_MAX
"""Groups of an unnamed open link of a closed task and its merged, named root, both tied to the root's pull request."""
WRONG = 100
"""Open links of closed tasks whose name says a merged pull request and whose tie says their own, open one."""
BESIDE = 3
"""Links without a name and without a tie marked same with each renamed link, their watch rows `merged`."""
REOPENED_EVERY = 12
"""Every twelfth ended link's pull request is open at the reader: the even ones are the links reported `closed`."""
REOPENED = LINKS // REOPENED_EVERY - OPEN // REOPENED_EVERY
"""The links stored as closed whose pull request the reader holds as open (`linkstates._REOPENED`)."""
TRIES = 20
LIMIT = 900
"""The seconds a test here may take: the seed, its vacuum and the fill of every link's state come before the timed
calls."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
TIED_TABLES = (*SEEDED, "hub.core_repo", "hub.core_pull", "hub.core_pull_task")

_CLOSED = (
    "UPDATE hub.pr_link l SET outcome = 'closed' FROM hub.pr_link_pull p WHERE p.wg_id = l.wg_id AND p.epoch = l.epoch"
    " AND p.tag = l.tag AND l.wg_id = %(wg)s AND p.number > %(open)s AND p.number %% 2 = 0"
)
"""Every second ended link is reported `closed`."""
_UNSETTLED = (
    'SELECT l.epoch, l.tag, row_number() OVER (ORDER BY l.tag COLLATE "C") AS n FROM hub.pr_link l'
    " JOIN hub.task t ON t.id = l.task_id WHERE l.wg_id = %(wg)s AND t.state = 'closed' AND l.outcome IS NULL"
    " AND l.same_tag IS NULL"
)
"""The open links of closed tasks that are marked with no other link, numbered by their tags."""
_MERGED = (
    'SELECT l.epoch, l.tag, p.repo, p.number, row_number() OVER (ORDER BY l.tag COLLATE "C") AS n FROM hub.pr_link l'
    " JOIN hub.pr_link_pull p ON p.wg_id = l.wg_id AND p.epoch = l.epoch AND p.tag = l.tag"
    " WHERE l.wg_id = %(wg)s AND l.outcome = 'merged' AND l.same_tag IS NULL"
)
"""The merged, named links that are marked with no other link, numbered by their tags."""
_GROUPED = (
    f"WITH u AS ({_UNSETTLED}), r AS ({_MERGED})"
    " UPDATE hub.pr_link l SET same_epoch = r.epoch, same_tag = r.tag FROM u JOIN r ON r.n = u.n"
    " WHERE l.wg_id = %(wg)s AND l.epoch = u.epoch AND l.tag = u.tag AND u.n <= %(groups)s"
)
"""`GROUPS` open links of closed tasks, each marked same with a merged link: the first ones by their tags."""
BESIDE_FROM = 2000
"""The merged links of the renamed groups follow this many others by their tags, far behind the roots of `_GROUPED`."""
_RENAMED = (
    f"WITH r AS ({_MERGED})"
    " UPDATE hub.pr_link l SET same_epoch = root.epoch, same_tag = root.tag FROM r JOIN r root"
    " ON root.n = r.n - (r.n - %(first)s) %% %(size)s WHERE l.wg_id = %(wg)s AND l.epoch = r.epoch AND l.tag = r.tag"
    " AND r.n >= %(first)s AND r.n < %(first)s + %(size)s * %(names)s AND r.n <> root.n"
)
"""`linked.NAMES_MAX` groups of a merged link and `BESIDE` merged links marked same with it."""
_REPOS = (
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reader, reconcile_seconds)"
    " SELECT (%(ids)s::uuid[])[k + 1], %(org)s, 'example-org/repo-' || k, %(now)s, %(now)s, 'ok', 60"
    " FROM generate_series(0, %(repos)s - 1) k"
)
_PULLS = (
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    ' created_at, updated_at, "class", counted, merge_ready, release, read_at, written_by)'
    f" SELECT {V7}, %(org)s, (%(ids)s::uuid[])[1 + i %% %(repos)s], i, 'Pull ' || i, 'someone', false,"
    " CASE WHEN i <= %(open)s OR i %% %(reopened)s = 0 THEN 'open' WHEN i %% 2 = 0 THEN 'closed' ELSE 'merged' END,"
    " 'develop', 'feature-' || i, repeat('a', 40), %(now)s - interval '1 day', %(now)s, 'waiting', true, false,"
    " false, %(now)s, 'reconcile' FROM generate_series(1, %(links)s) i"
)
"""The reader's row of every named pull request (module docstring)."""
_TIES = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)"
    " SELECT v.id, %(org)s, r.id, p.number, v.task_id, v.session_id, v.id, 'read', 'operation', v.at"
    " FROM hub.pr_involvement v JOIN hub.pr_link l ON l.wg_id = v.wg_id AND l.epoch = v.epoch AND l.tag = v.tag"
    " AND l.task_id = v.task_id JOIN hub.pr_link_pull p ON p.wg_id = l.wg_id"
    " AND p.epoch = coalesce(l.same_epoch, l.epoch) AND p.tag = coalesce(l.same_tag, l.tag)"
    " JOIN hub.core_repo r ON r.org_id = p.org_id AND r.full_name = p.repo"
    " WHERE v.wg_id = %(wg)s AND NOT (l.same_tag IS NOT NULL AND l.outcome IS NOT NULL)"
)
"""The task link of every involvement row of a link's own task, which names the pull request its group's name says; a
link marked same with a renamed one has none. The rows are reads, as most rows of a session are."""
_MISNAMED = (
    f"WITH u AS ({_UNSETTLED}), r AS ({_MERGED})"
    " UPDATE hub.pr_link_pull p SET repo = r.repo, number = r.number FROM u JOIN r ON r.n = u.n + %(offset)s"
    " WHERE p.wg_id = %(wg)s AND p.epoch = u.epoch AND p.tag = u.tag AND u.n <= %(wrong)s RETURNING p.tag"
)
"""`WRONG` of the other open links of closed tasks, each named as a merged pull request no group of the scene is."""
_KEPT = (
    "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
    " SELECT l.wg_id, l.epoch, l.tag, 'merged', %(now)s, %(now)s FROM hub.pr_link l"
    " WHERE l.wg_id = %(wg)s AND l.same_tag IS NOT NULL AND l.outcome IS NOT NULL"
)
"""The end the old name put on the watch rows of the links marked same with a renamed one."""
_MARKED = (
    "SELECT tag, same_tag FROM hub.pr_link WHERE wg_id = %(wg)s AND same_tag IS NOT NULL AND outcome IS {ended} NULL"
)
"""The links marked same with another one and that one: those without an outcome, or with `NOT` those with one."""
_UNSETTLE = (
    "DELETE FROM hub.pr_link_watch w USING hub.pr_link l WHERE l.wg_id = w.wg_id AND l.epoch = w.epoch"
    " AND l.tag = w.tag AND l.outcome IS NULL"
)
"""The watch rows a settling wrote, removed again: every one of a link without an outcome."""


@dataclass(frozen=True)
class Scene:
    """The groups of the seed: the unnamed links of `GROUPS` with their roots, the links marked same with a renamed one
    with that one, and the links named against their tie."""

    wg: UUID
    unnamed: dict[str, str]
    beside: dict[str, str]
    wrong: list[str]

    @property
    def links(self) -> list[tuple[int, str]]:
        """Every link of a group and every link named against its tie, the links of a group together."""
        grouped = [tag for pair in (*self.unnamed.items(), *self.beside.items()) for tag in pair]
        return [(1, tag) for tag in dict.fromkeys([*grouped, *self.wrong])]


def tie(checkpoints: Checkpoints, owner: psycopg.Connection[Any], database: HubDatabase) -> Scene:
    """What the module docstring adds to `seed`, written by the database's owner (no hub statement)."""
    scene, now = checkpoints.scene, checkpoints.outbox.hub.clock()
    ids = [str(uuid7()) for _ in range(REPOS)]
    values = {"wg": scene.wg, "org": scene.org, "now": now, "ids": ids, "repos": REPOS, "open": OPEN}
    owner.execute(_CLOSED, values)
    owner.execute(_GROUPED, {**values, "groups": GROUPS})
    names = {"first": BESIDE_FROM + 1, "size": BESIDE + 1, "names": linked.NAMES_MAX}
    owner.execute(_RENAMED, {**values, **names})
    owner.execute(_REPOS, values)
    owner.execute(_PULLS, {**values, "links": LINKS, "reopened": REOPENED_EVERY})
    # no setting row exists, so the trigger `core_pull_task_link_pull` would change nothing: the bulk insert skips it
    owner.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER core_pull_task_link_pull")
    owner.execute(_TIES, values)
    owner.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER core_pull_task_link_pull")
    wrong = [str(row[0]) for row in owner.execute(_MISNAMED, {**values, "offset": 1000, "wrong": WRONG}).fetchall()]
    unnamed = {str(tag): str(root) for tag, root in owner.execute(_MARKED.format(ended=""), values).fetchall()}
    beside = {str(tag): str(root) for tag, root in owner.execute(_MARKED.format(ended="NOT"), values).fetchall()}
    unname(database, str(scene.wg), [*unnamed, *beside])
    owner.execute(_KEPT, values)
    assert (len(unnamed), len(beside), len(wrong)) == (GROUPS, BESIDE * linked.NAMES_MAX, WRONG)
    assert len(set(beside.values())) == linked.NAMES_MAX
    return Scene(UUID(str(scene.wg)), unnamed, beside, wrong)


@pytest.fixture
def tied(checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> Scene:
    """`seed` and `tie` before the test's call as marked fixture setup, then their vacuum, analyze and checkpoint."""
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    with statement_budget.fixture_setup("tied"):
        seed(checkpoints, task)
        scene = tie(checkpoints, owner, migrated_db)
    quiet(migrated_db, *TIED_TABLES)
    return scene


def slowest(call: Callable[[], float], tries: int = TRIES) -> float:
    """The slowest of `tries` calls, each measured on its own by `call` itself (ADR-1191 section 2: every single call,
    no percentile)."""
    return max(call() for _ in range(tries))


@pytest.mark.timing
@pytest.mark.timeout(LIMIT)
def test_the_statements_of_pulls_linked_with_tied_groups_are_measured(
    checkpoints: Checkpoints, tied: Scene, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    hub = checkpoints.outbox.hub
    figures: dict[str, float] = {}

    def found() -> float:
        with transaction(hub.pool) as connection:
            connection.execute(linked.NO_JIT)
            began = time.perf_counter()
            rows = connection.execute(linked._sql(linked._SPREAD_FOUND), {"max": linked.SETTLE_MAX}).fetchall()
            took = time.perf_counter() - began
        assert {str(row[2]): str(row[4]) for row in rows} == tied.unnamed  # each unnamed link with its group's root
        return took

    figures[f"_SPREAD_FOUND, {GROUPS} candidates of tied groups"] = slowest(found)

    def spread() -> float:
        unname(migrated_db, str(tied.wg), list(tied.unnamed))  # the names of the call before (untimed)
        began = time.perf_counter()
        with transaction(hub.pool) as connection:
            named = linked.spread(connection, hub.clock())
        took = time.perf_counter() - began
        assert named == GROUPS
        return took

    figures[f"spread with _SPREAD, {GROUPS} names of tied groups, begin to commit"] = slowest(spread)

    def nothing_found() -> float:
        began = time.perf_counter()
        with transaction(hub.pool) as connection:
            named = linked.spread(connection, hub.clock())
        assert named == 0
        return time.perf_counter() - began

    figures["spread, nothing to name"] = slowest(nothing_found)

    def settle(settles: int) -> float:
        began = time.perf_counter()
        with transaction(hub.pool) as connection:
            settled = linked.settle(connection, hub.clock())
        took = time.perf_counter() - began
        assert len(settled) == settles
        return took

    def settle_all() -> float:
        owner.execute(_UNSETTLE)  # the rows of the call before (untimed)
        return settle(GROUPS)

    figures[f"_SETTLE, {GROUPS} links of tied groups, begin to commit"] = slowest(settle_all)
    # at rest: the links named against their tie would change, so each pass reads their groups and stores nothing
    figures[f"_SETTLE, nothing to settle beside {WRONG} links named against their tie"] = slowest(lambda: settle(0))

    renamed = sorted(set(tied.beside.values()))
    with hub.pool.connection() as connection:

        def taken_back() -> float:
            took = 0.0
            with connection.transaction():
                began = time.perf_counter()
                taken, left = linked._taken(connection, linked._TAKEN_BACK, ([1] * len(renamed), renamed, tied.wg))
                took = time.perf_counter() - began
                assert (sorted(end.tag for end in taken), left) == (sorted(tied.beside), [])
                raise psycopg.Rollback  # each call measures the same rows
            return took

        figures[f"_TAKEN_BACK, {len(renamed)} renamed links, {len(tied.beside)} ends taken back"] = slowest(taken_back)
    for name, seconds in figures.items():  # the row `WORK pulls.linked_tied` takes the slowest; no test judges it
        measured(WORK_LINKED, seconds, name)


@pytest.mark.timing
@pytest.mark.timeout(LIMIT)
def test_the_statements_of_the_link_states_with_tied_groups_are_measured(checkpoints: Checkpoints, tied: Scene) -> None:
    hub = checkpoints.outbox.hub
    figures: dict[str, float] = {}

    def run(job: Any, what: str) -> None:
        pool, began = Pool(hub.pool), time.perf_counter()
        changed = job(SimpleNamespace(pool=pool, clock=hub.clock, config=CONFIG))
        print(f"{what}: {time.perf_counter() - began:.1f} s for {changed} links")
        figures[f"{what}: the slowest of {len(pool.taken)} statements"] = max(pool.taken)

    run(linkstates.fill, f"the first fill of {LINKS} links")
    a_pass = LinkStates()
    run(a_pass, "the first pass, which settles the tied groups")
    run(a_pass, "a pass at rest")
    with hub.pool.connection() as connection:

        def reopened() -> float:
            began = time.perf_counter()
            rows = connection.execute(linkstates._REOPENED, {"most": linkstates.WALK}, prepare=False).fetchall()
            took = time.perf_counter() - began
            assert len(rows) == REOPENED
            return took

        figures[f"_REOPENED, {REOPENED} closed links of an open pull request"] = slowest(reopened)
        links = tied.links
        batches = [links[start : start + linkstates.BATCH] for start in range(0, len(links), linkstates.BATCH)]
        taken: list[float] = []
        for batch in batches:
            params = linkstates._params(tied.wg, batch)
            began = time.perf_counter()
            rows = connection.execute(linkstates._facts_sql(), params, prepare=False).fetchall()
            taken.append(time.perf_counter() - began)
            assert len(rows) == len(batch)
        figures[f"_facts_sql, the slowest of {len(batches)} batches of tied groups"] = max(taken)
    for name, seconds in figures.items():  # the row `WORK contexts.link_states_tied` takes the slowest
        measured(WORK_STATES, seconds, name)
