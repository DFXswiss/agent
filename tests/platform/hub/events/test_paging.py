"""The paging helpers of the bounded list endpoints (`agent_hub.events.paging`, ADR-086 section 2, KOR-35)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.errors import HubError
from agent_hub.events import paging

AT = datetime(2026, 11, 24, 7, 0, 0, 123456, tzinfo=UTC)


def test_a_cursor_round_trips() -> None:
    cursor = paging.encode_cursor(AT, "0193000a-0000-7000-8000-00000000000a")
    assert paging.decode_cursor(cursor) == (AT, "0193000a-0000-7000-8000-00000000000a")
    assert paging.decode_cursor(cursor, UUID) == (AT, UUID("0193000a-0000-7000-8000-00000000000a"))


@pytest.mark.parametrize(
    "text",
    [
        "x",
        b64u_encode(b"not json"),
        b64u_encode(b'{"at":1}'),
        b64u_encode(b'{"at":1,"id":2}'),
        b64u_encode(b'{"at":"1","id":"a"}'),
        b64u_encode(b'{"at":1000000000000000000000000000000,"id":"a"}'),
        b64u_encode(b'{"at":' + b"9" * 400 + b',"id":"a"}'),
        b64u_encode(b'{"at":' + b"9" * 5000 + b',"id":"a"}'),
        b64u_encode(b'{"id":"a","at":1}'),
    ],
)
def test_malformed_cursors_are_request_invalid(text: str) -> None:
    with pytest.raises(HubError) as caught:
        paging.decode_cursor(text)
    assert (caught.value.code, caught.value.detail) == ("request_invalid", {"pointers": ["/before"]})


def test_a_cursor_too_long_or_nested_too_deep_is_request_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cursor longer than the contract admits is refused before anything is decoded; JSON nested deeper than the
    parser reads (a `RecursionError`, reached here only without the length bound) is refused as well."""
    longest = paging.encode_cursor(AT, "a" * 161)
    assert len(longest) == paging.CURSOR_MAX
    assert paging.decode_cursor(longest) == (AT, "a" * 161)
    deep = b64u_encode(b"[" * 12000)
    for text in (deep, paging.encode_cursor(AT, "a" * 162)):
        with pytest.raises(HubError) as caught:
            paging.window(text, None, 7)
        assert (caught.value.code, caught.value.detail) == ("request_invalid", {"pointers": ["/before"]})
    monkeypatch.setattr(paging, "CURSOR_MAX", len(deep))
    with pytest.raises(HubError) as caught:
        paging.decode_cursor(deep)
    assert caught.value.detail == {"pointers": ["/before"]}


def test_a_key_the_list_cannot_use_is_request_invalid() -> None:
    with pytest.raises(HubError):
        paging.decode_cursor(paging.encode_cursor(AT, "not-a-uuid"), UUID)


def test_a_list_may_have_a_smaller_largest_page() -> None:
    assert paging.window(None, "100", 7, most=100) == paging.Window(paged=True, limit=100)
    with pytest.raises(HubError):
        paging.window(None, "101", 7, most=100)


def test_a_huge_limit_and_cursor_are_refused_before_they_are_read() -> None:
    """More digits than Python converts, and more brackets than its JSON parser nests."""
    for limit in ("9" * 4_400, "0200"):
        with pytest.raises(HubError) as caught:
            paging.bounded_window(None, limit, 7)
        assert caught.value.code == "request_invalid"
    for text in (b64u_encode(b"[" * 48_000), "A" * (paging.CURSOR_MAX + 1), b64u_encode(b"[" * 192)):
        with pytest.raises(HubError) as caught:
            paging.bounded_window(text, None, 7)
        assert (caught.value.code, caught.value.detail) == ("request_invalid", {"pointers": ["/before"]})
    cursor = paging.encode_cursor(AT, "0193000a-0000-7000-8000-00000000000a")
    given: list[tuple[str | None, str | None]] = [(None, None), (None, "3"), (cursor, None), (cursor, "200")]
    for before, size in given:
        assert paging.bounded_window(before, size, 7, UUID) == paging.window(before, size, 7, UUID)
    assert paging.bounded_window(None, "100", 7, most=100).limit == 100


def test_windows_and_their_extra_fields() -> None:
    capped = paging.window(None, None, 7)
    assert capped == paging.Window(paged=False, limit=7)
    assert (capped.extra(None), capped.extra((AT, "a"))) == ({}, {"truncated": True})
    first = paging.window(None, "3", 7)
    assert first == paging.Window(paged=True, limit=3)
    assert first.extra(None) == {"next_before": None}
    assert first.extra((AT, "a")) == {"next_before": paging.encode_cursor(AT, "a")}
    later = paging.window(paging.encode_cursor(AT, "a"), None, 7)
    assert later == paging.Window(paged=True, limit=paging.LIST_DEFAULT, before=(AT, "a"))
    with pytest.raises(HubError):
        paging.window(None, "201", 7)
    # a list that is always paged
    assert paging.page(None, None) == paging.Window(paged=True, limit=paging.LIST_DEFAULT)
    key = UUID("0193000a-0000-7000-8000-00000000000a")
    assert paging.page(paging.encode_cursor(AT, str(key)), "2", UUID) == paging.Window(True, 2, (AT, key))
    for before, limit in (("x", None), (None, "0"), (None, "201"), (None, "9" * 5000)):
        with pytest.raises(HubError):
            paging.page(before, limit)
    # longer than the contract allows, the second one nested too deep to read: refused before it is decoded
    for before in ("A" * (paging.CURSOR_MAX + 1), b64u_encode(b"[" * 12_000)):
        with pytest.raises(HubError) as caught:
            paging.page(before, None)
        assert (caught.value.code, caught.value.detail) == ("request_invalid", {"pointers": ["/before"]})
    assert paging.cut([1, 2, 3], 2) == ([1, 2], True)
    assert paging.cut([1, 2], 2) == ([1, 2], False)
