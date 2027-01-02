"""The settling of the link job (`agent_hub.pulls.linked.settle`, `_SETTLE`) with a backlog far above `SETTLE_MAX`, at
the volume of `test_pr_link_pull_timing.seed`: `REOPENED` of the seed's ended links are open again, so more than ten
times `SETTLE_MAX` links of closed tasks that no open task watches name a pull request read as merged. The first `WRONG`
of them in key order are each marked same with a link that names another pull request - a name that is not its group's
settles nothing, so these links stay in the backlog for ever -, and the next `GROUP` are one pull request with one name.

A pass judges no more groups than it needs for its `SETTLE_MAX` links: it settles exactly the first `SETTLE_MAX` links
in key order whose name is their group's, pass after pass, and the links with a wrong name keep none behind them from
settling. The slowest transaction is the row `WORK pulls.linked_settle_backlog` of the response times
(`tests/platform/hub/measured.py`), which alone judges it. Marked `timing`: it runs only in a measuring run
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from dataclasses import dataclass

import pytest

from agent_hub.db.pool import transaction
from agent_hub.pulls import linked
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_link_pull_timing import OPEN, SEEDED, SLOWEST, seed
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

WORK = "pulls.linked_settle_backlog"
REOPENED = 4000
"""The seed's ended links that are open again."""
WRONG = 250
"""The first links of the backlog in key order, each with a name that is not its group's: more than a pass settles."""
GROUP = 300
"""The links after them that are one pull request with one name: more than a pass settles, too."""
PASSES = 5
OPEN_AGAIN = (
    "UPDATE hub.pr_link l SET outcome = NULL, outcome_at = NULL, outcome_seen_at = NULL FROM hub.pr_link_pull p"
    " WHERE p.wg_id = l.wg_id AND p.epoch = l.epoch AND p.tag = l.tag AND l.wg_id = %s AND p.number BETWEEN %s AND %s"
)
READ_MERGED = (
    "UPDATE hub.pr_link_pull SET state = 'merged', github_at = %s, read_at = %s WHERE wg_id = %s AND number <= %s"
)
BACKLOG = (
    "SELECT l.tag FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id WHERE l.wg_id = %s AND t.state = 'closed'"
    " AND l.outcome IS NULL AND NOT EXISTS (SELECT 1 FROM hub.pr_involvement i JOIN hub.task o ON o.id = i.task_id"
    " WHERE i.wg_id = l.wg_id AND i.epoch = l.epoch AND i.tag = l.tag AND o.state <> 'closed')"
    ' ORDER BY l.tag COLLATE "C"'
)
"""The links the job settles, in key order: open, of a closed task, watched by no open task."""
ENDED = 'SELECT tag FROM hub.pr_link WHERE wg_id = %s AND outcome IS NOT NULL ORDER BY tag COLLATE "C" LIMIT %s'
MARKED = (
    "UPDATE hub.pr_link l SET same_epoch = 1, same_tag = r.root FROM unnest(%s::text[], %s::text[]) r(link, root)"
    " WHERE l.wg_id = %s AND l.tag = r.link"
)
"""Each link marked same with its root."""
ONE_NAME = "UPDATE hub.pr_link_pull SET repo = 'example-org/repo-1', number = 900001 WHERE wg_id = %s AND tag = ANY(%s)"
WATCHED = "SELECT tag, state FROM hub.pr_link_watch WHERE wg_id = %s"


@dataclass(frozen=True)
class Backlog:
    """The tags of the links with a wrong name and, in key order, of the links a pass may settle."""

    wrong: list[str]
    settling: list[str]


@pytest.fixture
def backlog(checkpoints: Checkpoints, migrated_db: HubDatabase) -> Backlog:
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    scene, desk, now = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    with statement_budget.fixture_setup("backlog"):
        seed(checkpoints, task)
        desk.execute(OPEN_AGAIN, scene.wg, OPEN + 1, OPEN + REOPENED)
        desk.execute(READ_MERGED, now, now, scene.wg, OPEN + REOPENED)
        links = [str(row[0]) for row in desk.rows(BACKLOG, scene.wg)]
        wrong, group = links[:WRONG], links[WRONG : WRONG + GROUP]
        ended = [str(row[0]) for row in desk.rows(ENDED, scene.wg, WRONG)]
        desk.execute(MARKED, wrong, ended, scene.wg)
        desk.execute(MARKED, group[1:], [group[0]] * (GROUP - 1), scene.wg)
        desk.execute(ONE_NAME, scene.wg, group)
        for table in ("hub.pr_link", "hub.pr_link_pull"):
            desk.execute(f"ANALYZE {table}")
    assert len(links) > 10 * linked.SETTLE_MAX
    assert (len(ended), len(group)) == (WRONG, GROUP)
    quiet(migrated_db, *SEEDED)
    return Backlog(wrong, links[WRONG:])


@pytest.mark.timing
def test_a_pass_over_a_backlog_settles_the_first_links_with_their_groups_name(
    checkpoints: Checkpoints, backlog: Backlog
) -> None:
    hub, desk, wg = checkpoints.outbox.hub, checkpoints.outbox.desk, checkpoints.scene.wg
    most = linked.SETTLE_MAX
    for number in range(PASSES):
        with SLOWEST.during():
            began = time.perf_counter()
            with transaction(hub.pool) as connection:
                found = linked.settle(connection, hub.clock())
            took = time.perf_counter() - began
        measured(WORK, took, f"settling {most} links of a backlog of {len(backlog.settling)} and {WRONG} wrong names")
        print(f"pass {number + 1}: {took * 1000:.1f} ms, slowest statement {SLOWEST.taken()}")
        # exactly the next links in key order whose name is their group's, each as merged
        assert (
            sorted(tag for _wg, _epoch, tag, _state in found) == backlog.settling[number * most : (number + 1) * most]
        )
        assert {state for _wg, _epoch, _tag, state in found} == {"merged"}
    # nothing else was written: no link with a wrong name, and no link beyond the passes
    assert sorted((str(tag), str(state)) for tag, state in desk.rows(WATCHED, wg)) == [
        (tag, "merged") for tag in backlog.settling[: PASSES * most]
    ]
