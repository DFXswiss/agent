"""The read of the auto-merge of links (`agent_hub.automerge.store.links`) for ONE pull request of `GROUP` links marked
same that all have a name of their own, at the volume of `test_pr_link_pull_timing.seed`, with the seed's repositories
as core ones of which every second one was taken off the organization's list. In the distribution `tied` every link has
a watch row of its group's root's pull request that `hub.core_pull_task` ties to its task; in `named` no record of the
hub ties a link.

The slowest call is the row `WORK automerge.links_one_group` of the response times (`tests/platform/hub/measured.py`),
which alone judges it. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import pytest

from agent_hub.automerge import store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_link_pull_timing import REPOS, SEEDED, seed
from tests.platform.hub.contexts.test_pr_link_tied_timing import CORE_REPOS, KEPT, TASKS_TIED, WATCHED
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

GROUP = 200
"""The links of the one pull request."""
WORK = "automerge.links_one_group"
ROUNDS = 5
DISTRIBUTIONS = ("named", "tied", "one name")
"""`named`: every link names a pull request of its own; `tied`: the same, and the hub's records tie every link to the
pull request of the root; `one name`: every link has the name of the root, as `linked.spread` gives it, in a
repository off the list."""
ONE_NAME = (
    "UPDATE hub.pr_link_pull p SET repo = r.repo, number = r.number FROM hub.pr_link l"
    " JOIN hub.pr_link_pull r ON r.wg_id = l.wg_id AND r.epoch = l.same_epoch AND r.tag = l.same_tag"
    " WHERE p.wg_id = l.wg_id AND p.epoch = l.epoch AND p.tag = l.tag AND l.wg_id = %s AND l.tag = ANY(%s)"
)
"""The name of the group's root on every link marked same with it."""
ROOT_UNLISTED = (
    "UPDATE hub.core_repo c SET unlisted_at = %s FROM hub.pr_link_pull p WHERE c.org_id = %s AND c.full_name = p.repo"
    " AND p.wg_id = %s AND p.tag = ANY(%s)"
)
"""The repository of the group's one name is off the list."""
SETTINGS = (
    "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
    " SELECT wg_id, epoch, tag, 'inherit', '{}', %s, now() FROM hub.pr_link WHERE wg_id = %s AND tag = ANY(%s)"
)
"""A setting row of the first and the last link of the group, which the test sets `off` one after the other."""
SET = "UPDATE hub.pr_link_auto_merge SET setting = %s WHERE wg_id = %s AND tag = %s"
ONE_GROUP = (
    'WITH u AS (SELECT l.tag, row_number() OVER (ORDER BY l.tag COLLATE "C") AS n FROM hub.pr_link l'
    " WHERE l.wg_id = %s AND l.outcome IS NULL)"
    " UPDATE hub.pr_link l SET same_epoch = 1, same_tag = (SELECT tag FROM u WHERE n = 1) FROM u"
    " WHERE l.wg_id = %s AND l.tag = u.tag AND u.n BETWEEN 2 AND %s"
)
"""`GROUP` open links as one pull request: the first is the root, the others are marked same with it."""
MEMBERS = (
    "SELECT tag FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL AND (same_tag IS NOT NULL OR tag IN"
    " (SELECT same_tag FROM hub.pr_link WHERE wg_id = %s AND same_tag IS NOT NULL)) ORDER BY tag"
)
UNLISTED = "UPDATE hub.core_repo SET unlisted_at = %s WHERE org_id = %s AND github_id %% 2 = 1"
"""Every second repository is taken off the organization's list."""


