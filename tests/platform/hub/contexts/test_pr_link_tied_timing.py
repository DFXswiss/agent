"""The statements of the link jobs with groups marked same whose links the hub's own records tie to a pull request
(`agent_hub.pulls.held.TIE`), at the volume of `test_pr_link_pull_timing.seed`: 1000 tasks, 620 open links and 6000
that ended, every link named in the clear, 20 involvement rows per link. On top of that seed the 20 repositories are
core ones a reader keeps (`hub.core_repo`), 200 open links of closed tasks are marked same with a link that ended
(`groups`) - in two distributions, each test once with either (`DISTRIBUTIONS`): 200 pairs, and one pull request of all
200 links with one root, whose links each find 200 others -, and every link has a watch row that names the pull
request of its group's root, which `hub.core_pull_task` ties to the link's task - but the roots in
`Tied.untied`, which stay without a tie.

- `WORK pulls.linked_tied`: the transactions of `agent_hub.pulls.linked` that read the ties of a group, each from its
  begin to the end of its commit - `spread` naming `SETTLE_MAX` links (`_SPREAD_FOUND`, `_SPREAD`), `settle` settling
  `SETTLE_MAX` links (`_SETTLE`), and a member's rename of `NAMES_MAX` links that takes back the ends of the untied
  roots (`_TAKEN_BACK`, `_REOPENED_ALL`); the same rename as a whole request, held to the maximum of its endpoint.
- `WORK contexts.link_states_tied`: the statements of `agent_hub.contexts.linkstates` - the facts of every link
  (`_facts_sql`, a batch a statement), and in a pass the look for the links opened again (`_REOPENED`) among about 3000
  links stored as closed whose pull request the reader holds as open since before their end.

The figures go to the list of the response times (`tests/platform/hub/measured.py`), which alone judges them. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import contextlib
import itertools
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import linkstates
from agent_hub.db.pool import transaction
from agent_hub.pulls import linked
from agent_hub.sessions.effects import Effects
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_link_pull_timing import (
    BUDGET_MS,
    OPEN,
    REPOS,
    SEEDED,
    SLOWEST,
    groups,
    seed,
    unname,
)
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

LINKED = "pulls.linked_tied"
STATES = "contexts.link_states_tied"
ROUNDS = 10
"""The calls of each transaction of `LINKED`; the slowest one is the row's value."""
CONFIG = SimpleNamespace(device_online_seconds=90)
SHA = "a" * 40
KEPT = ("hub.core_repo", "hub.core_pull", "hub.core_pull_task")

