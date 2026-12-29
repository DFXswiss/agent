"""U-HUB-contexts (contracts/changes/PULLS-ONE-PAGE.md): the query `person` of `GET /v1/workgroups/{wg}/pr-links`
keeps only the links whose responsible person (`agent_hub.contexts.store.responsible_sql`, PR-STALE-BY-PERSON) is that
user - in the rows, `next_cursor`, every figure of `counts` (also the aggregates `conflict`, `waiting` and `untold`)
and `stale_people` -, behind the feature `pulls_one_page`; off, `person` is no parameter of the route."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.features import Switches
from tests.platform.hub.contexts.support import (
    NO_REASONS,
    NOT_CONTRACT,
    Checkpoints,
    auto_state,
    error,
    merge_account,
    stored_states,
    tied,
    waits,
)
from tests.platform.hub.contexts.test_merge_obligations import merged
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_outcomes import report
from tests.platform.hub.contexts.test_pr_stale_people import STALE, linked, owner, path, put_person, tag

ONE_PAGE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULLS_ONE_PAGE})
"""A hub with every feature on but `pulls_one_page`: the person of every row and `stale_people` stay."""


FACTS = ("conflict", "untold", "waiting", "stale")
"""The figures of the open links besides their number."""


def read(checkpoints: Checkpoints, **query: str) -> tuple[int, dict[str, Any]]:
    """One page; before a first page the hub has read every pull request and stored the states of the links."""
    if "cursor" not in query:
        stored_states(checkpoints)
    return error(checkpoints.scene.reader.browser.get(path(checkpoints), params=query))


def pages(checkpoints: Checkpoints, **query: str) -> list[dict[str, Any]]:
    """Every row of a list, one row a page."""
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        status, page = read(checkpoints, limit="1", **query, **({"cursor": cursor} if cursor else {}))
        assert status == 200
        rows += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return rows


def figures(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """`counts` by the facts of the rows (each figure's rule as the rows show it), where no link is unknown and no
    obligation open."""
    return {
        "open": len(rows),
        "conflict": sum(1 for row in rows if (row["watch"] or {}).get("state") == "conflict"),
        "untold": sum(1 for row in rows if row["untold"] is not None),
        "waiting": sum(1 for row in rows if waits(row)),
        "stale": sum(1 for row in rows if row["stale"]),
        "unknown": 0,
        "unknown_reasons": NO_REASONS,
        "obligation": 0,
    }


def scene_of_links(checkpoints: Checkpoints) -> tuple[str, str, str]:
    """Links of three persons in every state a figure counts: old and young, a kept conflict, a link whose auto-merge
    is `off`, one set to a person by hand, one ended (not open) and one of a closed task (open); the plain task and the
    persons."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    (plain, session), (assigned, _), (closed, _) = (checkpoints.outbox.session() for _ in range(3))
    opener = owner(checkpoints, plain)
    other = scene.reader.id if opener != scene.reader.id else scene.writer.id
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", other, assigned)
    merge_account(checkpoints)
    # the one link the hub can act on and that waits for its checks: tied to a pull request of the hub's reader
    waiting = linked(checkpoints, plain, 1)
    tied(checkpoints, waiting, opened=STALE + 60)
    auto_state(checkpoints, waiting, "waiting", "checks")
    linked(checkpoints, plain, 2, age=60)
    conflict = linked(checkpoints, plain, 3)
    desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since)"
        " VALUES (%s, 1, %s, 'conflict', %s, now(), now(), now() - interval '2 hours')",
        scene.wg,
        conflict,
        "A" * 43,
    )
    off = linked(checkpoints, assigned, 4)
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, 'off', '{}', %s, now())",
        scene.wg,
        off,
        scene.writer.id,
    )
    linked(checkpoints, assigned, 5, age=120)
    by_hand = linked(checkpoints, plain, 6)
    assert put_person(checkpoints, by_hand, other)[0] == 200
    linked(checkpoints, plain, 7, session=session, outcome="merged")
    linked(checkpoints, closed, 8)
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", closed)
    return plain, opener, other


