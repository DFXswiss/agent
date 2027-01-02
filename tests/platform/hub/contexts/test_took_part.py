"""U-HUB-contexts (LISTS-TOOK-PART): one page of the tasks that took part in a pull request - the newest first, a task
under several key epochs once, the total whatever the page, the bounds of its rows and sessions, and the answer without
the parameters as before."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from itertools import product
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.contexts import same, took_part
from agent_hub.crypto.encoding import format_time
from agent_hub.events import paging
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import (  # the fixtures by name, as pytest finds them here
    EMPTY,
    TAG,
    done,
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
    path,
    sealed,
)
from tests.platform.hub.contexts.test_pr_who import BODY, ROUTE, at
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id


def rows_of(
    ops: Ops,  # noqa: F811
    task: str,
    session: str,
    *,
    minutes: list[int],
    role: str = "pushed",
    epoch: int = 1,
) -> None:
    """Involvement rows of a task as the device's registration stores them, `minutes` after the hub's present."""
    now = ops.hub.clock()
    for minute in minutes:
        ops.desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            new_id(),
            ops.scene.wg,
            epoch,
            TAG,
            task,
            session,
            role,
            BODY,
            now + timedelta(minutes=minute),
            now,
        )


def get(ops: Ops, **query: str) -> dict[str, Any]:  # noqa: F811
    status, answer = error(ops.scene.reader.browser.get(path(ops), params=query))
    assert status == 200, answer
    return dict(answer)


def across(ops: Ops, *places: str, **query: str) -> dict[str, Any]:  # noqa: F811
    params = [("at", place) for place in places] + list(query.items())
    status, answer = error(ops.scene.reader.browser.get(ROUTE, params=params))
    assert status == 200, answer
    return dict(answer)


def name(ops: Ops, *epochs: int) -> None:  # noqa: F811
    """A device named the tags of these epochs as one pull request (`aliases`)."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        same.record(connection, UUID(ops.scene.wg), [(epoch, TAG) for epoch in epochs])


def listed(answer: dict[str, Any]) -> list[str]:
    return [item["task_id"] for item in answer["tasks"]]


def test_the_pages_hold_every_task_once_the_newest_first(ops: Ops) -> None:  # noqa: F811
    tasks = [ops.session() for _ in range(5)]
    for index, (task, session) in enumerate(tasks):
        # the first rows lie the other way round: only the last time a task took part decides its place
        rows_of(ops, task, session, minutes=[10 - index, 20 + index])
    newest_first = [task for task, _session in reversed(tasks)]
    seen: list[str] = []
    before: dict[str, str] = {}
    for size in (2, 2, 1):
        page = get(ops, limit="2", **before)
        assert (page["total"], len(page["tasks"])) == (5, size)
        assert {row["task_id"] for row in page["involved"]} == set(listed(page))
        assert [row["at"] for row in page["involved"]] == sorted(row["at"] for row in page["involved"])
        seen += listed(page)
        before = {"before": page["next_before"]} if page["next_before"] else {}
    assert (seen, before) == (newest_first, {})
    assert listed(get(ops, limit="20")) == newest_first
    assert len(get(ops, before=get(ops, limit="1")["next_before"])["tasks"]) == 4


