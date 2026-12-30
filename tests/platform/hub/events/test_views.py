"""The order, the search and the filters of a paged list (`agent_hub.events.views`, LISTS-VIEWS.md): both orders walk
the same rows, a search reads a bounded window and names no total, and a cursor belongs to its view."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from agent_hub.errors import HubError
from agent_hub.events import paging, tally, views
from tests.platform.hub.conftest import HubHarness

PARITY = {"even": "mod(id, 2) = 0", "odd": "mod(id, 2) = 1"}
SOURCE = views.Source(
    # two rows share each moment, so the ID decides between them
    table="(SELECT n AS id, %(start)s::timestamptz + (n / 2) * interval '1 minute' AS at, 'Row ' || n AS name"
    " FROM generate_series(1, %(size)s) AS n) AS listed",
    columns="id, at, name",
    where="id <> %(hidden)s",
    at="at",
    keys=("id",),
    searched=("name",),
)
HIDDEN = 7
"""A row this reader may not read: no order, search or total tells of it."""
UNKNOWN = "0193002d-0000-7000-8000-000000000010"
CONTRACTS = Path(__file__).resolve().parents[4] / "contracts/api"
TAKEN = ("x", " a b ", "x" * views.TEXT_MAX, "Zürich 😀", "\u00a0")
REFUSED = ("", "  ", "a\x00b", "a\tb", "\x1f", "\x7f", "a\x85", "x" * (views.TEXT_MAX + 1))


def read(
    hub: HubHarness, asked: views.View, *, size: int, limit: int = 3, before: str | None = None
) -> tuple[list[int], str | None, dict[str, int]]:
    window = views.window(asked, before, str(limit), 100, int)
    params = {"start": datetime(2026, 1, 1, tzinfo=UTC), "size": size, "hidden": HIDDEN}
    with hub.pool.connection() as connection:
        page = views.read(connection, SOURCE, params, window, asked)
    return [row[0] for row in page.rows], window.extra(page.last)["next_before"], page.fields


def every(hub: HubHarness, asked: views.View, *, size: int, limit: int = 3) -> tuple[list[int], list[dict[str, int]]]:
    """Every row of the list by its pages, and what each page says beside them."""
    found, said, before = list[int](), list[dict[str, int]](), None
    for _ in range(1000):
        rows, before, fields = read(hub, asked, size=size, limit=limit, before=before)
        found += rows
        said.append(fields)
        if before is None:
            return found, said
    raise AssertionError("the pages never end")


def pointers(
    sort: str | None = None,
    text: str | None = None,
    filters: Mapping[str, tuple[str | None, Mapping[str, str]]] | None = None,
) -> Any:
    with pytest.raises(HubError) as refused:
        views.view(sort, text, filters)
    assert refused.value.code == "request_invalid"
    return (refused.value.detail or {})["pointers"]


@pytest.mark.parametrize("limit", [1, 2, 3, 50])
def test_both_orders_walk_the_same_rows(hub: HubHarness, limit: int) -> None:
    newest = [n for n in range(11, 0, -1) if n != HIDDEN]
    for asked, order in ((views.PLAIN, newest), (views.view("newest"), newest), (views.view("oldest"), newest[::-1])):
        found, said = every(hub, asked, size=11, limit=limit)
        assert found == order
        assert all(fields == {"total": 10} for fields in said)


def test_a_search_finds_every_hit_whatever_its_case_in_both_orders(hub: HubHarness) -> None:
    hits = [1, 10, 11, 12, 13, 14, 15]
    for sort, order in ((None, hits[::-1]), ("oldest", hits)):
        found, said = every(hub, views.view(sort, "ROW 1"), size=15)
        assert found == order
        assert said == [{}, {}, {}]  # no page names a number of the hits (E-101)
    # the search text is a text, never a pattern, and a row this reader may not read is no hit
    assert read(hub, views.view(None, "%"), size=15) == ([], None, {})
    assert read(hub, views.view(None, "row 7"), size=15) == ([], None, {})


def test_a_filter_combines_with_the_search_and_the_order(hub: HubHarness) -> None:
    asked = views.view("oldest", "row 1", {"parity": ("even", PARITY), "other": (None, {})})
    assert asked.filters == (("parity", "even"),)
    assert read(hub, asked, size=15) == ([10, 12, 14], None, {})
    assert read(hub, views.view(None, None, {"parity": ("odd", PARITY)}), size=6) == ([5, 3, 1], None, {})


def test_a_search_reads_a_bounded_window_and_counts_nothing(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(views, "SCAN", 5)
    asked = views.view(None, "row 1")
    rows, before, fields = read(hub, asked, size=30)
    assert (rows, fields) == ([], {})  # 30 to 26 hold no hit; the page goes on where the window ended
    assert before is not None
    assert every(hub, asked, size=30)[0] == [19, 18, 17, 16, 15, 14, 13, 12, 11, 10, 1]
    assert every(hub, views.view("oldest", "row 1"), size=30)[0] == [1, *range(10, 20)]
    assert all(said == {} for said in every(hub, asked, size=30)[1])
    # a list as long as the window may go on: an empty last page
    assert every(hub, asked, size=5) == ([1], [{}, {}])
    assert every(hub, asked, size=4) == ([1], [{}])
    assert every(hub, asked, size=0) == ([], [{}])
    for after in (False, True):
        assert "count(" not in views.narrowed_statement(SOURCE, asked, after=after)


def test_a_page_without_a_search_counts_as_before(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tally, "TOTAL_MAX", 2)
    assert read(hub, views.view("oldest"), size=9)[2] == {"total": 3}


def test_a_cursor_belongs_to_its_view(hub: HubHarness) -> None:
    asked = [
        views.view(None),
        views.view("oldest"),
        views.view(None, "row"),
        views.view(None, "Row"),
        views.view("oldest", "row"),
        views.view(None, None, {"parity": ("even", PARITY)}),
        views.view(None, None, {"parity": ("odd", PARITY)}),
    ]
    cursors = [read(hub, one, size=30, limit=1)[1] for one in asked]
    assert None not in cursors
    for row, one in enumerate(asked):
        for column, cursor in enumerate(cursors):
            if row == column:
                assert read(hub, one, size=30, limit=1, before=cursor)[0]
                continue
            with pytest.raises(HubError) as refused:
                read(hub, one, size=30, limit=1, before=cursor)
            assert refused.value.detail == {"pointers": ["/before"]}
    # the list's own order keeps the cursors of before, with and without its name
    plain = paging.encode_cursor(datetime(2026, 1, 1, 0, 2, tzinfo=UTC), "4")
    assert read(hub, views.PLAIN, size=9, before=plain) == read(hub, views.view("newest"), size=9, before=plain)


def test_an_older_filter_marks_the_cursors_of_the_other_order_alone() -> None:
    """The list's own order keeps the cursor of before, and a filter that is not asked for marks nothing."""
    for own in (views.PLAIN, views.view("newest")):
        assert own.bound_to(state="live").mark == ""
    oldest = views.view("oldest")
    assert oldest.bound_to(state=None).mark == oldest.mark
    assert len({oldest.mark, *(oldest.bound_to(state=one).mark for one in ("live", "ended"))}) == 3
    assert oldest.bound_to(state="live").key(str)(f"{oldest.bound_to(state='live').mark}x") == "x"


