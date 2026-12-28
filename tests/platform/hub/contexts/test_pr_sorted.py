"""U-HUB-contexts (contracts/changes/LISTS-LINKED-PULLS.md): the orders `sort`, the filters `kept` and `auto`, the
`total` and the short lists of persons (`people`) of `GET /v1/workgroups/{wg}/pr-links`.

The rows themselves say what is right: the whole open list newest first, ordered and filtered by the values each row
shows - the rules the web client applied (`web/src/core/pulls/order.ts`) -, is what the hub must answer page by page."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from agent_hub.contexts import store
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_merge_obligations import merged
from tests.platform.hub.contexts.test_pr_outcomes import report
from tests.platform.hub.contexts.test_pr_person_filter import ONE_PAGE_OFF, read, scene_of_links
from tests.platform.hub.contexts.test_pr_stale_people import linked, path

FRESH = 30.0
"""The age in seconds of a link within every bound."""


def keep(checkpoints: Checkpoints, tag: str, state: str) -> None:
    """The kept watch state of a link, read just now."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 1, %s, %s, now(), now())",
        checkpoints.scene.wg,
        tag,
        state,
    )


def merging(checkpoints: Checkpoints, tag: str, state: str) -> None:
    """The stored auto-merge state of a link, `merging` with its attempt."""
    attempt = state == "merging"
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, attempt, refusals,"
        " updated_at) VALUES (%s, 1, %s, %s, NULL, %s, %s, %s, 0, now())",
        checkpoints.scene.wg,
        tag,
        state,
        "H" * 42 + "A" if attempt else None,
        "F" * 42 + "Q" if attempt else None,
        str(uuid7()) if attempt else None,
    )


def scene_of_facts(checkpoints: Checkpoints) -> str:
    """`scene_of_links` (a conflict, links past the bound, one set `off`, one of a closed task) and a link for every
    other fact: `clean` and `checking`, a stopped auto-merge - also one set `off`, which shows no state -, one that is
    `merging`, and one without a body; the plain task."""
    plain, _opener, _other = scene_of_links(checkpoints)
    task, session = checkpoints.outbox.session()
    for number, state in ((21, "clean"), (22, "checking"), (23, "clean"), (24, "clean"), (25, "clean"), (26, "clean")):
        keep(checkpoints, linked(checkpoints, task, number, age=FRESH + number, session=session), state)
    tags = {number: linked(checkpoints, task, number, age=FRESH + number) for number in (31, 32)}
    desk, wg = checkpoints.outbox.desk, checkpoints.scene.wg
    for number, state in ((31, "stopped"), (32, "merging")):
        keep(checkpoints, tags[number], "clean")
        merging(checkpoints, tags[number], state)
    off = linked(checkpoints, task, 33, age=FRESH)
    keep(checkpoints, off, "clean")
    merging(checkpoints, off, "stopped")
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, 'off', '{}', %s, now())",
        wg,
        off,
        checkpoints.scene.writer.id,
    )
    bare = linked(checkpoints, task, 34, age=FRESH, session=session)
    keep(checkpoints, bare, "clean")
    desk.execute("UPDATE hub.pr_link SET sealed = NULL WHERE wg_id = %s AND tag = %s", wg, bare)
    return plain


def state_of(row: dict[str, Any]) -> str | None:
    return None if row["watch"] is None else str(row["watch"]["state"])


def rank(row: dict[str, Any]) -> int:
    """`needRank` of the web client by the row alone."""
    if state_of(row) == "conflict":
        return 0
    if row["untold"] is not None:
        return 1
    if row["auto_merge"]["state"] == "stopped":
        return 2
    return 3 if row["sealed"] is None or state_of(row) in (None, "checking") else 4


def passes(row: dict[str, Any], kept: str | None, auto: str | None) -> bool:
    """`matchesFilters` of the web client by the row alone."""
    if auto is not None and row["auto_merge"]["state"] != auto:
        return False
    if kept == "untold":
        return row["untold"] is not None
    return kept is None or (state_of(row) or "unknown") == kept