def test_the_list_of_one_responsible_person(checkpoints: Checkpoints) -> None:
    """The first page of the open list of one person holds exactly that person's rows of the whole list in its order,
    every figure counts exactly them by the same rules as the whole list (`figures` of its rows), and `stale_people`
    is that person's entry alone; a person without a link gets an empty list and zeros. Read one row a page, the
    person's list is the same rows; the list of open obligations takes the person, a task's list and the list of
    every link refuse it."""
    plain, opener, other = scene_of_links(checkpoints)
    status, whole = read(checkpoints, state="open", limit="200")
    assert status == 200
    rows = whole["items"]
    persons = {row["person_id"] for row in rows}
    assert {opener, other} <= persons
    assert whole["counts"] == figures(rows)
    # the open links per person (`open_people`) come from the same rows: they add up to `open`, the most first
    per_person = Counter(row["person_id"] for row in rows)
    assert whole["open_people"] == [
        {"person_id": person, "count": count}
        for person, count in sorted(per_person.items(), key=lambda item: (-item[1], item[0]))
    ]
    assert sum(item["count"] for item in whole["open_people"]) == whole["counts"]["open"]
    # every figure counts some links and leaves others out, so a filter that missed one figure would show
    assert all(0 < value < len(rows) for key, value in whole["counts"].items() if key in FACTS)
    nobody = str(uuid7())
    for person in (*sorted(persons), nobody):
        own = [row for row in rows if row["person_id"] == person]
        status, first = read(checkpoints, state="open", person=person)
        assert status == 200
        assert [row["tag"] for row in first["items"]] == [row["tag"] for row in own]
        assert first["items"] == own
        assert first["counts"] == figures(own)
        stale = sum(1 for row in own if row["stale"])
        assert first["stale_people"] == ([{"person_id": person, "count": stale}] if stale else [])
        assert first["open_people"] == ([{"person_id": person, "count": len(own)}] if own else [])
        assert first["next_cursor"] is None
        assert [row["tag"] for row in pages(checkpoints, state="open", person=person)] == [row["tag"] for row in own]
    assert sum(read(checkpoints, state="open", person=person)[1]["counts"]["open"] for person in persons) == len(rows)
    # the list of open obligations keeps the person's rows of it, without figures (the scene owes none)
    for person in (opener, other):
        found = read(checkpoints, state="obligation", person=person)[1]
        assert (found["items"], "counts" in found) == ([], False)
    # `person` belongs to the two lists of the one page only: with a task's list or the list of every link it is
    # refused like an unknown query (each list that takes it is measured, ADR-1191 section 6)
    reader = checkpoints.scene.reader.browser
    for query in ({"task": plain}, {}, {"task": plain, "state": "open"}):
        refused = reader.get(path(checkpoints), params={**query, "person": opener}, extensions=NOT_CONTRACT)
        assert error(refused) == (400, {"error": "request_invalid", "detail": {"pointers": ["/person"]}}), query


def test_the_open_obligations_split_by_their_responsible_person(checkpoints: Checkpoints) -> None:
    """`state=obligation` with `person`: the lists of the persons are exactly the whole list split by the hub's rule,
    read one row a page - the person who opened two tasks whose merges owe a review, the one a third task is set to and
    a user without a task -; a merge that owes nothing is in none of them."""
    scene = checkpoints.scene
    sessions = [checkpoints.outbox.session() for _ in range(4)]
    opener = owner(checkpoints, sessions[0][0])
    other = scene.reader.id if opener != scene.reader.id else scene.writer.id
    checkpoints.outbox.desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", other, sessions[2][0])
    for number, (_task, session) in enumerate(sessions, start=1):
        assert device_link(checkpoints, session, tag=tag(number))[0] == 200
    reviews = ("missing", "missing", "missing", "clean")
    status, body = report(
        checkpoints,
        *(
            merged(session, review2=review2, tag=tag(number))
            for number, ((_task, session), review2) in enumerate(zip(sessions, reviews, strict=True), start=1)
        ),
    )
    assert status == 200, body
    states = [entry.get("obligation", {}).get("state") for entry in body["items"]]
    assert states == ["review", "review", "review", None]
    whole = pages(checkpoints, state="obligation")
    assert sorted(row["tag"] for row in whole) == sorted(tag(number) for number in range(1, 4))
    nobody = str(uuid7())
    split = {person: pages(checkpoints, state="obligation", person=person) for person in (opener, other, nobody)}
    assert {person: sorted(row["tag"] for row in rows) for person, rows in split.items()} == {
        opener: sorted([tag(1), tag(2)]),
        other: [tag(3)],
        nobody: [],
    }
    for person, rows in split.items():
        assert rows == [row for row in whole if row["person_id"] == person]


def test_a_malformed_person_is_refused(checkpoints: Checkpoints) -> None:
    """Anything but a user ID (UUIDv7) is `400 request_invalid` at `/person` (requests outside the contract)."""
    reader = checkpoints.scene.reader.browser
    for value in ("mine", "", "01900000-0000-4000-8000-000000000001"):
        query = {"state": "open", "person": value}
        status, answer = error(reader.get(path(checkpoints), params=query, extensions=NOT_CONTRACT))
        assert (status, answer) == (400, {"error": "request_invalid", "detail": {"pointers": ["/person"]}}), value


@pytest.mark.parametrize("switches", [ONE_PAGE_OFF], ids=["one-page-off"])
def test_with_the_switch_off_person_is_no_parameter(checkpoints: Checkpoints) -> None:
    """Off, `person` is refused like any name the route does not have, before the route runs, and the list without it
    answers as before (every row with its person, the first page with `stale_people`)."""
    _plain, opener, _other = scene_of_links(checkpoints)
    status, answer = read(checkpoints, state="open", person=opener)
    assert (status, answer) == (400, {"error": "request_invalid"})
    status, whole = read(checkpoints, state="open")
    assert status == 200
    assert whole["counts"] == figures(whole["items"])
    assert sum(item["count"] for item in whole["stale_people"]) == whole["counts"]["stale"]
    assert "open_people" not in whole