CORE_REPOS = (
    "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds)"
    " SELECT gen_random_uuid(), %s, 'example-org/repo-' || i, 7000 + i, %s, 'ok', 60 FROM generate_series(0, %s) i"
)
"""The seed's repositories as core ones a reader keeps current."""
WATCHED = (
    "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
    " SELECT l.wg_id, l.epoch, l.tag, coalesce(l.outcome, 'clean'), %s, %s, r.id, p.number FROM hub.pr_link l"
    " JOIN hub.pr_link_pull p ON p.wg_id = l.wg_id AND p.epoch = coalesce(l.same_epoch, l.epoch)"
    " AND p.tag = coalesce(l.same_tag, l.tag)"
    " JOIN hub.core_repo r ON r.org_id = p.org_id AND r.full_name = p.repo WHERE l.wg_id = %s"
)
"""A watch row for every link: the end a device reported, else `clean`, and the pull request its group's root names."""
TASKS_TIED = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
    " SELECT gen_random_uuid(), %s, w.repo_id, w.number, l.task_id, 'title', %s FROM hub.pr_link_watch w"
    " JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag"
    " WHERE w.wg_id = %s AND l.tag <> ALL(%s::text[])"
)
"""The hub's own record that ties the pull request of each watch row to the link's task, but for the tags given."""
CLOSED = (
    "UPDATE hub.pr_link SET outcome = 'closed' WHERE wg_id = %s AND outcome IS NOT NULL"
    " AND ascii(substr(tag, 1, 1)) %% 2 = 0"
)
"""About every second link that ended was closed, not merged."""
READ_BEFORE = (
    "UPDATE hub.pr_link_pull p SET read_at = p.read_at - interval '1 hour', github_at = p.github_at - interval '1 hour'"
    " FROM hub.pr_link l WHERE l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag AND l.outcome = 'closed'"
)
"""The own read of a closed link's pull request is an hour older than its end: it says nothing against the end."""
HELD_OPEN = (
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, mergeable, mergeable_head_sha, mergeable_base_sha, mergeable_current, class, counted,"
    " merge_ready, release, read_at, written_by) SELECT gen_random_uuid(), r.org_id, r.id, p.number, 'A change',"
    " 'someone', false, 'open', 'develop', 'feature/x', %s, p.read_at, p.read_at, 'conflict', %s, %s, true, 'conflict',"
    " true, false, false, p.read_at, 'reconcile' FROM hub.pr_link_pull p JOIN hub.pr_link l ON l.wg_id = p.wg_id"
    " AND l.epoch = p.epoch AND l.tag = p.tag JOIN hub.core_repo r ON r.org_id = p.org_id AND r.full_name = p.repo"
    " WHERE p.wg_id = %s AND l.outcome = 'closed'"
)
"""The reader's row of every closed link's pull request: open, read an hour before the link's end."""
UNSETTLED = (
    "UPDATE hub.pr_link_watch w SET state = 'clean' FROM hub.pr_link l WHERE l.wg_id = w.wg_id AND l.epoch = w.epoch"
    " AND l.tag = w.tag AND w.wg_id = %s AND l.outcome IS NULL AND w.state <> 'clean'"
)
"""The watch rows a settling wrote, as they were."""
OLD_NAMES = (
    "UPDATE hub.pr_link_pull p SET repo = r.repo, number = r.number, state = 'merged', github_at = r.github_at,"
    " read_at = r.read_at FROM hub.pr_link l"
    " JOIN hub.pr_link_pull r ON r.wg_id = l.wg_id AND r.epoch = l.same_epoch AND r.tag = l.same_tag"
    " WHERE p.wg_id = l.wg_id AND p.epoch = l.epoch AND p.tag = l.tag AND l.wg_id = %s AND l.tag = ANY(%s)"
)
"""The names a rename replaced, as `spread` gave them: the name of the group's root, read as merged."""
READ_MERGED = (
    "UPDATE hub.pr_link_pull SET state = 'merged', github_at = %s, read_at = %s WHERE wg_id = %s AND tag = ANY(%s)"
)
"""The names `spread` stored, read as merged."""
UNADOPTED = (
    "DELETE FROM hub.pr_involvement i USING hub.task t WHERE t.id = i.task_id AND t.state <> 'closed'"
    " AND i.wg_id = %s AND i.tag = ANY(%s)"
)
"""No open task watches the given links any more (the seed's adopted ones, `ADOPTED_EVERY`): as the test database's
superuser, the hub's own role deletes no involvement row."""
READ_OPEN = "UPDATE hub.pr_link_pull SET state = 'open' WHERE wg_id = %s AND number <= %s AND state = 'merged'"
"""The names the seed gave the open links, read as open again: such a link is not settled."""
ENDED_AGAIN = "UPDATE hub.pr_link_watch SET state = 'merged' WHERE wg_id = %s AND tag = ANY(%s)"
"""The ends a rename took back, stored again."""
ROOTS = (
    "SELECT w.state, count(*) FROM hub.pr_link l JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id"
    " AND w.epoch = l.same_epoch AND w.tag = l.same_tag WHERE l.wg_id = %s AND l.tag = ANY(%s)"
    " GROUP BY w.state ORDER BY w.state"
)
"""The states of the watch rows of the roots of the given links, each with its number."""


DISTRIBUTIONS = ("pairs", "one group")
"""How the 200 links marked same are spread (`tie`): each with a root of its own, or all of them with one root, so one
pull request of 201 links, whose links each find 200 others where a pair finds one."""


@dataclass(frozen=True)
class Tied:
    """The groups of `tie`: the tags of the 200 links marked same, those of them a member renames, the roots of every
    second of these, which no record of the hub ties to a pull request, and the root of each of the 200 links."""

    members: list[str]
    renamed: list[str]
    untied: list[str]
    roots: dict[str, str]

    def ends_taken_back(self) -> list[tuple[str, int]]:
        """What `ROOTS` gives for `renamed` after a rename: `checking` for each link whose root has no tie and whose
        group has no link that keeps the old name, so the root's end was taken back, and `merged` for each other one:
        a root the hub's records tie to its pull request keeps its end, and so does the root of the one large group,
        whose other links still say that pull request."""
        stays = {self.roots[tag] for tag in self.members if tag not in self.renamed}
        states = Counter(
            "checking" if self.roots[tag] in self.untied and self.roots[tag] not in stays else "merged"
            for tag in self.renamed
        )
        return sorted(states.items())