@pytest.mark.parametrize("named", [True, False])
def test_the_other_order_is_that_of_the_whole_list_the_other_way_round(ops: Ops, *, named: bool) -> None:  # noqa: F811
    """LISTS-TOOK-PART-SORT: the pages of `sort=oldest` together are those of the order without it, turned round."""
    tasks = [ops.session() for _ in range(5)]
    for index, (task, session) in enumerate(tasks):
        # two of them took part last at the same time: the ID decides there in both orders
        rows_of(ops, task, session, minutes=[max(index, 1)], epoch=1 + index % 2)
    if named:
        name(ops, 1, 2)
    total = len(tasks) if named else None
    asked = (at(ops.scene.wg), at(ops.scene.wg, epoch=2))
    newest = listed(across(ops, *asked, limit="20"))
    assert listed(across(ops, *asked, limit="20", sort="newest")) == newest
    seen: list[str] = []
    before: dict[str, str] = {}
    for size in (2, 2, 1):
        page = across(ops, *asked, limit="2", sort="oldest", **before)
        assert (page["total"], len(page["tasks"])) == (total, size)
        seen += listed(page)
        before = {"before": page["next_before"]} if page["next_before"] else {}
    assert (seen, before) == (newest[::-1], {})
    # the parameter alone asks for a page of ten
    alone = across(ops, *asked, sort="oldest")
    assert (listed(alone), alone["total"]) == (seen, total)
    # one that takes part again between two pages stands at the end now, and none of the others is missed
    page = across(ops, *asked, limit="2", sort="oldest")
    again, session = next(item for item in tasks if item[0] == seen[0])
    rows_of(ops, again, session, minutes=[30])
    rest = across(ops, *asked, limit="20", sort="oldest", before=page["next_before"])
    assert listed(rest) == [*seen[2:], again]


