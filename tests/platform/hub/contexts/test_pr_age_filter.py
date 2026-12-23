"""U-HUB-contexts (ADR-1516 section 11, contracts/changes/PULLS-AGE-FILTER.md): the query `age` (`24h`, `3d`, `7d`) of
`GET /v1/workgroups/{wg}/pr-links` keeps only the links whose pull request was opened before the hub's time minus the
bound - in the rows, `next_cursor`, every figure of `counts`, `stale_people` and `open_people` -, alone and together
with `person`, behind the feature `pulls_age_filter`. The age of a link is GitHub's time of opening of the pull request
its involvement rows name in the clear (`agent_hub.contexts.store.link_opened_sql`), else the link's own time."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from agent_hub import features
from agent_hub.features import Switches
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_person_filter import figures, pages
from tests.platform.hub.contexts.test_pr_stale_people import linked, owner, path
from tests.platform.hub.pulls.routes.support import Seed

AGE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULLS_AGE_FILTER})
"""A hub with every feature on but `pulls_age_filter`."""
HOUR = 3600.0
INVOLVED = "I" * 378 + "Q"
"""A sealed body of an involvement row of the contract's form."""


def read(checkpoints: Checkpoints, **query: str) -> tuple[int, dict[str, Any]]:
    return error(checkpoints.scene.reader.browser.get(path(checkpoints), params=query))