def tie(checkpoints: Checkpoints, database: HubDatabase, distribution: str) -> Tied:
    """The seed's repositories as core ones, 200 links marked same (`groups`, unnamed) as `distribution` says
    (`DISTRIBUTIONS`), and for every link a watch row with the pull request of its group's root, tied to the link's
    task (`TASKS_TIED`) but for the roots of `Tied.untied`. The test's own SQL, run inside the marker of a fixture's
    setup."""
    scene, desk, now = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    members = sorted(groups(checkpoints, database))
    marks = "SELECT tag, same_tag FROM hub.pr_link WHERE wg_id = %s AND tag = ANY(%s)"
    if distribution == "one group":
        one = min(str(root) for _tag, root in desk.rows(marks, scene.wg, members))
        desk.execute("UPDATE hub.pr_link SET same_tag = %s WHERE wg_id = %s AND tag = ANY(%s)", one, scene.wg, members)
        desk.execute("ANALYZE hub.pr_link")
    roots = {str(tag): str(root) for tag, root in desk.rows(marks, scene.wg, members)}
    groups_made = len(members) if distribution == "pairs" else 1
    assert (sorted(roots), len(set(roots.values()))) == (members, groups_made)  # the affected tags and their groups
    renamed = members[: linked.NAMES_MAX]
    untied = sorted({roots[tag] for tag in renamed[::2]})
    desk.execute(CORE_REPOS, scene.org, now, REPOS - 1)
    desk.execute(WATCHED, now, now, scene.wg)
    desk.execute(TASKS_TIED, scene.org, now, scene.wg, untied)
    assert desk.rows("SELECT count(*) FROM hub.pr_link_watch WHERE wg_id = %s", scene.wg) == desk.rows(
        "SELECT count(*) FROM hub.pr_link WHERE wg_id = %s", scene.wg
    )
    return Tied(members, renamed, untied, roots)


@pytest.fixture(params=DISTRIBUTIONS)
def tied(checkpoints: Checkpoints, migrated_db: HubDatabase, request: pytest.FixtureRequest) -> Tied:
    """The seed with every open link's pull request read as merged, then tied (`tie`), in each distribution."""
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    with statement_budget.fixture_setup("tied"):
        seed(checkpoints, task)
        checkpoints.outbox.desk.execute("UPDATE hub.pr_link_pull SET state = 'merged' WHERE number <= %s", OPEN)
        found = tie(checkpoints, migrated_db, str(request.param))
    quiet(migrated_db, *SEEDED, *KEPT)
    return found


@pytest.fixture(params=DISTRIBUTIONS)
def closed(checkpoints: Checkpoints, migrated_db: HubDatabase, request: pytest.FixtureRequest) -> Tied:
    """The seed with about every second ended link closed (`CLOSED`, `READ_BEFORE`), then tied (`tie`) in each
    distribution, and the reader's open row of each closed link's pull request (`HELD_OPEN`)."""
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    desk, wg = checkpoints.outbox.desk, checkpoints.scene.wg
    with statement_budget.fixture_setup("closed"):
        seed(checkpoints, task)
        desk.execute(CLOSED, wg)
        desk.execute(READ_BEFORE)
        found = tie(checkpoints, migrated_db, str(request.param))
        desk.execute(HELD_OPEN, SHA, SHA, SHA, wg)
    quiet(migrated_db, *SEEDED, *KEPT)
    return found


def figures(
    what: str,
    call: Callable[[], object],
    before: Callable[[], object] | None = None,
    after: Callable[[], object] | None = None,
) -> None:
    """`ROUNDS` calls of one transaction of `LINKED`, each handed to the list (`measured`); `before` and `after` run
    untimed around each call. Prints the slowest statement of the calls."""
    for _ in range(ROUNDS):
        if before is not None:
            before()
        with SLOWEST.during():
            began = time.perf_counter()
            call()
            took = time.perf_counter() - began
        if after is not None:
            after()
        measured(LINKED, took, what)
    print(f"{what}: slowest statement {SLOWEST.taken()}")