def test_without_the_parameters_the_answer_is_the_one_of_before(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    rows_of(ops, task, session, minutes=[1])
    assert set(get(ops)) == set(EMPTY)
    assert set(across(ops, at(ops.scene.wg))) == {"places", "tasks", "unread"}


def test_a_pull_request_nothing_names_has_an_empty_page(ops: Ops) -> None:  # noqa: F811
    assert get(ops, limit="10") == {**EMPTY, "next_before": None, "total": 0, "first_review_at": None}
    assert across(ops, at(ops.scene.wg), limit="10") == {
        "places": [],
        "tasks": [],
        "unread": [],
        "next_before": None,
        "total": 0,
        "first_review_at": None,
    }


@pytest.mark.parametrize("named", [True, False])
def test_a_task_under_several_epochs_is_one_entry(ops: Ops, *, named: bool) -> None:  # noqa: F811
    (first, session), (second, other) = ops.session(), ops.session()
    rows_of(ops, first, session, minutes=[1], epoch=1)
    rows_of(ops, first, session, minutes=[9], epoch=2)
    rows_of(ops, second, other, minutes=[5], epoch=1)
    if named:
        name(ops, 1, 2)
    wg, total = ops.scene.wg, 2 if named else None
    page = across(ops, at(wg), at(wg, epoch=2), at(wg, epoch=3), limit="1")
    assert (listed(page), page["total"]) == ([first], total)
    # both places name the task of the page, and each only its own rows
    assert [(place["epoch"], len(place["answer"]["involved"])) for place in page["places"]] == [(1, 1), (2, 1)]
    assert all("total" not in place["answer"] for place in page["places"])
    page = across(ops, at(wg), at(wg, epoch=2), limit="1", before=page["next_before"])
    assert (listed(page), page["total"], page["next_before"]) == ([second], total, None)


def test_the_task_of_a_link_is_listed_without_a_row(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    body = sealed(task, f"device:{session}", wg=ops.scene.wg)
    linked = checkpoints.client().post(
        "/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": TAG, "sealed": body}
    )
    assert error(linked) == (200, {"replayed": False})
    page = get(ops, limit="10")
    assert (listed(page), page["total"], page["involved"]) == ([task], 1, [])
    other, pusher = ops.session()
    rows_of(ops, other, pusher, minutes=[5])
    page = get(ops, limit="1")
    # the link stands on every page, its task only on the page of its time
    assert (listed(page), page["total"], page["link"]["task_id"]) == ([other], 2, task)


def test_reads_give_way_to_what_changed_the_pull_request(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    rows_of(ops, task, session, minutes=[1, 2], role="pushed")
    rows_of(ops, task, session, minutes=list(range(3, 3 + took_part.ROWS_MAX)), role="read")
    page = get(ops, limit="10")
    roles = [row["role"] for row in page["involved"]]
    assert (len(roles), roles.count("pushed"), page["truncated"]) == (took_part.ROWS_MAX, 2, True)
    assert roles[:2] == ["pushed", "pushed"]


def reviews(answer: dict[str, Any]) -> list[tuple[str, int | None]]:
    """The session and the number of each listed review, in the order of the rows."""
    return [(row["session_id"], row.get("review")) for row in answer["involved"] if row["role"] == "reviewed"]


def test_every_page_says_the_number_of_a_review_and_the_time_of_the_first(
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (task, first), (other, foreign) = ops.session(), ops.session()
    second, third = new_id(), new_id()
    # the first review stands under an older epoch, and so many rows follow that the page of its task leaves it out
    rows_of(ops, task, first, minutes=[1], role="reviewed", epoch=1)
    rows_of(ops, task, second, minutes=[3, 4], role="reviewed", epoch=2)
    rows_of(ops, task, third, minutes=list(range(5, 5 + took_part.ROWS_MAX)), role="reviewed", epoch=2)
    rows_of(ops, task, first, minutes=[40], role="reviewed", epoch=2)
    rows_of(ops, other, foreign, minutes=[50], role="reviewed", epoch=2)
    wg = ops.scene.wg
    asked = (at(wg), at(wg, epoch=2))
    started = format_time(ops.hub.clock() + timedelta(minutes=1))
    page = across(ops, *asked, limit="1")
    [place] = page["places"]
    # every task numbers its own reviews, and the time of the first one stands on every page
    assert (listed(page), reviews(place["answer"]), page["first_review_at"]) == ([other], [(foreign, 1)], started)
    assert "first_review_at" not in place["answer"]
    page = across(ops, *asked, limit="1", before=page["next_before"])
    shown = [item for place in page["places"] for item in reviews(place["answer"])]
    assert (listed(page), page["first_review_at"]) == ([task], started)
    assert set(shown) == {(third, 3), (first, 1)}
    # behind the reviews the hub reads there is no number, and never a wrong one: the review read beyond the bound,
    # which says that there are more, is behind it too (the third session is the third review under its epoch), and so
    # is a review of an epoch whose reviews are all read, when it is newer than the last one read of the other
    rows_of(ops, other, foreign, minutes=[51], role="reviewed", epoch=3)
    places = (*asked, at(wg, epoch=3))
    for bound, number in ((2, None), (3, 3)):
        monkeypatch.setattr(took_part, "REVIEWS_READ", bound)
        page = across(ops, *places, limit="20")
        shown = [item for place in page["places"] for item in reviews(place["answer"])]
        assert (set(shown), page["first_review_at"]) == ({(third, number), (first, 1), (foreign, None)}, started)


def test_the_sessions_of_a_task_are_bounded_and_hold_the_acting_one(ops: Ops) -> None:  # noqa: F811
    task, main = ops.session()
    scene, late = ops.scene, ""
    for minute in range(1, took_part.SESSIONS_MAX + 5):
        late = new_id()
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'stopped', %s)",
            late,
            task,
            scene.org,
            scene.wg,
            scene.writer.id,
            ops.device.id,
            main,
            ops.hub.clock() + timedelta(minutes=minute),
        )
    rows_of(ops, task, late, minutes=[60])
    [found] = get(ops, limit="10")["tasks"]
    sessions = [item["session_id"] for item in found["sessions"]]
    assert (len(sessions), sessions[0], sessions[-1]) == (took_part.SESSIONS_MAX + 1, main, late)
    assert found["sessions_truncated"] is True


def test_only_the_places_of_one_named_pull_request_have_a_number(ops: Ops) -> None:  # noqa: F811
    """KONZEPT E-101: the stored number of one place, and of exactly the places with tasks devices named as one pull
    request. Who names fewer of them, or another one as well, gets every task in the same order and no number. Red on
    the state before, which counted while it answered."""
    wg, tasks = ops.scene.wg, [ops.session() for _ in range(5)]
    for minute, (task, session) in enumerate(tasks):
        rows_of(ops, task, session, minutes=[minute], epoch=1 + minute % 3)
    newest = [task for task, _session in tasks[::-1]]

    def asked(*epochs: int) -> tuple[list[str], int | None]:
        page = across(ops, *(at(wg, epoch=epoch) for epoch in epochs), limit="20")
        return listed(page), page["total"]

    assert asked(1, 2, 3) == (newest, None)
    name(ops, 1, 2)
    assert asked(1, 2, 3) == (newest, None)
    of_two = [newest[index] for index in (0, 1, 3, 4)]
    assert asked(1, 2) == (of_two, 4)
    name(ops, 2, 3)
    assert asked(1, 2, 3) == asked(4, 3, 2, 1) == (newest, 5)
    assert asked(1, 2) == (of_two, None)
    assert asked(1) == ([newest[1], newest[4]], 2)
    # an epoch nobody named, with a task of its own
    other, session = ops.session()
    rows_of(ops, other, session, minutes=[9], epoch=4)
    assert asked(1, 2, 3, 4) == ([other, *newest], None)
    assert asked(1, 2, 3) == (newest, 5)


def times(shape: str, places: int, tasks: int, chance: random.Random) -> dict[tuple[int, int], int]:
    """When each task took part under each place, by place and task."""
    every = [(place, task) for place in range(places) for task in range(tasks)]
    if shape == "the places one after the other":  # the same tasks again and again fill whole pages of rows
        return {(place, task): place * tasks + task for place, task in every}
    if shape == "the tasks one after the other":
        return {(place, task): task * places + place for place, task in every}
    if shape == "every task under one place":
        return {(place, task): chance.randrange(tasks) for place, task in every if task % places == place}
    return {item: chance.randrange(tasks) for item in every if chance.random() < 0.6}  # many at the same time


@pytest.mark.parametrize(
    "shape",
    ["the places one after the other", "the tasks one after the other", "every task under one place", "by chance"],
)
def test_the_pages_of_places_nobody_named_are_those_of_a_plain_reference(
    migrated_db: HubDatabase,
    shape: str,
) -> None:
    """Every page behind every cursor, in both orders, of tasks under several places of two workgroups: each task once
    at its newest time, compared with a list put together in Python from the same rows."""
    chance, start = random.Random(shape), datetime(2026, 1, 1, tzinfo=UTC)
    workgroups, count = [UUID(new_id()), UUID(new_id())], 24
    tasks = [UUID(new_id()) for _ in range(count)]
    chance.shuffle(tasks)
    places = [(workgroups[number % 2], number, TAG) for number in range(7)]
    rows = {
        (places[place], tasks[task]): start + timedelta(minutes=minute)
        for (place, task), minute in times(shape, len(places), count, chance).items()
    }
    newest: dict[UUID, datetime] = {}
    for (_place, task), when in rows.items():
        newest[task] = max(when, newest.get(task, when))
    of_place = Counter(place for place, _task in rows)
    with migrated_db.admin() as admin:
        with admin.transaction(), admin.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.pr_task_part (wg_id, epoch, tag, task_id, at) VALUES (%s, %s, %s, %s, %s)",
                [(*place, task, when) for (place, task), when in rows.items()],
            )
            cursor.executemany(
                "INSERT INTO hub.pr_part_total (wg_id, epoch, tag, tasks) VALUES (%s, %s, %s, %s)",
                [(*place, number) for place, number in of_place.items()],
            )
        for oldest in (False, True):
            whole = sorted(((when, task) for task, when in newest.items()), reverse=not oldest)
            # a cursor is the last task of a page, whatever its size was: so every task of the list, and none
            for limit, (at_index, before) in product((1, 2, 5, 10, 20), enumerate([None, *whole])):
                page = paging.Window(paged=True, limit=limit, before=before)
                found, more, total, under = took_part._listed(admin, places, page, oldest)
                follow = whole[at_index:]
                assert (found, more, total) == (follow[:limit], len(follow) > limit, None), (oldest, limit, at_index)
                assert {task: sorted(of) for task, of in under.items()} == {
                    task: sorted(place for place in places if (place, task) in rows) for _when, task in found
                }