def ordered(rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    """The rows of the list newest first in the order `sort`."""
    if sort == store.OLDEST:
        return rows[::-1]
    return sorted(rows, key=rank) if sort == store.NEED else rows


def every_page(checkpoints: Checkpoints, limit: int, **query: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The first page of a list and every row of it."""
    first: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        status, page = read(checkpoints, limit=str(limit), **query, **({"cursor": cursor} if cursor else {}))
        assert status == 200, page
        if cursor is None:
            first = page
        else:
            assert not {"counts", "total", "stale_people", "open_people"} & set(page)
        rows += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return first, rows


def test_every_order_and_filter_answers_the_rows_that_show_the_value(checkpoints: Checkpoints) -> None:
    """Every order with every filter, page by page, is the whole open list ordered and filtered by the values of its
    rows; `total` is their number, and the figures and persons stay those of every open link."""
    scene_of_facts(checkpoints)
    whole, rows = every_page(checkpoints, 200, state="open")
    assert "total" not in whole
    # every value of a filter keeps some rows and drops others, and every rank has a row
    for value in store.KEPT:
        assert 0 < sum(passes(row, value, None) for row in rows) < len(rows), value
    for value in store.AUTO:
        assert 0 < sum(passes(row, None, value) for row in rows) < len(rows), value
    assert {rank(row) for row in rows} == {0, 1, 2, 3, 4}
    for sort, kept, auto in itertools.product(store.SORTS, (None, *store.KEPT), (None, *store.AUTO)):
        chosen = {"sort": sort, **({"kept": kept} if kept else {}), **({"auto": auto} if auto else {})}
        expected = [row["tag"] for row in ordered(rows, sort) if passes(row, kept, auto)]
        first, found = every_page(checkpoints, 4, state="open", total="true", **chosen)
        assert [row["tag"] for row in found] == expected, chosen
        assert first["total"] == len(expected), chosen
        for name in ("counts", "stale_people", "open_people"):
            assert first[name] == whole[name], (chosen, name)


def test_a_chosen_row_is_the_row_of_the_list(checkpoints: Checkpoints) -> None:
    """A row of an ordered list is the whole row, with its sealed body, its person and the title event of its task."""
    scene_of_facts(checkpoints)
    whole = read(checkpoints, state="open", limit="200")[1]
    found = read(checkpoints, state="open", limit="200", sort="need")[1]
    assert sorted(found["items"], key=lambda row: row["tag"]) == sorted(whole["items"], key=lambda row: row["tag"])
    assert found["titles"] == whole["titles"]


def test_the_choice_holds_with_a_person(checkpoints: Checkpoints) -> None:
    """With `person` the order, the filter, the total and the figures are those of that person's links."""
    scene_of_facts(checkpoints)
    rows = every_page(checkpoints, 200, state="open")[1]
    for person in {row["person_id"] for row in rows}:
        own = [row for row in rows if row["person_id"] == person]
        first, found = every_page(checkpoints, 2, state="open", sort="need", kept="clean", person=person, total="true")
        assert [row["tag"] for row in found] == [row["tag"] for row in ordered(own, "need") if state_of(row) == "clean"]
        assert (first["total"], first["counts"]["open"]) == (len(found), len(own))


def test_a_cursor_belongs_to_its_order(checkpoints: Checkpoints) -> None:
    """A cursor of one order is refused with every other one, as a malformed one is."""
    scene_of_facts(checkpoints)
    cursors = {sort: read(checkpoints, state="open", limit="1", sort=sort)[1]["next_cursor"] for sort in store.SORTS}
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/cursor"]}})
    for made, sort in itertools.product(store.SORTS, store.SORTS):
        answer = read(checkpoints, state="open", limit="1", sort=sort, cursor=cursors[made])
        assert (answer[0] == 200) if made == sort else (answer == refused), (made, sort)
    # a rank of 130 digits, in the form of a cursor of the order `need`
    far = b64u_encode(f'{{"at":1,"epoch":1,"rank":{"9" * 130},"sort":"need","tag":"x"}}'.encode())
    assert read(checkpoints, state="open", limit="1", sort="need", cursor=far) == refused
    # the list without `sort` is the one newest first, so their cursors are the same
    assert cursors["newest"] == read(checkpoints, state="open", limit="1")[1]["next_cursor"]


def test_what_the_parameters_refuse(checkpoints: Checkpoints) -> None:
    """A malformed value is refused at its name; the order, the filters and the persons belong to the open list of a
    workgroup only."""
    plain = scene_of_links(checkpoints)[0]
    reader = checkpoints.scene.reader.browser
    malformed = [("sort", "changed"), ("sort", ""), ("kept", "merged"), ("auto", "merged"), ("total", "1")]
    malformed += [("people", value) for value in ("0", "51", "01", "-1", "x", "", "1" * 4301)]
    for name, value in malformed:
        found = reader.get(path(checkpoints), params={"state": "open", name: value}, extensions=NOT_CONTRACT)
        refused = (400, {"error": "request_invalid", "detail": {"pointers": [f"/{name}"]}})
        assert error(found) == refused, (name, value[:60])
    owed = {"state": "obligation"}
    for query in ({}, owed, {"state": "open", "task": plain}, {"task": plain}, {**owed, "task": plain}):
        for name, value in (("sort", "newest"), ("kept", "clean"), ("auto", "waiting"), ("people", "10")):
            if query == owed and name == "sort":
                name, value = "sort", "need"  # it takes the orders by time only
            found = reader.get(path(checkpoints), params={**query, name: value}, extensions=NOT_CONTRACT)
            assert error(found) == (400, {"error": "request_invalid"}), (query, name)


def test_the_total_of_every_list(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """`total` is the number of the rows of each list - every link, the open ones, a task's - on the first page alone,
    also when the page holds them all; above `LINKS_TOTAL_MAX` it is one more than it."""
    plain = scene_of_links(checkpoints)[0]
    lists: tuple[dict[str, str], ...] = ({}, {"state": "open"}, {"task": plain}, {"task": plain, "state": "open"})
    sizes: list[int] = []
    for query in lists:
        whole, rows = every_page(checkpoints, 200, total="true", **query)
        first, paged = every_page(checkpoints, 2, total="true", **query)
        assert whole["total"] == first["total"] == len(rows) == len(paged), query
        sizes.append(len(rows))
        assert "total" not in read(checkpoints, **query)[1]
    assert min(sizes) > 3
    assert sizes[0] > sizes[1]  # the ended link
    assert read(checkpoints, state="obligation", total="true")[1]["total"] == 0
    monkeypatch.setattr(store, "LINKS_TOTAL_MAX", 3)
    for query in lists:
        assert read(checkpoints, limit="2", total="true", **query)[1]["total"] == 4, query


def test_the_total_and_the_pages_of_the_open_obligations(checkpoints: Checkpoints) -> None:
    """The links whose merge still owes a review, over several pages, two of them made at one moment: every one once,
    newest first or the oldest first, alone, of their person and of an age, and `total` is their number on the first
    page alone; a cursor of one order is refused with the other."""
    task, session = checkpoints.outbox.session()
    ages = (FRESH, FRESH + 1, FRESH + 1, FRESH + 2, 90000.0)
    tags = [linked(checkpoints, task, 40 + number, age=age, session=session) for number, age in enumerate(ages)]
    linked(checkpoints, task, 50, age=FRESH, session=session)  # owes nothing
    status, body = report(checkpoints, *(merged(session, review2="missing", tag=tag) for tag in tags))
    assert (status, [entry["obligation"]["state"] for entry in body["items"]]) == (200, ["review"] * len(tags))
    whole, rows = every_page(checkpoints, 200, state="obligation", total="true")
    assert {row["tag"] for row in rows} == set(tags)
    for query, count in (({}, 5), ({"person": rows[0]["person_id"]}, 5), ({"age": "24h"}, 1)):
        first, paged = every_page(checkpoints, 2, state="obligation", total="true", **query)
        assert ([row["tag"] for row in paged], first["total"]) == ([row["tag"] for row in rows][-count:], count), query
        first, back = every_page(checkpoints, 2, state="obligation", total="true", sort="oldest", **query)
        assert (back, first["total"]) == (paged[::-1], count), query
    cursors = {
        sort: read(checkpoints, state="obligation", limit="1", sort=sort)[1]["next_cursor"] for sort in store.OWED_SORTS
    }
    for made, sort in itertools.product(store.OWED_SORTS, store.OWED_SORTS):
        status = read(checkpoints, state="obligation", limit="1", sort=sort, cursor=cursors[made])[0]
        assert status == (200 if made == sort else 400), (made, sort)
    assert whole["total"] == 5


def test_the_first_persons_and_their_number(checkpoints: Checkpoints) -> None:
    """`people` names the first persons of both lists and how many there are; each person of `open_people` carries its
    old links, also one that is not among the first of `stale_people`."""
    scene_of_links(checkpoints)
    whole = read(checkpoints, state="open")[1]
    assert len(whole["open_people"]) > 1
    old = {entry["person_id"]: entry["count"] for entry in whole["stale_people"]}
    named = [{**entry, "stale": old.get(entry["person_id"], 0)} for entry in whole["open_people"]]
    for count in (1, 50):
        first = read(checkpoints, state="open", people=str(count), limit="1")[1]
        assert first["stale_people"] == whole["stale_people"][:count]
        assert first["open_people"] == named[:count]
        assert first["stale_people_total"] == len(whole["stale_people"])
        assert first["open_people_total"] == len(whole["open_people"])
        assert first["counts"] == whole["counts"]


@pytest.mark.parametrize("switches", [ONE_PAGE_OFF], ids=["one-page-off"])
def test_people_without_the_one_page_names_the_old_ones_only(checkpoints: Checkpoints) -> None:
    """With `pulls_one_page` off and `pulls_stale_by_person` on, `people` shortens `stale_people` and gives its number;
    `open_people` belongs to the one page, so neither it nor its number is in the answer."""
    scene_of_links(checkpoints)
    whole = read(checkpoints, state="open")[1]
    assert len(whole["stale_people"]) > 1
    status, first = read(checkpoints, state="open", people="1")
    assert status == 200
    assert first["stale_people"] == whole["stale_people"][:1]
    assert first["stale_people_total"] == len(whole["stale_people"])
    assert not {"open_people", "open_people_total"} & set(first)