def test_a_parameter_of_the_view_asks_for_a_page() -> None:
    assert views.window(views.PLAIN, None, None, 9) == paging.Window(paged=False, limit=9)
    asked = (views.view("newest"), views.view("oldest"), views.view(None, "x"))
    for one in (*asked, views.view(None, None, {"parity": ("odd", PARITY)})):
        assert views.window(one, None, None, 9) == paging.Window(paged=True, limit=paging.LIST_DEFAULT)


def test_a_malformed_view_is_refused_at_its_name() -> None:
    assert pointers(sort="state") == ["/sort"]
    assert pointers(sort="") == ["/sort"]
    for text in REFUSED:
        assert pointers(text=text) == ["/q"], ascii(text)
    assert pointers(filters={"parity": ("neither", PARITY)}) == ["/parity"]
    for text in TAKEN:
        assert views.view(None, text).text == text


@pytest.mark.parametrize(
    "path", ["/v1/me/step-confirmations", "/v1/platform/invites", f"/v1/workgroups/{UNKNOWN}/logs"]
)
def test_a_hub_without_a_search_refuses_it_signed_and_keeps_no_text(hub: HubHarness, path: str) -> None:
    """What a hub from before the searches does with one, shown at a name this hub does not know beside each list: a
    signed `404 not_found`, which the web client believes (`web/src/core/lists/view.ts`), and no row with the text."""
    response = hub.browser().post(f"{path}/no-such-search", json={"q": "Jane Doe"}, extensions={"contract": False})
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert response.extensions["hub_signature"] is True
    hub.flush_read_log()
    with hub.pool.connection() as connection:
        for table in ("hub.audit", "hub.audit_read_wait"):
            kept = connection.execute(f"SELECT count(*) FROM {table} AS kept WHERE kept::text LIKE '%Jane%'").fetchone()
            assert kept == (0,)


@pytest.mark.parametrize("name", ["me-step-confirmations", "platform-invites", "workgroup-logs"])
def test_the_contracts_take_the_search_texts_the_hub_takes(name: str) -> None:
    schema = json.loads((CONTRACTS / f"{name}-search.request.json").read_text(encoding="utf-8"))["properties"]["q"]
    asked = Draft202012Validator(schema)
    assert [text for text in TAKEN if not asked.is_valid(text)] == []
    assert [text for text in REFUSED if asked.is_valid(text)] == []
