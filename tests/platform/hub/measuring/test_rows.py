"""The changed rows of a measuring run in the lists of a newer head (`agent_hub.measuring.rows`)."""

from __future__ import annotations

import pytest

from agent_hub.measuring.rows import carry
from agent_hub.measuring.store import Change
from agent_hub.pulls import lists

HEAD = "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n"
TIME_HEAD = "endpoint,duration_ms,measured_at,ignored_until\n"
LIST = HEAD + "a,fail\nb,pass\nc,pass\n"


def change(entry: str, was: str, becomes: str) -> Change:
    return Change("test-results", entry, was, becomes)


def test_a_line_that_stands_as_it_was_is_replaced_where_it_stands() -> None:
    carried = carry(LIST, [change("a", "a,fail", "a,pass"), change("c", "c,pass", "c,fail")], entries=True)
    assert (carried.text, carried.newer) == (HEAD + "a,pass\nb,pass\nc,fail\n", ())


def test_a_row_renewed_on_develop_meanwhile_keeps_its_line_and_is_named() -> None:
    carried = carry(LIST, [change("b", "b,fail", "b,pass 1.2")], entries=True)
    assert (carried.text, carried.newer) == (LIST, ("b",))


@pytest.mark.parametrize(("entry", "place"), [("GET /a", 0), ("POST /b", 2), ("GET /d", 3)])
@pytest.mark.parametrize("between", ["", "\n"])
def test_a_row_only_an_entry_had_gets_its_line_at_its_place(entry: str, place: int, between: str) -> None:
    rows = ["PUT /a,1,x\n", "GET /b,1,x\n", "GET /c,1,x\n"]
    new = Change("response-times", entry, f"{entry},0,0,", f"{entry},7,y,")
    carried = carry(TIME_HEAD + between.join(rows), [new], entries=True)
    rows.insert(place, f"{entry},7,y,\n")
    assert (carried.text, carried.newer) == (TIME_HEAD + between.join(rows), ())


def test_a_line_with_the_maximum_is_carried_as_it_is() -> None:
    held, other = 'GET /a,9,x,,900,"It waits, long."', "GET /c,1,x,,500,"
    text = f"endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n{held}\n{other}\n"
    renewed = Change("response-times", "GET /a", held, held.replace("9,x", "7,y"))
    new = Change("response-times", "GET /b", "GET /b,0,0,,500,", "GET /b,7,y,,500,")
    carried = carry(text, [renewed, new], entries=True)
    assert (carried.text, carried.newer) == (text.replace(held, f"{renewed.becomes}\n{new.becomes}"), ())


@pytest.mark.parametrize(
    ("fixed", "taken"),
    [
        ("500,", True),
        ("50,", True),
        (",", False),  # the checks of the lists are red for a row without a maximum
        (",It waits.", False),
        ("501,", False),
        ("9000,", False),
        ("9000,It waits.", False),
        ("500,It waits.", False),
        ('"400",', False),
        ('500,""', False),
        ("0500,", False),
        ("1e2,", False),
        ("-1,", False),
        (" 500,", False),
        ("\u0665\u0660,", False),  # digits, but not the ones a script reads
    ],
)
def test_a_new_line_brings_a_maximum_up_to_the_default_and_no_reason(fixed: str, taken: bool) -> None:
    """The VM says itself what a row without a line in the file was, so what is there no person gave."""
    text = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\nGET /a,9,x,,500,\n"
    new = Change("response-times", "GET /b", f"GET /b,0,0,,{fixed}", f"GET /b,7,y,,{fixed}")
    carried = carry(text, [new], entries=True)
    assert carried.text == (f"{text}{new.becomes}\n" if taken else text)
    assert (carried.newer, carried.refused) == ((), () if taken else (new,))


@pytest.mark.parametrize(("columns", "taken"), [("", True), (",max_ms,max_reason", False)])
def test_a_new_line_without_a_maximum_enters_only_a_list_without_that_column(columns: str, taken: bool) -> None:
    text = f"endpoint,duration_ms,measured_at,ignored_until{columns}\nGET /a,9,x,\n"
    new = Change("response-times", "GET /b", "GET /b,0,0,", "GET /b,7,y,")
    carried = carry(text, [new], entries=True)
    assert carried.text == (f"{text}{new.becomes}\n" if taken else text)
    assert (carried.newer, carried.refused) == ((), () if taken else (new,))


@pytest.mark.parametrize("was", ["GET /a,9,x,", "GET /b,0,0,"])
def test_a_line_with_more_columns_than_the_header_stays_out(was: str) -> None:
    text = "endpoint,duration_ms,measured_at,ignored_until\nGET /a,9,x,\n"
    entry = was.partition(",")[0]
    wide = Change("response-times", entry, was, f"{entry},7,y,,,")
    carried = carry(text, [wide], entries=True)
    assert (carried.text, carried.newer, carried.refused) == (text, (), (wide,))