def named(checkpoints: Checkpoints, task: str, link: str, opened_hours: float) -> None:
    """The device's involvement row of the link that names its pull request in the clear (the core organization's
    `hub.core_pull_task` row under the involvement row's ID), a pull request GitHub opened `opened_hours` before."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    now = checkpoints.outbox.hub.clock()
    seed = Seed(checkpoints.outbox.hub.pool, str(scene.org), now)
    repo = seed.repo(f"example-org/repo-{opened_hours}", read_at=now, reconciled_at=now)
    seed.pull(repo, 1, created_at=now - timedelta(hours=opened_hours))
    row = seed.id()
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, %s, %s)",
        row,
        scene.wg,
        link,
        task,
        str(uuid4()),
        INVOLVED,
        now,
        now,
    )
    seed.insert(
        "core_pull_task",
        {
            "id": row,
            "org_id": seed.org,
            "repo_id": repo,
            "number": 1,
            "task_id": task,
            "operation_id": row,
            "role": "created",
            "source": "operation",
            "at": now,
        },
    )


def scene_of_ages(checkpoints: Checkpoints) -> dict[str, Any]:
    """Links of two persons: by the link's own time 1 hour, exactly 24 hours, 25 hours, exactly 72 hours, 80 hours and
    200 hours old; one linked 23 hours ago to a pull request GitHub opened 30 hours ago and one linked 30 hours ago to
    a pull request opened 2 hours ago (their pull requests' times decide); an ended one; the expected tags per age."""
    desk = checkpoints.outbox.desk
    (plain, session), (other_task, _) = (checkpoints.outbox.session() for _ in range(2))
    opener = owner(checkpoints, plain)
    reader, writer = str(checkpoints.scene.reader.id), str(checkpoints.scene.writer.id)
    other = reader if opener != reader else writer
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", other, other_task)
    tags = {
        "young": linked(checkpoints, plain, 1, age=1 * HOUR),
        "day": linked(checkpoints, plain, 2, age=24 * HOUR),
        "day+": linked(checkpoints, plain, 3, age=25 * HOUR),
        "three": linked(checkpoints, other_task, 4, age=72 * HOUR),
        "three+": linked(checkpoints, other_task, 5, age=80 * HOUR),
        "week+": linked(checkpoints, other_task, 6, age=200 * HOUR),
        "named old": linked(checkpoints, plain, 7, age=23 * HOUR),
        "named young": linked(checkpoints, plain, 8, age=30 * HOUR),
    }
    linked(checkpoints, plain, 9, age=300 * HOUR, session=session, outcome="merged")
    named(checkpoints, plain, tags["named old"], 30)
    named(checkpoints, plain, tags["named young"], 2)
    older = {
        "24h": {"day+", "three", "three+", "week+", "named old"},
        "3d": {"three+", "week+"},
        "7d": {"week+"},
    }
    return {"tags": tags, "older": older, "opener": opener, "other": other}


def test_the_open_list_follows_each_age_alone_and_with_a_person(checkpoints: Checkpoints) -> None:
    """The first page with an age holds exactly the rows of the whole list whose pull request is older, in its order,
    with every figure counted from them and `open_people` and `stale_people` of them; one row a page gives the same
    rows; with a person, the person's rows of them. The time of the pull request a link names decides over the link's
    own time, and exactly the bound is not older."""
    world = scene_of_ages(checkpoints)
    status, whole = read(checkpoints, state="open", limit="200")
    assert status == 200
    rows = whole["items"]
    by_tag = {row["tag"]: row for row in rows}
    assert set(by_tag) == set(world["tags"].values())
    for choice, names in world["older"].items():
        wanted = [row for row in rows if row["tag"] in {world["tags"][name] for name in names}]
        status, first = read(checkpoints, state="open", age=choice)
        assert status == 200
        assert first["items"] == wanted, choice
        assert first["counts"] == figures(wanted)
        per_person = Counter(row["person_id"] for row in wanted)
        assert first["open_people"] == [
            {"person_id": person, "count": count}
            for person, count in sorted(per_person.items(), key=lambda item: (-item[1], item[0]))
        ]
        assert sum(item["count"] for item in first["stale_people"]) == first["counts"]["stale"]
        assert [row["tag"] for row in pages(checkpoints, state="open", age=choice)] == [row["tag"] for row in wanted]
        for person in (world["opener"], world["other"]):
            own = [row for row in wanted if row["person_id"] == person]
            status, mine = read(checkpoints, state="open", age=choice, person=person)
            assert (status, mine["items"], mine["counts"]) == (200, own, figures(own)), (choice, person)
    # the three ages differ, so a read that ignored the age would show
    assert len({len(names) for names in world["older"].values()}) == 3


def test_the_obligations_take_the_age_and_other_lists_refuse_it(checkpoints: Checkpoints) -> None:
    world = scene_of_ages(checkpoints)
    found = read(checkpoints, state="obligation", age="7d")[1]
    assert (found["items"], "counts" in found) == ([], False)
    task = checkpoints.outbox.desk.rows("SELECT task_id::text FROM hub.pr_link LIMIT 1")[0][0]
    reader = checkpoints.scene.reader.browser
    for query in ({"task": task}, {}, {"task": task, "state": "open"}):
        refused = reader.get(path(checkpoints), params={**query, "age": "24h"}, extensions=NOT_CONTRACT)
        assert error(refused) == (400, {"error": "request_invalid"}), query
    assert world["older"]


def test_a_malformed_age_is_refused(checkpoints: Checkpoints) -> None:
    reader = checkpoints.scene.reader.browser
    for value in ("stale", "", "1d", "24H"):
        status, answer = error(
            reader.get(path(checkpoints), params={"state": "open", "age": value}, extensions=NOT_CONTRACT)
        )
        assert (status, answer) == (400, {"error": "request_invalid", "detail": {"pointers": ["/age"]}}), value


@pytest.mark.parametrize("switches", [AGE_OFF], ids=["age-off"])
def test_with_the_switch_off_age_is_no_parameter(checkpoints: Checkpoints) -> None:
    scene_of_ages(checkpoints)
    status, answer = read(checkpoints, state="open", age="24h")
    assert (status, answer) == (400, {"error": "request_invalid"})
    status, whole = read(checkpoints, state="open")
    assert status == 200
    assert whole["counts"] == figures(whole["items"])
