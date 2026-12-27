"""The changed rows of a measuring run in the lists of a newer head (`agent_hub.measuring.rows`)."""

from __future__ import annotations

from agent_hub.measuring.rows import carry
from agent_hub.measuring.store import Change

LIST = "test,result\na,fail\nb,pass\nc,pass\n"


def change(entry: str, was: str, becomes: str) -> Change:
    return Change("test-results", entry, was, becomes)


def test_a_line_that_stands_as_it_was_is_replaced_where_it_stands() -> None:
    carried = carry(LIST, [change("a", "a,fail", "a,pass"), change("c", "c,pass", "c,fail")])
    assert (carried.text, carried.newer) == ("test,result\na,pass\nb,pass\nc,fail\n", ())


def test_a_row_renewed_on_develop_meanwhile_keeps_its_line_and_is_named() -> None:
    carried = carry(LIST, [change("b", "b,fail", "b,pass 1.2")])
    assert (carried.text, carried.newer) == (LIST, ("b",))


def test_a_row_that_left_the_list_does_not_come_back() -> None:
    carried = carry(LIST, [change("gone", "gone,pass", "gone,fail")])
    assert (carried.text, carried.newer) == (LIST, ("gone",))
