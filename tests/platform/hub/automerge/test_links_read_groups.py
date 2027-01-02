"""The two forms of what the read of the auto-merge asks of a link's group give the same rows: the one asked of each
link by itself (`merging.requests.NAMED_PULL`, `GROUP_TIE` and `LINKS_OFF` in `automerge.store.PULL_OFF`) and the one
worked out once for all the links of a statement (`merging.requests.read_groups` with `READ_NAMED_PULL`,
`READ_GROUP_TIE` and `READ_LINKS_OFF`, as `automerge.store._LINKS` has it). The rule exists twice, so this test holds
the two together: the same links are read with either form, and every link has the same pull request by a name, the
same pull request by the ties of its group and the same answer whether an `off` holds it.

At the volume of `test_pr_link_pull_timing.seed` with the groups of `test_pr_link_tied_timing.tie`, in both of its
distributions (200 pairs, one pull request of 201 links), through four states one after the other (`STATES`)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.automerge import store
from agent_hub.merging import requests as merge_requests
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_link_pull_timing import seed
from tests.platform.hub.contexts.test_pr_link_tied_timing import DISTRIBUTIONS, Tied, tie

STATES = ("as seeded", "own and contradicting names", "no names", "watch rows moved")
"""`as seeded`: the links marked same have no name, their roots have one, every repository is listed; `own and
contradicting names`: every link marked same has a name of its own, every second one that of its root and the others
another one, and every second repository is off the organization's list; `no names`: neither the links marked same nor
their roots have a name, and every repository is off the list; `watch rows moved`: the watch row of every second link
marked same names another number, which no record of the hub ties to its task."""
OTHERS = 150
"""The links asked for beside the links marked same and their roots."""
ASKED = "l.wg_id = %(wg)s AND l.tag = ANY(%(tags)s)"
PULL = "ARRAY(SELECT (x.org_id, x.repo, x.number)::text FROM {pull} x ORDER BY 1)"


def read(named_pull: str, group_tie: str, pull_off: str, start: str = "") -> str:
    """The statement that reads, for every link asked for, the pull request it says by a name, the one the ties of its
    group say and whether an `off` holds it, with the given form of each."""
    return (
        f"{start} SELECT l.tag, "
        + PULL.replace("{pull}", named_pull.format(link="l"))
        + ", "
        + PULL.replace("{pull}", group_tie.format(link="l"))
        + ", "
        + pull_off.format(link="l")
        + f' FROM hub.pr_link l WHERE {ASKED} ORDER BY l.tag COLLATE "C"'
    )


PER_LINK = read(merge_requests.NAMED_PULL, merge_requests.GROUP_TIE, store.PULL_OFF)
AT_ONCE = read(
    merge_requests.READ_NAMED_PULL,
    merge_requests.READ_GROUP_TIE,
    store._pull_off(merge_requests.READ_GROUP_TIE, merge_requests.READ_NAMED_PULL, merge_requests.READ_LINKS_OFF),
    merge_requests.read_groups(ASKED),
)

OTHER_LINKS = (
    'SELECT tag FROM (SELECT l.tag, row_number() OVER (ORDER BY l.tag COLLATE "C") AS n FROM hub.pr_link l'
    " WHERE l.wg_id = %s AND l.tag <> ALL(%s::text[])) o WHERE n %% 40 = 0 ORDER BY tag LIMIT %s"
)
SET_OFF = (
    "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
    " SELECT wg_id, epoch, tag, 'off', '{}', %s, now() FROM hub.pr_link WHERE wg_id = %s AND tag = ANY(%s)"
)
"""A setting row `off` of the given links."""
OWN_NAMES = (
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at, state, github_at,"
    " read_at, tried_at) SELECT l.wg_id, l.epoch, l.tag, r.org_id,"
    " CASE WHEN ascii(substr(l.tag, 2, 1)) %% 2 = 0 THEN r.repo ELSE 'example-org/repo-' || ((r.number + 1) %% 20) END,"
    " CASE WHEN ascii(substr(l.tag, 2, 1)) %% 2 = 0 THEN r.number ELSE r.number + 50000 END, 'device', now(), 'open',"
    " now(), now(), now() FROM hub.pr_link l JOIN hub.pr_link_pull r ON r.wg_id = l.wg_id AND r.epoch = l.same_epoch"
    " AND r.tag = l.same_tag WHERE l.wg_id = %s AND l.tag = ANY(%s)"
)
"""A name of its own for every link marked same: about every second one that of its root, the others another one."""
HALF_UNLISTED = "UPDATE hub.core_repo SET unlisted_at = now() WHERE org_id = %s AND github_id %% 2 = 1"
ALL_UNLISTED = "UPDATE hub.core_repo SET unlisted_at = now() WHERE org_id = %s AND unlisted_at IS NULL"
NO_NAMES = "DELETE FROM hub.pr_link_pull WHERE wg_id = %s AND tag = ANY(%s)"
MOVED = (
    "UPDATE hub.pr_link_watch SET number = number + 70000 WHERE wg_id = %s AND tag = ANY(%s)"
    " AND ascii(substr(tag, 3, 1)) %% 2 = 0"
)
"""The watch row of about every second of the given links names another number."""


@pytest.fixture(params=DISTRIBUTIONS)
def tied(checkpoints: Checkpoints, migrated_db: HubDatabase, request: pytest.FixtureRequest) -> Tied:
    """The seed, tied (`tie`) in each distribution."""
    task = checkpoints.outbox.session()[0]  # requests: never inside the marker of fixture setup
    with statement_budget.fixture_setup("tied"):
        seed(checkpoints, task)
        found = tie(checkpoints, migrated_db, str(request.param))
    return found


def test_the_read_of_many_links_gives_what_the_read_of_each_link_gives(
    checkpoints: Checkpoints, tied: Tied, migrated_db: HubDatabase
) -> None:
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    wg, org = scene.wg, scene.org
    roots = sorted(set(tied.roots.values()))
    marked = [*tied.members, *roots]
    others = [str(row[0]) for row in desk.rows(OTHER_LINKS, wg, marked, OTHERS)]
    assert len(others) == OTHERS
    tags = sorted({*marked, *others})
    seen: dict[str, tuple[int, int, int]] = {}

    def change(statement: str, *values: Any) -> None:
        with migrated_db.admin() as admin:
            admin.execute(statement, values)

    def same_rows(state: str) -> None:
        with migrated_db.admin() as admin:
            admin.execute("SET jit = off")
            asked = {"wg": wg, "tags": tags}
            each = admin.execute(PER_LINK, asked).fetchall()
            at_once = admin.execute(AT_ONCE, asked).fetchall()
        assert [row[0] for row in each] == tags, state
        differing = [(one, other) for one, other in zip(each, at_once, strict=True) if one != other]
        assert not differing, f"{state}: {len(differing)} links differ, the first {differing[0]}"
        seen[state] = (
            sum(bool(row[1]) for row in each),
            sum(bool(row[2]) for row in each),
            sum(row[3] for row in each),
        )
        print(f"{state}: {len(each)} links, by a name {seen[state][0]}, by ties {seen[state][1]}, off {seen[state][2]}")

    # every fifth link asked for is set `off`: links marked same, roots and others
    change(SET_OFF, scene.writer.id, wg, tags[::5])
    same_rows(STATES[0])
    change(OWN_NAMES, wg, tied.members)
    change(HALF_UNLISTED, org)
    same_rows(STATES[1])
    change(NO_NAMES, wg, marked)
    change(ALL_UNLISTED, org)
    same_rows(STATES[2])
    change(MOVED, wg, tied.members)
    same_rows(STATES[3])

    # the states are not empty ones: links say a pull request by a name, groups without a name say one by their ties,
    # and an `off` holds pull requests in every state
    assert seen[STATES[0]][0]
    assert seen[STATES[1]][0]
    assert seen[STATES[2]][1]
    assert all(off for _named, _tied, off in seen.values())
