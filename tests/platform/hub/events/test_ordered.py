"""U-HUB-events: pages of a list the hub holds whole in memory (`agent_hub.events.ordered`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.errors import HubError
from agent_hub.events import ordered, paging

Row = tuple[int, str]
FORMS = (int, str)


def _key(row: Row) -> Row:
    return row


def _pointers(error: pytest.ExceptionInfo[HubError]) -> object:
    assert error.value.code == "request_invalid"
    return (error.value.detail or {})["pointers"]


@pytest.mark.parametrize("limit", [1, 2, 3, 5, 6])
def test_the_pages_hold_every_row_once_in_order_with_the_exact_total(limit: int) -> None:
    rows: list[Row] = [(3, "c"), (1, "b"), (2, "a"), (1, "a"), (3, "a")]  # in any order
    seen: list[Row] = []
    before = None
    while True:
        page = ordered.page(rows, _key, FORMS, before=before, limit=limit)
        assert page.extra() == {"next_before": page.next_before, "total": 5}
        seen += page.rows
        before = page.next_before
        if before is None:
            break
        assert len(page.rows) == limit
    assert seen == sorted(rows)


def test_a_page_goes_on_behind_a_row_that_is_gone() -> None:
    rows: list[Row] = [(1, "a"), (2, "a"), (3, "a")]
    first = ordered.page(rows, _key, FORMS, before=None, limit=2)
    assert first.next_before is not None
    rest = ordered.page([(1, "a"), (3, "a")], _key, FORMS, before=first.next_before, limit=2)
    assert (rest.rows, rest.next_before, rest.total) == ([(3, "a")], None, 2)
    empty = ordered.page(list[Row](), _key, FORMS, before=first.next_before, limit=2)
    assert (empty.rows, empty.next_before, empty.total) == ([], None, 0)


def test_what_the_parameters_ask_for() -> None:
    parts = ("one", "two")
    assert ordered.asked(parts, part=None, before=None, limit=None) is None
    assert ordered.asked(parts, part=None, before=None, limit="7") == ordered.Wanted(None, 7)
    assert ordered.asked(parts, part="two", before="x", limit=None) == ordered.Wanted("two", paging.LIST_DEFAULT, "x")
    with pytest.raises(HubError) as error:
        ordered.asked(parts, part="three", before=None, limit=None)
    assert _pointers(error) == ["/part"]
    with pytest.raises(HubError) as error:
        ordered.asked(parts, part=None, before="x", limit=None)
    assert _pointers(error) == ["/before"]


@pytest.mark.parametrize("limit", ["", "0", str(paging.LIST_MAX + 1), "x", "1.0", "-1", "9" * 5_000])
def test_a_malformed_limit_is_refused(limit: str) -> None:
    with pytest.raises(HubError) as error:
        ordered.size(limit)
    assert _pointers(error) == ["/limit"]


def test_the_newest_comes_first_and_the_id_decides_a_tie() -> None:
    at = datetime(2026, 12, 27, 12, 0, 0, 1, tzinfo=UTC)
    low, high = UUID(int=1), UUID(int=2)
    later = at + timedelta(microseconds=1)
    places = [ordered.newest(at, low), ordered.newest(later, low), ordered.newest(at, high)]
    assert sorted(places) == [places[1], places[2], places[0]]


def test_a_cursor_gives_back_its_key() -> None:
    key = (-3, 0.1, "ä")
    assert ordered.parsed(ordered.cursor(key), (int, float, str)) == key


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not a cursor",
        ordered.cursor((1,)),  # another form
        ordered.cursor(("1", "a")),
        ordered.cursor((True, "a")),
        b64u_encode(json.dumps([1, "a"]).encode()),  # with a space: not as the hub writes it
        b64u_encode(b'{"a":1}'),
        b64u_encode(b"[" * 200),
        b64u_encode(b"[" * 100_000),
    ],
)
def test_a_cursor_the_hub_did_not_make_is_refused(text: str) -> None:
    with pytest.raises(HubError) as error:
        ordered.parsed(text, FORMS)
    assert _pointers(error) == ["/before"]


@pytest.mark.parametrize("value", [b"[NaN]", b"[Infinity]"])
def test_a_cursor_without_a_number_is_refused(value: bytes) -> None:
    with pytest.raises(HubError) as error:
        ordered.parsed(b64u_encode(value), (float,))
    assert _pointers(error) == ["/before"]
