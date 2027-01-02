"""The read of the auto-merge of links (`agent_hub.automerge.store.links`) for ONE pull request of `GROUP` links marked
same that all have a name of their own, at the volume of `test_pr_link_pull_timing.seed`, with the seed's repositories
as core ones of which every second one was taken off the organization's list. In the distribution `tied` every link has
a watch row of its group's root's pull request that `hub.core_pull_task` ties to its task; in `named` no record of the
hub ties a link; in `one name` every link has the name of the root, in a repository off the list. What holds for the
pull request is asked once for it and not once for each of its links: asked per link, a call took 1.0 s (`tied`) and
4.5 to 5.0 s (`one name`), which a measuring run fails for (a statement of the hub over the maximum). An `off` of one
link is shown by every link of the pull request (`OFF_SHOWN`).

The slowest call is the row `WORK automerge.links_one_group` of the response times (`tests/platform/hub/measured.py`),
which alone judges it. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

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


OFF_SHOWN = {"named": 1, "tied": GROUP, "one name": GROUP}
"""The links that show the `off` of one link of the group: the link alone where every link names a pull request of its
own, and every link of the pull request where the ties or the one name say which pull request they all are."""


@pytest.mark.timing
def test_the_read_of_one_pull_request_of_200_named_links_is_measured(
    checkpoints: Checkpoints, group: list[str], request: pytest.FixtureRequest
) -> None:
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    keys = [(str(scene.wg), 1, tag) for tag in group]
    which = request.node.callspec.params["group"]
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
        assert sorted(found) == sorted(keys)
        shown.append(sum(link.setting == store.OFF for link in found.values()))
        assert found[(str(scene.wg), 1, tag)].setting == store.OFF
    assert shown == [OFF_SHOWN[which]] * 2