def test_a_row_renewed_on_develop_is_newer_whatever_its_line_brings() -> None:
    text = "endpoint,duration_ms,measured_at,ignored_until\nGET /a,9,x,\n"
    carried = carry(text, [Change("response-times", "GET /a", "GET /a,8,w,", "GET /a,7,y,,,")], entries=True)
    assert (carried.text, carried.newer, carried.refused) == (text, ("GET /a",), ())


@pytest.mark.parametrize("becomes", ["\rGET /a,7,y,,900,", "\nGET /a,7,y,,900,", "", '"GET /a"b,7,y,', '"GET /a,7'])
@pytest.mark.parametrize("columns", ["", ",max_ms,max_reason"])
def test_a_line_that_is_not_one_readable_record_stays_out(becomes: str, columns: str) -> None:
    text = f"endpoint,duration_ms,measured_at,ignored_until{columns}\nGET /a,9,x,\n"
    for was in ("GET /a,9,x,", "GET /b,0,0,"):
        odd = Change("response-times", was.partition(",")[0], was, becomes)
        carried = carry(text, [odd], entries=True)
        assert (carried.text, carried.newer, carried.refused) == (text, (), (odd,))


@pytest.mark.parametrize(
    "line",
    [
        "GET /b,9,x,\r\r",
        "\rGET /b,9,x,",
        "GET /b,9,x,\x0b",
        "GET\x0b/b,9,x,",
        "GET\u2028/b,9,x,",
        '"GET /b,9,x,',
        '"GET /b",9,"x,',
        '"GET  /b" ,9,x,',
    ],
)
def test_a_line_nobody_can_read_names_the_row_whose_name_is_in_it(line: str) -> None:
    """Else the list would get a second line for the row. Nobody renewed it, so it is no newer one."""
    text = f"endpoint,duration_ms,measured_at,ignored_until\nGET /a,9,x,\n{line}\n"
    for was, entries in (("GET /b,0,0,", True), ("GET /b,0,0,", False), ("GET /b,8,w,", True)):
        new = Change("response-times", "GET /b", was, "GET /b,7,y,")
        carried = carry(text, [new], entries=entries)
        assert (carried.text, carried.newer, carried.refused, carried.unreadable) == (text, (), (), (new,))


@pytest.mark.parametrize("first", [True, False])
def test_a_readable_line_of_the_row_counts_before_one_nobody_can_read(first: bool) -> None:
    renewed, odd = "GET /b,9,x,", '"GET /b,9,x,'
    lines = [renewed, odd] if first else [odd, renewed]
    text = "\n".join(["endpoint,duration_ms,measured_at,ignored_until", *lines, ""])
    later = Change("response-times", "GET /b", "GET /b,8,w,", "GET /b,7,y,")
    carried = carry(text, [later], entries=True)
    assert (carried.text, carried.newer, carried.unreadable) == (text, ("GET /b",), ())
    same = Change("response-times", "GET /b", renewed, "GET /b,7,y,")
    carried = carry(text, [same], entries=True)
    assert (carried.text, carried.newer, carried.unreadable) == (text.replace(f"\n{renewed}", "\nGET /b,7,y,"), (), ())


ENDS = pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["LF", "CRLF"])
WIDTHS = pytest.mark.parametrize(
    ("columns", "fixed"), [("", ""), (",max_ms,max_reason", ",500,")], ids=["four columns", "six columns"]
)


@ENDS
@WIDTHS
@pytest.mark.parametrize("apart", [False, True])
@pytest.mark.parametrize("last", [True, False], ids=["ended", "open"])
def test_a_readable_line_names_only_its_own_row_whatever_ends_it(
    end: str, columns: str, fixed: str, apart: bool, last: bool
) -> None:
    """A row whose name begins like another one's enters beside it, a row that stands there is replaced or newer, and
    each line has the end of the list."""

    def text(*rows: str) -> str:
        head = f"endpoint,duration_ms,measured_at,ignored_until{columns}{end}"
        return head + (end * (1 + apart)).join(rows) + end * last

    held = [f"GET /a,9,x,{fixed}", f"GET /bc,9,x,{fixed}", f"GET /c,9,x,{fixed}"]
    first = Change("response-times", "GET /b", f"GET /b,0,0,{fixed}", f"GET /b,7,y,{fixed}")
    behind = Change("response-times", "GET /d", f"GET /d,0,0,{fixed}", f"GET /d,7,y,{fixed}")
    renewed = Change("response-times", "GET /c", held[2], f"GET /c,7,y,{fixed}")
    newer = Change("response-times", "GET /a", f"GET /a,8,w,{fixed}", f"GET /a,7,y,{fixed}")
    carried = carry(text(*held), [first, behind, renewed, newer], entries=True)
    assert carried.text == text(held[0], first.becomes, held[1], renewed.becomes, behind.becomes)
    assert (carried.newer, carried.refused, carried.unreadable) == (("GET /a",), (), ())