KEPT = "SELECT wg_id, epoch, tag, task_id, at FROM hub.pr_task_part ORDER BY 1, 2, 3, 4"
TOTALS = "SELECT wg_id, epoch, tag, tasks FROM hub.pr_part_total ORDER BY 1, 2, 3"
SOURCES = (
    "(SELECT wg_id, epoch, tag, task_id, at FROM hub.pr_involvement"
    " UNION ALL SELECT wg_id, epoch, tag, task_id, created_at FROM hub.pr_link) s"
)


def stored(ops: Ops) -> tuple[list[Any], list[Any]]:  # noqa: F811
    """The stored parts and numbers, which are at every time what a count over the sources finds."""
    parts, totals = ops.desk.rows(KEPT), ops.desk.rows(TOTALS)
    assert parts == ops.desk.rows(
        f"SELECT wg_id, epoch, tag, task_id, max(at) FROM {SOURCES} GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
    )
    assert totals == ops.desk.rows(
        f"SELECT wg_id, epoch, tag, count(DISTINCT task_id) FROM {SOURCES} GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    )
    of_named = f"{SOURCES} JOIN hub.pr_same_tag n USING (wg_id, epoch, tag) GROUP BY 1, 2, 3"
    assert ops.desk.rows("SELECT wg_id, epoch, tag, task_id, at FROM hub.pr_same_part ORDER BY 1, 2, 3, 4") == (
        ops.desk.rows(f"SELECT wg_id, same_epoch, same_tag, task_id, max(at) FROM {of_named}, 4 ORDER BY 1, 2, 3, 4")
    )
    assert ops.desk.rows("SELECT wg_id, epoch, tag, tasks FROM hub.pr_same_total ORDER BY 1, 2, 3") == (
        ops.desk.rows(f"SELECT wg_id, same_epoch, same_tag, count(DISTINCT task_id) FROM {of_named} ORDER BY 1, 2, 3")
    )
    return parts, totals


def link(ops: Ops, task: str, *, minute: int, epoch: int = 1) -> None:  # noqa: F811
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, sealed, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        *(ops.scene.wg, epoch, TAG, task, ops.scene.writer.id, BODY, ops.hub.clock() + timedelta(minutes=minute)),
    )