@pytest.mark.timing
def test_the_transactions_of_the_link_job_with_tied_groups_are_measured(
    checkpoints: Checkpoints, tied: Tied, migrated_db: HubDatabase
) -> None:
    hub, desk, scene = checkpoints.outbox.hub, checkpoints.outbox.desk, checkpoints.scene
    wg = scene.wg

    # 1. `spread`: every group's unnamed link takes the name of its root, which its own tie says as well
    named: list[int] = []

    def spread() -> None:
        with transaction(hub.pool) as connection:
            named.append(linked.spread(connection, hub.clock()))

    figures("spread naming 200 links of tied groups", spread, lambda: unname(migrated_db, wg, tied.members))
    assert set(named) == {linked.SETTLE_MAX}
    # exactly the links marked same were named, each as the root of its group
    as_root = (
        "SELECT p.tag FROM hub.pr_link_pull p JOIN hub.pr_link l ON l.wg_id = p.wg_id AND l.epoch = p.epoch"
        " AND l.tag = p.tag JOIN hub.pr_link_pull r ON r.wg_id = l.wg_id AND r.epoch = l.same_epoch"
        " AND r.tag = l.same_tag WHERE p.wg_id = %s AND (p.org_id, p.repo, p.number) = (r.org_id, r.repo, r.number)"
    )
    assert sorted(str(row[0]) for row in desk.rows(as_root, wg)) == tied.members

    # 2. `settle`: the named pull requests read merged, each link's name the one its group is tied to; the links
    # marked same are the only ones to settle (no open task watches one, the other open links read open again)
    with migrated_db.admin() as admin:
        admin.execute(UNADOPTED, (wg, tied.members))
    desk.execute(READ_OPEN, wg, OPEN)
    desk.execute(READ_MERGED, hub.clock(), hub.clock(), wg, tied.members)
    settled: list[int] = []
    written: list[tuple[str, str]] = []

    def settle() -> None:
        with transaction(hub.pool) as connection:
            found = linked.settle(connection, hub.clock())
        settled.append(len(found))
        written[:] = [(tag, state) for _wg, _epoch, tag, state in found]

    figures("settling 200 links, tied groups among them", settle, lambda: desk.execute(UNSETTLED, wg))
    assert set(settled) == {linked.SETTLE_MAX}
    # the links settled: each once and as merged, and they are exactly the 200 links marked same
    assert (len({tag for tag, _state in written}), {state for _tag, state in written}) == (len(written), {"merged"})
    assert sorted(tag for tag, _state in written) == tied.members

    # 3. a member's rename of links whose old name put its end on the group's root: taken back where no tie holds it
    desk.execute(
        "UPDATE hub.pr_link_pull SET source = 'member', named_by = %s WHERE wg_id = %s AND tag = ANY(%s)",
        scene.writer.id,
        wg,
        tied.renamed,
    )
    names = desk.rows("SELECT tag, repo FROM hub.pr_link_pull WHERE wg_id = %s AND tag = ANY(%s)", wg, tied.renamed)
    repos = {str(tag): str(repo) for tag, repo in names}
    numbers = itertools.count(100_000)
    found: list[dict[str, int]] = []

    def old_names() -> None:
        desk.execute(OLD_NAMES, wg, tied.renamed)
        desk.execute(ENDED_AGAIN, wg, tied.untied)

    def rename() -> None:
        items = [linked.Naming(1, tag, repos[tag], next(numbers)) for tag in tied.renamed]
        with transaction(hub.pool) as connection:
            found.append(
                linked.named_by_member(
                    connection,
                    UUID(scene.writer.id),
                    UUID(wg),
                    items,
                    now=hub.clock(),
                    effects=Effects(),
                    online_seconds=CONFIG.device_online_seconds,
                )
            )

    def taken_back() -> None:
        assert found[-1]["named"] == len(tied.renamed)
        # the end of a root without a tie is taken back; a root the hub's records tie to its pull request keeps it
        assert desk.rows(ROOTS, wg, tied.renamed) == tied.ends_taken_back()

    figures("a member's rename of 50 links of tied groups", rename, old_names, taken_back)

    # 4. the same rename as the whole request, with what it stores of the links after its commit
    path = f"/v1/workgroups/{wg}/pr-links/pulls"
    took: list[float] = []
    for _ in range(ROUNDS):
        old_names()
        items = [{"epoch": 1, "tag": tag, "repo": repos[tag], "number": next(numbers)} for tag in tied.renamed]
        with SLOWEST.during():
            began = time.perf_counter()
            response = scene.writer.browser.post(path, json={"items": items}, extensions=NOT_CONTRACT)
            took.append((time.perf_counter() - began) * 1000)
        assert response.status_code == 200, response.text
        found.append(response.json())
        taken_back()
    print(f"POST pr-links/pulls, 50 links of tied groups: max {max(took):.1f} ms, slowest statement {SLOWEST.taken()}")
    assert max(took) <= BUDGET_MS