@ENDS
@pytest.mark.parametrize(
    ("columns", "fixed", "taken"),
    [
        ("", "", True),
        ("", ",500,", False),
        (",max_ms,max_reason", ",500,", True),
        (",max_ms,max_reason", "", False),
        (",max_ms,max_reason", ",,", False),
    ],
)
def test_the_header_says_the_columns_of_a_new_line_whatever_ends_it(
    end: str, columns: str, fixed: str, taken: bool
) -> None:
    text = f"endpoint,duration_ms,measured_at,ignored_until{columns}{end}"
    new = Change("response-times", "GET /b", f"GET /b,0,0,{fixed}", f"GET /b,7,y,{fixed}")
    carried = carry(text, [new], entries=True)
    assert carried.text == (f"{text}{new.becomes}{end}" if taken else text)
    assert (carried.newer, carried.refused, carried.unreadable) == ((), () if taken else (new,), ())


@ENDS
@WIDTHS
@pytest.mark.parametrize(
    "odd",
    [
        '"{}',
        "{}\r\r",
        "{}\x0b",
        "",
        "<<<<<<< HEAD",
        "endpoint,duration_ms",
        "endpoint,duration_ms,measured_at,ignored_until,max_ms",
        "endpoint,duration_ms,measured_at,ignored_until,max_reason,max_ms",
        "test,last_run,duration_seconds,cpu_cores,result,ignored_until",
        "\ufeff{}",
        "{},more",
    ],
    ids=["quote", "CR", "VT", "empty", "conflict", "two", "five", "other order", "other list", "BOM", "more"],
)
def test_below_a_header_that_is_none_of_the_list_nothing_is_entered(
    end: str, columns: str, fixed: str, odd: str
) -> None:
    header = odd.format(f"endpoint,duration_ms,measured_at,ignored_until{columns}")
    text = f"{header}{end}GET /a,9,x,{fixed}{end}GET /c,9,x,{fixed}{end}"
    new = Change("response-times", "GET /b", "GET /b,0,0,", "GET /b,7,y,")
    whole = Change("response-times", "GET /d", "GET /d,0,0,,500,", "GET /d,7,y,,500,")
    held = Change("response-times", "GET /a", f"GET /a,9,x,{fixed}", f"GET /a,7,y,{fixed}")
    later = Change("response-times", "GET /c", f"GET /c,8,w,{fixed}", f"GET /c,7,y,{fixed}")
    carried = carry(text, [new, whole, held, later], entries=True)
    assert (carried.text, carried.newer, carried.refused) == (text, ("GET /c",), ())
    assert carried.unreadable == (new, whole, held)


@ENDS
@WIDTHS
def test_a_new_line_whose_form_cannot_be_compared_stays_out(end: str, columns: str, fixed: str) -> None:
    """`lists.fields` reads a quote inside a field, but `lists.written` gives no form of such a line."""
    text = f"endpoint,duration_ms,measured_at,ignored_until{columns}{end}GET /a,9,x,{fixed}{end}"
    new = Change("response-times", "GET /b", f"GET /b,0,0,{fixed}", f'GET /b,7,y"z,{fixed}')
    assert lists.fields(new.becomes) is not None
    assert lists.written(new.becomes) is None
    carried = carry(text, [new], entries=True)
    assert (carried.text, carried.newer, carried.refused, carried.unreadable) == (text, (), (new,), ())


def test_a_line_nobody_can_read_leaves_the_rows_it_does_not_name_alone() -> None:
    odd = "x\ry,1\n"
    new = Change("test-results", "d", "d,0,0,", "d,1,2,pass")
    with_odd = LIST + odd
    assert carry(with_odd, [new], entries=True).text == with_odd + "d,1,2,pass\n"


def test_a_row_that_left_the_list_does_not_come_back() -> None:
    """It is named as gone, not as one with a newer value."""
    left = change("gone", "gone,pass", "gone,fail")
    for entries in (True, False):
        carried = carry(LIST, [left], entries=entries)
        assert (carried.text, carried.newer, carried.unreadable, carried.gone) == (LIST, (), (), (left,))


def test_a_row_that_never_ran_and_left_a_list_without_entries_does_not_come_back() -> None:
    new = change("gone", "gone,0,0,", "gone,1,2,pass")
    carried = carry(LIST, [new], entries=False)
    assert (carried.text, carried.newer, carried.gone) == (LIST, (), (new,))