@pytest.mark.parametrize("named", [True, False])
def test_every_change_of_the_rows_and_links_keeps_the_stored_parts(
    ops: Ops,  # noqa: F811
    migrated_db: HubDatabase,
    *,
    named: bool,
) -> None:
    """Insert, change and removal of both sources, a task with a row and a link, and a place that loses its last one."""
    (first, session), (second, other) = ops.session(), ops.session()
    if named:
        name(ops, 1, 2)
    assert stored(ops) == ([], [])
    rows_of(ops, first, session, minutes=[1, 5, 3])
    rows_of(ops, second, other, minutes=[2])
    link(ops, first, minute=9)
    assert [row[3] for row in stored(ops)[1]] == [2]
    assert listed(get(ops, limit="10")) == [first, second]
    with migrated_db.admin() as admin:
        for statement, number in (
            ("UPDATE hub.pr_link SET created_at = created_at - interval '1 hour'", [2]),
            ("UPDATE hub.pr_involvement SET at = at + interval '1 hour' WHERE task_id = %(second)s", [2]),
            ("UPDATE hub.pr_link SET task_id = %(second)s", [2]),
            ("DELETE FROM hub.pr_involvement WHERE task_id = %(second)s", [2]),
            ("UPDATE hub.pr_involvement SET epoch = 2", [1, 1]),
            ("DELETE FROM hub.pr_link", [1]),
            ("UPDATE hub.pr_involvement SET role = 'read'", [1]),
            ("DELETE FROM hub.pr_involvement", []),
        ):
            admin.execute(statement, {"second": second})
            assert ([row[3] for row in stored(ops)[1]], statement) == (number, statement)
        # a change that is rolled back leaves nothing, and neither does a row that came and went in one transaction
        with admin.transaction(force_rollback=True):
            admin.execute(
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)"
                " VALUES (%s, 1, %s, %s, %s, now())",
                (ops.scene.wg, TAG, first, ops.scene.writer.id),
            )
        with admin.transaction():
            admin.execute(
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)"
                " VALUES (%s, 1, %s, %s, %s, now())",
                (ops.scene.wg, TAG, first, ops.scene.writer.id),
            )
            admin.execute("DELETE FROM hub.pr_link")
    assert stored(ops) == ([], [])


