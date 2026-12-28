"""The rows a page shows, named by their IDs in one query parameter (`agent_hub.events.chosen`)."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_hub.errors import HubError
from agent_hub.events import chosen, paging

A, B = "0193000a-0000-7000-8000-00000000000a", "0193000a-0000-7000-8000-00000000000b"


def _ids(count: int) -> list[str]:
    return [f"0193000a-0000-7000-8000-{index:012x}" for index in range(count)]


def test_the_ids_come_once_each_in_ascending_order() -> None:
    assert chosen.ids(None, "/members") is None
    assert chosen.ids(f"{B},{A},{B}", "/members") == [UUID(A), UUID(B)]


def test_at_most_a_page_of_a_list_is_named() -> None:
    assert chosen.CHOSEN_MAX == paging.LIST_DEFAULT
    full = chosen.ids(",".join(_ids(chosen.CHOSEN_MAX)), "/members")
    assert full is not None
    assert len(full) == chosen.CHOSEN_MAX
    with pytest.raises(HubError) as refused:
        chosen.ids(",".join(_ids(chosen.CHOSEN_MAX + 1)), "/members")
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/members"]})


@pytest.mark.parametrize("text", ["", ",", f"{A},", f"{A}, {B}", A.upper(), A.replace("-", ""), f"{{{A}}}", "x"])
def test_an_id_out_of_form_is_refused(text: str) -> None:
    with pytest.raises(HubError) as refused:
        chosen.ids(text, "/members")
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/members"]})