@pytest.fixture(params=DISTRIBUTIONS)
def group(request: pytest.FixtureRequest, checkpoints: Checkpoints, migrated_db: HubDatabase) -> list[str]:
    """The seed, its repositories as core ones, every second one unlisted, and `GROUP` open links with their own names
    as one pull request; in `tied` with the watch rows and task links of `test_pr_link_tied_timing`. Their tags."""
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    scene, desk, now = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    with statement_budget.fixture_setup("group"):
        seed(checkpoints, task)
        desk.execute(ONE_GROUP, scene.wg, scene.wg, GROUP)
        desk.execute(CORE_REPOS, scene.org, now, REPOS - 1)
        if request.param == "tied":
            desk.execute(WATCHED, now, now, scene.wg)
            desk.execute(TASKS_TIED, scene.org, now, scene.wg, [])
        desk.execute(UNLISTED, now, scene.org)
        tags = [str(row[0]) for row in desk.rows(MEMBERS, scene.wg, scene.wg)]
        if request.param == "one name":
            desk.execute(ONE_NAME, scene.wg, tags)
            desk.execute(ROOT_UNLISTED, now, scene.org, scene.wg, tags)
        desk.execute(SETTINGS, scene.writer.id, scene.wg, [tags[0], tags[-1]])
    assert len(tags) == GROUP
    quiet(migrated_db, *SEEDED, *KEPT)
    return tags


def plan(database: HubDatabase, named: dict[str, Any]) -> None:
    """The dearest nodes of the plan of `_LINKS`, printed (only with `LINKS_PLAN` set: the look for a cause)."""
    with database.admin() as admin:
        admin.execute("SET jit = off")
        [(found,)] = admin.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + store._LINKS, named).fetchall()
    tree = found if isinstance(found, list) else json.loads(found)
    nodes: list[tuple[float, str]] = []

    def walk(node: dict[str, Any], depth: int) -> None:
        total = float(node.get("Actual Total Time", 0.0)) * float(node.get("Actual Loops", 0))
        where = node.get("Index Name") or node.get("Relation Name") or node.get("Alias") or ""
        name = node.get("Subplan Name") or node.get("Parent Relationship") or ""
        text = f"{node['Node Type']} {where} [{name}] alias={node.get('Alias', '')} loops={node.get('Actual Loops')}"
        nodes.append((total, f"{depth:>2} {text} rows={node.get('Actual Rows')}"))
        for child in node.get("Plans", []):
            walk(child, depth + 1)

    walk(tree[0]["Plan"], 0)
    print(f"plan: {tree[0]['Execution Time']:.1f} ms, planning {tree[0]['Planning Time']:.1f} ms")
    for total, text in sorted(nodes, reverse=True)[:40]:
        print(f"  {total:9.1f} ms {text}")


@pytest.mark.timing
def test_the_read_of_one_pull_request_of_200_named_links_is_measured(
    checkpoints: Checkpoints, group: list[str], migrated_db: HubDatabase, request: pytest.FixtureRequest
) -> None:
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    keys = [(str(scene.wg), 1, tag) for tag in group]
    which = request.node.callspec.params["group"]
    if os.environ.get("LINKS_PLAN"):
        named = {"mode": store.MODE, "wgs": [scene.wg] * GROUP, "epochs": [1] * GROUP, "tags": group}
        plan(migrated_db, named)
    found: dict[Any, Any] = {}
    for _ in range(ROUNDS):
        with hub.pool.connection() as connection:
            began = time.perf_counter()
            found = store.links(connection, keys)
            took = time.perf_counter() - began
        measured(WORK, took, f"the links of one pull request of {GROUP} named links, {which}")
        print(f"{which}: {took * 1000:.1f} ms")
    assert sorted(found) == sorted(keys)
    assert {link.setting for link in found.values()} == {store.INHERIT}

    # an `off` of one link of the pull request: which links show it
    desk = checkpoints.outbox.desk
    shown: list[int] = []
    for tag in (group[0], group[-1]):
        desk.execute(SET, "off", scene.wg, tag)
        with hub.pool.connection() as connection:
            began = time.perf_counter()
            found = store.links(connection, keys)
            took = time.perf_counter() - began
        measured(WORK, took, f"the same with one link set off, {which}")
        desk.execute(SET, "inherit", scene.wg, tag)
        shown.append(sum(link.setting == store.OFF for link in found.values()))
    print(f"{which}: off shown by {shown} links")