def both_at_once(migrated_db: HubDatabase, first: Callable[[Any], object], second: Callable[[Any], object]) -> None:
    """`second` waits for `first`, whose derived rows are written and not committed yet."""
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as one,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as two,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):

        def run() -> None:
            with two.transaction():
                second(two)

        with one.transaction():
            first(one)
            one.execute("SET CONSTRAINTS ALL IMMEDIATE")
            waiting = threads.submit(run)
            with pytest.raises(TimeoutError):
                waiting.result(0.3)
        waiting.result(10)


@pytest.mark.parametrize(
    ("first", "second", "numbers"),
    [
        ("link 1", "row 1", ([2], [])),
        # the places of one pull request, named before, and the naming itself
        ("row 1", "row 2", ([1, 1], [2])),
        ("name", "row 2", ([1], [1])),
        ("row 2", "name", ([1], [1])),
    ],
)
def test_two_commits_for_one_pull_request_at_once_count_both(
    ops: Ops,  # noqa: F811
    migrated_db: HubDatabase,
    first: str,
    second: str,
    numbers: tuple[list[int], list[int]],
) -> None:
    """The second commit waits for the first one and sees what it stored, the first tasks of a place included."""
    wg, person, tasks = ops.scene.wg, ops.scene.writer.id, {1: ops.session()[0], 2: ops.session()[0]}
    other = ops.session()[0]

    def change(step: str, task: str) -> Callable[[Any], object]:
        if step == "name":
            return lambda connection: same.record(connection, UUID(wg), [(1, TAG), (2, TAG)])
        kind, epoch = step.split()
        if kind == "link":
            query = (
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)"
                " VALUES (%s, %s, %s, %s, %s, now())"
            )
            return lambda connection: connection.execute(query, (wg, int(epoch), TAG, task, person))
        query = (
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'asked', %s, now(), now())"
        )
        return lambda connection: connection.execute(query, (new_id(), wg, int(epoch), TAG, task, person, BODY))

    if (first, second) == ("row 1", "row 2"):
        name(ops, 1, 2)
    both_at_once(migrated_db, change(first, tasks[1]), change(second, other))
    assert [item[3] for item in stored(ops)[1]] == numbers[0]
    assert [row[0] for row in ops.desk.rows("SELECT tasks FROM hub.pr_same_total")] == numbers[1]


NAMED = "SELECT epoch, same_epoch, xmin::text FROM hub.pr_same_tag ORDER BY 1"


def test_two_named_pull_requests_that_are_one_become_one(ops: Ops) -> None:  # noqa: F811
    for epoch in range(1, 5):
        rows_of(ops, *ops.session(), minutes=[epoch], epoch=epoch)
    name(ops, 3, 4)
    name(ops, 1, 2)
    assert [row[:2] for row in ops.desk.rows(NAMED)] == [(1, 1), (2, 1), (3, 3), (4, 3)]
    stored(ops)
    name(ops, 4, 2)
    assert [row[:2] for row in ops.desk.rows(NAMED)] == [(1, 1), (2, 1), (3, 1), (4, 1)]
    stored(ops)
    page = across(ops, *(at(ops.scene.wg, epoch=epoch) for epoch in range(1, 5)), limit="20")
    assert (len(page["tasks"]), page["total"]) == (4, 4)
    # every further registration names the same ones: it writes nothing
    kept = ops.desk.rows(NAMED)
    name(ops, 1, 2, 3)
    assert ops.desk.rows(NAMED) == kept


