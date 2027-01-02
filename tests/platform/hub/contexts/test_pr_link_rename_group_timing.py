"""A member's rename of `NAMES_MAX` links of ONE pull request of `GROUP` links marked same, at the volume of
`test_pr_link_pull_timing.seed`: every link of the group has the name of the group's root, read as merged, and a watch
row that keeps that end; `TIED` of the links that are not renamed are tied to the pull request by the hub's own records
(`hub.core_pull_task`). The rename takes the end back from every other link of the group without a tie
(`linked._TAKEN_BACK`), so it looks at every link of the group.

The slowest transaction is the row `WORK pulls.linked_rename_group` of the response times
(`tests/platform/hub/measured.py`), which alone judges it. Marked `timing`: it runs only in a measuring run
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import itertools
import time
from collections import Counter
from dataclasses import dataclass
from uuid import UUID

import pytest

from agent_hub.db.pool import transaction
from agent_hub.pulls import linked
from agent_hub.sessions.effects import Effects
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_link_pull_timing import REPOS, SEEDED, SLOWEST, seed
from tests.platform.hub.contexts.test_pr_link_tied_timing import (
    CORE_REPOS,
    ENDED_AGAIN,
    KEPT,
    OLD_NAMES,
    READ_MERGED,
    TASKS_TIED,
    WATCHED,
)
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

GROUP = 400
"""The links of the one pull request."""
TIED = 100
"""The links of the group, none of them renamed, that the hub's own records tie to the pull request."""
WORK = "pulls.linked_rename_group"
ROUNDS = 5
ONLINE_SECONDS = 90
ONE_GROUP = (
    'WITH u AS (SELECT l.tag, row_number() OVER (ORDER BY l.tag COLLATE "C") AS n FROM hub.pr_link l'
    " WHERE l.wg_id = %s AND l.outcome IS NULL)"
    " UPDATE hub.pr_link l SET same_epoch = 1, same_tag = (SELECT tag FROM u WHERE n = 1) FROM u"
    " WHERE l.wg_id = %s AND l.tag = u.tag AND u.n BETWEEN 2 AND %s"
)
"""`GROUP` open links as one pull request: the first is the root, the others are marked same with it."""
MARKED = 'SELECT tag FROM hub.pr_link WHERE wg_id = %s AND same_tag IS NOT NULL ORDER BY tag COLLATE "C"'
STATES = "SELECT tag, state FROM hub.pr_link_watch WHERE wg_id = %s AND tag = ANY(%s)"


@dataclass(frozen=True)
class Group:
    """The one pull request: the tags of all its links, of those a member renames and of those with a tie."""

    links: list[str]
    renamed: list[str]
    tied: list[str]


@pytest.fixture
def group(checkpoints: Checkpoints, migrated_db: HubDatabase) -> Group:
    """The seed, its repositories as core ones, `GROUP` open links as one pull request, each with the root's name read
    as merged and a watch row with that end, `TIED` of them tied to it."""
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    scene, desk, now = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    with statement_budget.fixture_setup("group"):
        seed(checkpoints, task)
        desk.execute(ONE_GROUP, scene.wg, scene.wg, GROUP)
        marked = [str(row[0]) for row in desk.rows(MARKED, scene.wg)]
        [(root,)] = desk.rows("SELECT DISTINCT same_tag FROM hub.pr_link WHERE wg_id = %s AND same_tag <> ''", scene.wg)
        links = [str(root), *marked]
        renamed, tied = marked[: linked.NAMES_MAX], marked[-TIED:]
        desk.execute(CORE_REPOS, scene.org, now, REPOS - 1)
        desk.execute(OLD_NAMES, scene.wg, marked)
        desk.execute(READ_MERGED, now, now, scene.wg, links)
        desk.execute(WATCHED, now, now, scene.wg)
        untied = [str(row[0]) for row in desk.rows("SELECT tag FROM hub.pr_link WHERE wg_id = %s", scene.wg)]
        desk.execute(TASKS_TIED, scene.org, now, scene.wg, sorted(set(untied) - set(tied)))
        desk.execute(
            "UPDATE hub.pr_link_pull SET source = 'member', named_by = %s WHERE wg_id = %s AND tag = ANY(%s)",
            scene.writer.id,
            scene.wg,
            renamed,
        )
    assert (len(links), len(renamed), len(tied)) == (GROUP, linked.NAMES_MAX, TIED)
    quiet(migrated_db, *SEEDED, *KEPT)
    return Group(links, renamed, tied)


@pytest.mark.timing
def test_a_rename_in_one_pull_request_of_400_links_takes_every_untied_end_back(
    checkpoints: Checkpoints, group: Group
) -> None:
    """Each rename of `NAMES_MAX` links takes the end of the old name back from every link of the group but the tied
    ones, which keep it; the transaction is measured from its begin to the end of its commit."""
    hub, desk, scene = checkpoints.outbox.hub, checkpoints.outbox.desk, checkpoints.scene
    wg = scene.wg
    names = desk.rows("SELECT tag, repo FROM hub.pr_link_pull WHERE wg_id = %s AND tag = ANY(%s)", wg, group.renamed)
    repos = {str(tag): str(repo) for tag, repo in names}
    numbers = itertools.count(100_000)
    for _ in range(ROUNDS):
        desk.execute(OLD_NAMES, wg, group.renamed)
        desk.execute(ENDED_AGAIN, wg, group.links)
        items = [linked.Naming(1, tag, repos[tag], next(numbers)) for tag in group.renamed]
        with SLOWEST.during():
            began = time.perf_counter()
            with transaction(hub.pool) as connection:
                found = linked.named_by_member(
                    connection,
                    UUID(scene.writer.id),
                    UUID(wg),
                    items,
                    now=hub.clock(),
                    effects=Effects(),
                    online_seconds=ONLINE_SECONDS,
                )
            took = time.perf_counter() - began
        measured(WORK, took, f"a member's rename of {len(items)} links of one pull request of {GROUP} links")
        print(f"slowest statement {SLOWEST.taken()}")
        assert found["named"] == len(group.renamed)
        states = {str(tag): str(state) for tag, state in desk.rows(STATES, wg, group.links)}
        assert Counter(states.values()) == {"checking": GROUP - TIED, "merged": TIED}
        assert {tag for tag, state in states.items() if state == "merged"} == set(group.tied)