class Timed:
    """A connection of the job, each statement timed with its text and kept with the number of its rows."""

    def __init__(self, connection: Any, taken: list[tuple[float, str]], rows: list[tuple[str, int]]) -> None:
        self._connection, self._taken, self._rows = connection, taken, rows

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def execute(self, *values: Any, **named: Any) -> Any:
        began = time.perf_counter()
        answer = self._connection.execute(*values, **named)
        text = values[0] if values and isinstance(values[0], str) else ""
        self._taken.append((time.perf_counter() - began, text))
        self._rows.append((text, int(answer.rowcount)))
        return answer


class Pool:
    """The hub's pool, whose connections are `Timed`."""

    def __init__(self, pool: Any) -> None:
        self._pool, self.taken, self.rows = pool, list[tuple[float, str]](), list[tuple[str, int]]()

    @contextlib.contextmanager
    def connection(self) -> Iterator[Any]:
        with self._pool.connection() as connection:
            yield Timed(connection, self.taken, self.rows)

    def found(self, statement: str) -> list[int]:
        """The number of rows of each run of `statement`."""
        return [rows for text, rows in self.rows if text == statement]

    def of(self, statement: str) -> list[float]:
        """The seconds of each run of `statement`."""
        return [seconds for seconds, text in self.taken if text == statement]

    def slowest(self) -> tuple[float, str]:
        return max(self.taken)


@pytest.mark.timing
def test_the_statements_of_the_link_states_with_tied_groups_are_measured(
    checkpoints: Checkpoints, closed: Tied
) -> None:
    hub, desk, scene = checkpoints.outbox.hub, checkpoints.outbox.desk, checkpoints.scene
    wg, now = UUID(scene.wg), hub.clock()
    links = desk.rows("SELECT epoch, tag FROM hub.pr_link WHERE wg_id = %s", wg)
    keys = [(int(epoch), str(tag)) for epoch, tag in links]

    # every link worked out: the facts of each batch, tied links with and without a name among them
    pool = Pool(hub.pool)
    with pool.connection() as connection:
        linkstates.refresh(connection, wg, keys, now, CONFIG.device_online_seconds)
    facts = pool.of(linkstates._facts_sql())
    assert len(facts) >= len(keys) // linkstates.CHUNK
    measured(STATES, max(facts), f"the facts of a batch, the slowest of {len(facts)} statements for {len(keys)} links")
    seconds, text = pool.slowest()
    measured(STATES, seconds, f"every link worked out, the slowest of {len(pool.taken)} statements: {text[:60]!r}")
    ended = "SELECT count(*) FROM hub.pr_link_state WHERE wg_id = %s AND state = 'ended' AND reason = 'closed'"
    [(stored,)] = desk.rows(ended, wg)
    assert stored >= linkstates.WALK, "more links stored as closed than a pass looks at again"
    # the one pull request of all the links marked same was worked out in a batch of its own, the pairs in common ones
    largest = max(pool.found(linkstates._facts_sql()))
    print(f"the facts of the largest batch: {largest} links, {len(set(closed.roots.values()))} groups marked same")
    assert (largest > linkstates.PASS_BATCH) == (len(set(closed.roots.values())) == 1)
    rows = "SELECT count(*) FROM hub.pr_link_state WHERE wg_id = %s AND tag = ANY(%s)"
    assert desk.rows(rows, wg, closed.members) == [(len(closed.members),)]
    with hub.pool.connection() as connection:  # the test's own count of what the look would find without its limit
        eligible = len(connection.execute(linkstates._REOPENED, {"most": len(keys)}, prepare=False).fetchall())
    assert eligible > linkstates.WALK, "no more links opened again than a pass looks at"

    # a pass: the links that go on, and the look for the links opened again among the closed ones, whose pull request
    # the reader holds as open since before their end - so every one of them is found in every pass
    pool = Pool(hub.pool)
    changed = linkstates.LinkStates()(SimpleNamespace(pool=pool, clock=lambda: now, config=CONFIG))
    reopened = pool.of(linkstates._REOPENED)
    assert len(reopened) == 1
    assert pool.found(linkstates._REOPENED) == [linkstates.WALK]  # a full look, of more links than it takes
    measured(
        STATES, reopened[0], f"the look for {linkstates.WALK} of {eligible} links opened again, {stored} closed ones"
    )
    facts = pool.of(linkstates._facts_sql())
    assert facts
    measured(STATES, max(facts), f"the facts of a batch in a pass, the slowest of {len(facts)} statements")
    seconds, text = pool.slowest()
    measured(STATES, seconds, f"a pass, the slowest of {len(pool.taken)} statements: {text[:60]!r}")
    print(f"a pass changed {changed} rows; {desk.rows(ended, wg)[0][0]} links are stored as closed after it")