def test_no_more_tags_are_kept_as_one_than_the_bound(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(same, "NAMED_MAX", 2)
    name(ops, 1, 2)
    kept = ops.desk.rows(NAMED)
    name(ops, 2, 3)
    name(ops, 3, 4, 5)
    assert ops.desk.rows(NAMED) == kept


def test_the_migration_takes_over_the_links_marked_as_one(ops: Ops, owner: psycopg.Connection[Any]) -> None:  # noqa: F811
    (first, session), (second, _), (third, _) = ops.session(), ops.session(), ops.session()
    link(ops, first, minute=1)
    link(ops, second, minute=3, epoch=2)
    link(ops, third, minute=4, epoch=3)
    rows_of(ops, first, session, minutes=[7], epoch=2)
    name(ops, 1, 2)
    parts = "SELECT epoch, task_id, at FROM hub.pr_same_part ORDER BY 1, 2"
    kept = stored(ops), ops.desk.rows(parts), [row[:2] for row in ops.desk.rows(NAMED)]
    assert (len(kept[1]), kept[2]) == (2, [(1, 1), (2, 1)])
    owner.execute("DROP FUNCTION hub.pr_same_keep(), hub.pr_same_settle() CASCADE")
    owner.execute("DROP TABLE hub.pr_same_tag, hub.pr_same_part, hub.pr_same_total")
    migrate(ops, owner, "20270102100010_pr_same_part")
    assert (stored(ops), ops.desk.rows(parts), [row[:2] for row in ops.desk.rows(NAMED)]) == kept


def migrate(ops: Ops, owner: psycopg.Connection[Any], stem: str) -> None:  # noqa: F811
    """Run a migration again after what it made was dropped."""
    [(writer,)] = ops.desk.rows("SELECT current_user")
    text = files("agent_hub.db").joinpath("migrations", f"{stem}.sql").read_text(encoding="utf-8")
    with owner.transaction():
        owner.execute(text.replace("{writer}", f'"{writer}"'))


def test_the_migration_stores_the_rows_there_are(ops: Ops, owner: psycopg.Connection[Any]) -> None:  # noqa: F811
    (first, session), (second, _) = ops.session(), ops.session()
    rows_of(ops, first, session, minutes=[1, 5])
    rows_of(ops, first, session, minutes=[7], epoch=2)
    link(ops, second, minute=3)
    kept = stored(ops)
    owner.execute("DROP FUNCTION hub.pr_task_part_keep() CASCADE")
    owner.execute("DROP TABLE hub.pr_task_part, hub.pr_part_total")
    migrate(ops, owner, "20270102011538_pr_task_part")
    assert stored(ops) == kept
    assert len(kept[0]) == 3


@pytest.mark.parametrize(
    ("query", "pointer"),
    [({"limit": "0"}, "/limit"), ({"limit": "21"}, "/limit"), ({"limit": "x"}, "/limit"), ({"before": "x"}, "/before")],
)
def test_a_malformed_page_is_refused(ops: Ops, query: dict[str, str], pointer: str) -> None:  # noqa: F811
    browser = ops.scene.reader.browser
    for answer in (
        browser.get(path(ops), params=query, extensions=NOT_CONTRACT),
        browser.get(ROUTE, params={"at": at(ops.scene.wg), **query}, extensions=NOT_CONTRACT),
    ):
        assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": [pointer]})


def test_a_page_names_no_workgroup_the_caller_does_not_read(ops: Ops) -> None:  # noqa: F811
    task, session = ops.session()
    assert UUID(done(ops, session, "github.push"))
    rows_of(ops, task, session, minutes=[1])
    stranger = ops.scene.stranger.browser
    answer = stranger.get(ROUTE, params={"at": at(ops.scene.wg), "limit": "10"}).json()
    nothing: dict[str, Any] = {"places": [], "tasks": [], "next_before": None, "total": 0, "first_review_at": None}
    assert answer == {**nothing, "unread": [ops.scene.wg]}
    assert stranger.get(path(ops), params={"limit": "10"}).status_code == 404
