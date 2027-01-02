"""The changed rows of a measuring run in the lists of a newer head (`agent_hub.measuring.rows`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from math import inf

import pytest

from agent_hub.measuring import rows, rules
from agent_hub.measuring.store import Change
from agent_hub.pulls import lists

HEAD = "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n"
TIME_HEAD = "endpoint,duration_ms,measured_at,ignored_until\n"
LIST = HEAD + "a,fail\nb,pass\nc,pass\n"
OLD, AT = "2026-12-20T01:00:00Z", "2026-12-27T01:00:00Z"
SOON, LATER = "2026-12-30T00:00:00Z", "2027-01-10T00:00:00Z"
FULL = TIME_HEAD.strip() + ",max_ms,max_reason"
ENDED = datetime(2026, 12, 27, 5, tzinfo=UTC)
"""The end of the measuring run by the hub's clock, after its runs (`AT`)."""
carry = partial(rows.carry, ended=ENDED)


def change(entry: str, was: str, becomes: str) -> Change:
    return Change("test-results", entry, was, becomes)


def test_a_line_that_stands_as_it_was_is_replaced_where_it_stands() -> None:
    carried = carry(LIST, [change("a", "a,fail", "a,pass"), change("c", "c,pass", "c,fail")], entries=True)
    assert (carried.text, carried.newer) == (HEAD + "a,pass\nb,pass\nc,fail\n", ())


def test_a_row_renewed_on_develop_meanwhile_keeps_its_line_and_is_named() -> None:
    carried = carry(LIST, [change("b", "b,fail", "b,pass 1.2")], entries=True)
    assert (carried.text, carried.newer) == (LIST, ("b",))


@pytest.mark.parametrize("entries", [True, False])
@pytest.mark.parametrize("row", ["", "test,fail"], ids=["no row", "a row"])
@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_the_header_is_never_replaced(end: str, row: str, entries: bool) -> None:
    """Also for a test run with the name of its first column, whose own line is replaced as usual."""
    text = end.join([HEAD.strip(), "a,fail", *filter(None, [row]), ""])
    assert carry(text, [change("test", HEAD.strip(), "test,pass")], entries=entries).text == text
    if row:
        carried = carry(text, [change("test", row, "test,pass")], entries=entries)
        assert carried.text == text.replace(row, "test,pass")


@pytest.mark.parametrize(("judged", "taken"), [(630.0, True), (629.6, True), (0.0, False), (20.0, False), (inf, True)])
@pytest.mark.parametrize("named", ["500,", "900,It waits."])
def test_a_line_is_judged_by_the_maximum_it_gets(named: str, judged: float, taken: bool) -> None:
    """630 ms are over the 500 ms of the line on develop, whatever maximum the change names."""
    at = "2026-12-20T01:00:00Z"
    text = f"endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\nGET /a,9,{at},,500,\n"
    becomes = "GET /a,630,2026-12-27T01:00:00Z,"
    was = f"GET /a,9,{at},,{named}"
    new = Change("response-times", "GET /a", was, f"{becomes},{named}", judged)
    carried = carry(text, [new], entries=False)
    assert carried.text == (text.replace(f"GET /a,9,{at},", becomes) if taken else text)
    assert carried.refused == (() if taken else (new,))
    assert carried.entered == ((replace(new, becomes=f"{becomes},500,"),) if taken else ())


@pytest.mark.parametrize(
    ("reported", "written", "taken"),
    [
        (500.4, "500.0", False),
        (500.0, "500.4", False),
        (500.4, "500.6", True),
        (499.6, "500.0", True),
        (500.0, "500.0", True),
    ],
)
@pytest.mark.parametrize("held", [",500,", "", ",900,It waits."])
@pytest.mark.parametrize("entries", [True, False])
def test_a_rounded_duration_and_the_reported_one_are_on_one_side_of_the_maximum(
    reported: float, written: str, taken: bool, held: str, entries: bool
) -> None:
    """The line stands as it was or has another maximum on develop; where both are far below it, it always enters.
    Beside entries one over its maximum says the time of its own run."""
    for own in {",500,", held}:
        old, new = f"GET /a,10.0,{OLD},", f"GET /a,{written},{AT},"
        text = "\n".join([FULL, old + held, ""])
        change = Change("response-times", "GET /a", old + own, new + own, reported)
        carried = carry(text, [change], entries=entries)
        enters = taken or "900" in held
        ends = AT if entries and float(written) > 500 and "900" not in held else ""
        assert carried.text == ("\n".join([FULL, new + ends + held, ""]) if enters else text)
        assert carried.refused == (() if enters else (change,))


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
    assert (carried.text, carried.newer, carried.refused) == (text, (), ())
    assert carried.unreadable == (new, whole, held, later)  # nothing can be compared there, so no row is newer
    carried = carry(text, [new], entries=False)
    assert (carried.unreadable, carried.gone) == ((new,), ())  # nor has one left the list


@ENDS
@pytest.mark.parametrize(
    ("header", "was", "held", "becomes"),
    [
        (FULL, "", ",500,", ",500,"),  # the list got the columns of the maximum
        (FULL, "", ',900,"It waits, long."', ',900,"It waits, long."'),
        (FULL, ",500,", ",900,It waits.", ",900,It waits."),  # a person set another maximum
        (FULL, ",500,", "", ""),
        (TIME_HEAD.strip(), ",500,", "", ""),
    ],
)
def test_a_line_that_only_changed_around_its_run_gets_the_new_values_of_the_run(
    end: str, header: str, was: str, held: str, becomes: str
) -> None:
    old, new = f"GET /a,10.0,{OLD},", f"GET /a,11.0,{AT},"
    other = f"GET /b,20.0,{OLD},{held}"
    change = Change("response-times", "GET /a", old + was, new + was)
    carried = carry(end.join([header, old + held, other, ""]), [change], entries=True)
    assert carried.text == end.join([header, new + becomes, other, ""])
    assert (carried.newer, carried.refused, carried.unreadable, carried.gone) == ((), (), (), ())


@ENDS
@pytest.mark.parametrize("run", [f"10.0,{AT}", f"12.0,{OLD}", "0,0"])
def test_only_another_run_makes_a_response_time_newer_on_develop(end: str, run: str) -> None:
    text = f"{FULL}{end}GET /a,{run},,500,{end}"
    renewed = Change("response-times", "GET /a", f"GET /a,10.0,{OLD},", f"GET /a,11.0,{AT},")
    carried = carry(text, [renewed], entries=True)
    assert (carried.text, carried.newer) == (text, ("GET /a",))


@ENDS
@pytest.mark.parametrize(
    "run", [f"{AT},1.5,2,pass", f"{OLD},1.6,2,pass", f"{OLD},1.5,4,pass", f"{OLD},1.5,2,fail", "0,0,,"]
)
def test_only_another_run_makes_a_test_run_newer_on_develop(end: str, run: str) -> None:
    text = f'{HEAD.strip()}{end}"a",{run},{end}'
    carried = carry(text, [change("a", f"a,{OLD},1.5,2,pass,", f"a,{AT},1.7,2,pass,")], entries=True)
    assert (carried.text, carried.newer) == (text, ("a",))


def ends(until: str) -> dict[str, datetime]:
    """The ignore the row `a` has on develop with the entries of its list."""
    return {"a": datetime.fromisoformat(until)} if until else {}


@ENDS
@pytest.mark.parametrize(
    ("was", "held", "becomes", "kept"),
    [
        ("", "", "fail,", "fail,"),
        (SOON, SOON, f"fail,{SOON}", f"fail,{SOON}"),
        ("", SOON, "fail,", f"fail,{SOON}"),  # somebody set, extended or took back the one in the line
        (SOON, LATER, f"fail,{SOON}", f"fail,{LATER}"),
        (SOON, "", f"fail,{SOON}", "fail,"),
        ("", SOON, "pass,", "pass,"),  # a good result ends it
        (SOON, LATER, "pass,", "pass,"),
    ],
)
def test_the_ignore_of_such_a_line_without_entries_is_the_one_develop_has_now(
    end: str, was: str, held: str, becomes: str, kept: str
) -> None:
    """The name is written in another way, so the line is never the one from before. `becomes` and `kept` are the result
    with the ignore."""
    renewed = change("a", f"a,{OLD},1.5,2,pass,{was}", f"a,{AT},1.7,4,{becomes}")
    carried = carry(f'{HEAD.strip()}{end}"a",{OLD},1.5,2,pass,{held}{end}', [renewed], entries=False)
    assert carried.text == f'{HEAD.strip()}{end}"a",{AT},1.7,4,{kept}{end}'
    assert (carried.newer, carried.refused, carried.unreadable) == ((), (), ())


@pytest.mark.parametrize("name", ["a", '"a"'], ids=["as it was", "changed"])
@pytest.mark.parametrize("held", ["", SOON, LATER])
@pytest.mark.parametrize(
    ("has", "becomes", "taken"),
    [
        ("", "fail,", True),  # whatever the line says, an entry may have taken it back
        ("", f"fail,{SOON}", False),
        (SOON, f"fail,{SOON}", True),
        (SOON, f"fail,{LATER}", False),
        (LATER, f"fail,{SOON}", True),  # it lengthens none
        (SOON, "fail,", True),
        (SOON, "fail,soon", False),
        (LATER, "pass,", True),
        (None, "fail,", True),  # the hub does not know what the row has now
        (None, f"fail,{SOON}", False),
    ],
)
def test_beside_entries_no_line_enters_with_an_ignore_the_row_does_not_have(
    name: str, held: str, has: str | None, becomes: str, taken: bool
) -> None:
    """Neither one that stands as it was nor one that changed around its run."""
    renewed = change("a", f"a,{OLD},1.5,2,fail,{held}", f"a,{AT},1.7,4,{becomes}")
    for end in ("\n", "\r\n"):
        text = end.join([HEAD.strip(), f"{name},{OLD},1.5,2,fail,{held}", ""])
        carried = carry(text, [renewed], entries=True, ignored=None if has is None else ends(has))
        entered = end.join([HEAD.strip(), f"{name},{AT},1.7,4,{becomes}", ""])
        assert carried.text == (entered if taken else text)
        out = () if taken else (renewed,)
        kept_out = (out, ()) if has is not None else ((), out)  # a later run knows the list again
        assert (carried.newer, (carried.refused, carried.moved), carried.unreadable) == ((), kept_out, ())
        assert len(carried.entered) == taken


CAME = "2026-12-21T00:00:00Z"
"""An ignore that had come before the run."""


@pytest.mark.parametrize("name", ["a", '"a"'], ids=["as it was", "changed"])
@pytest.mark.parametrize(
    ("held", "has", "brings", "writes"),
    [
        ("pass,", "", "", AT),  # the good run alone ended what an older entry still says
        ("pass,", None, "", AT),  # also where the hub does not know the list: nothing hides then
        (f"fail,{OLD}", "", "", AT),  # the line before says it already, and its time goes with it
        (f"fail,{OLD}", OLD, OLD, AT),
        (f"fail,{OLD}", None, OLD, AT),
        ("pass,", SOON, "", ""),  # somebody ignored the row since, and the entry goes on saying so
        ("pass,", SOON, SOON, SOON),
        ("fail,", "", "", ""),  # nothing ended here
        (f"fail,{SOON}", "", "", ""),
        ("fail,", CAME, CAME, CAME),
    ],
)
def test_a_failure_in_place_of_a_good_run_brings_no_ended_ignore_back(
    name: str, held: str, has: str | None, brings: str, writes: str
) -> None:
    renewed = change("a", f"a,{OLD},1.5,2,{held}", f"a,{AT},1.7,4,fail,{brings}")
    ignored = None if has is None else ends(has)
    for end in ("\n", "\r\n"):
        text = end.join([HEAD.strip(), f"{name},{OLD},1.5,2,{held}", ""])
        carried = carry(text, [renewed], entries=True, ignored=ignored)
        assert carried.text == end.join([HEAD.strip(), f"{name},{AT},1.7,4,fail,{writes}", ""])
        row = lists.row_of("test-results", carried.entered[0].becomes)
        assert row is not None
        assert rules.ignored(row, ENDED) == (writes == SOON)
    # without entries nothing could bring it back, and a good run needs no such time
    if brings == "":
        carried = carry(text, [renewed], entries=False)
        kept = held.partition(",")[2]
        assert carried.entered[0].becomes == (renewed.becomes if name == "a" else f"{name},{AT},1.7,4,fail,{kept}")
    passed = change("a", renewed.was, f"a,{AT},1.7,4,pass,")
    assert carry(text, [passed], entries=True, ignored=ignored).entered[0].becomes == f"{name},{AT},1.7,4,pass,"


AHEAD = "2026-12-29T01:00:00Z"
"""The time of a run from a clock two days ahead of the hub's."""
END = f"{ENDED:%Y-%m-%dT%H:%M:%SZ}"


@pytest.mark.parametrize(
    ("held", "has", "brings", "writes"),
    [
        ("pass,", "", "", END),
        ("pass,", None, "", END),
        (f"fail,{OLD}", OLD, OLD, END),
        ("pass,", "2026-12-28T00:00:00Z", "", ""),  # an ignore in force, although it ends before the time of the run
        ("pass,", "2026-12-28T00:00:00Z", "2026-12-28T00:00:00Z", "2026-12-28T00:00:00Z"),
        ("pass,", "", "2026-12-28T00:00:00Z", None),  # one the row does not have
        ("fail,", "", "", ""),
    ],
)
def test_a_run_after_the_end_by_the_hubs_clock_says_that_end(
    held: str, has: str | None, brings: str, writes: str | None
) -> None:
    renewed = change("a", f"a,{OLD},1.5,2,{held}", f"a,{AHEAD},1.7,4,fail,{brings}")
    text = f"{HEAD}{renewed.was}\n"
    known = None if has is None else ends(has)
    for _ in range(2):  # a later pass writes the same
        carried = carry(text, [renewed], entries=True, ignored=known)
        assert carried.text == (text if writes is None else f"{HEAD}a,{AHEAD},1.7,4,fail,{writes}\n")
        assert len(carried.refused) == (writes is None)
    if not brings:
        alone = carry(text, [renewed], entries=False)
        assert alone.text == f"{HEAD}{renewed.becomes}\n"


def test_the_end_is_written_in_whole_seconds_and_in_utc() -> None:
    renewed = change("a", f"a,{OLD},1.5,2,pass,", f"a,{AHEAD},1.7,4,fail,")
    for ended in ("2026-12-27T05:00:00.987654+00:00", "2026-12-27T06:00:00.5+01:00"):
        carried = rows.carry(f"{HEAD}{renewed.was}\n", [renewed], entries=True, ended=datetime.fromisoformat(ended))
        assert carried.entered[0].becomes == renewed.becomes + END


@pytest.mark.parametrize(
    ("before", "maximum", "kept"),
    [
        ("185.5", "500,", ""),  # an overrun of the former 100 ms, within the maximum now
        ("630.0", "900,It waits.", ""),  # a person raised the maximum since
        ("630.0", "500,", SOON),
        ("5.0", "500,", SOON),  # never an overrun, so the ignore was given for what comes
    ],
)
def test_a_new_overrun_takes_no_ignore_of_one_the_row_has_left(before: str, maximum: str, kept: str) -> None:
    held = f"GET /a,{before},{OLD},{SOON},{maximum}"
    renewed = Change("response-times", "GET /a", f"GET /a,{before},{OLD},{SOON}", f"GET /a,950.0,{AT},{SOON}")
    carried = carry(f"{FULL}\n{held}\n", [renewed], entries=False)
    assert carried.text == f"{FULL}\nGET /a,950.0,{AT},{kept},{maximum}\n"


@pytest.mark.parametrize(("until", "kept"), [("", ""), (SOON, f",{SOON}")])
def test_a_line_from_before_the_ignore_keeps_its_columns_without_one(until: str, kept: str) -> None:
    renewed = Change("response-times", "GET /a", f"GET /a,10.0,{OLD},", f"GET /a,630.0,{AT},{until}")
    ignored = {"GET /a": datetime.fromisoformat(SOON)}
    carried = carry(f"{TIME_HEAD}GET /a,10.0,{OLD}\n", [renewed], entries=True, ignored=ignored)
    assert carried.text == f"{TIME_HEAD}GET /a,630.0,{AT}{kept}\n"


@ENDS
@pytest.mark.parametrize("entries", [True, False])
@pytest.mark.parametrize(("maximum", "kept"), [("900,It waits.", ""), ("600,It waits.", SOON)])
def test_the_maximum_develop_has_now_decides_whether_the_ignore_ends(
    end: str, entries: bool, maximum: str, kept: str
) -> None:
    """A person changed it while the run went on, so the new line was judged by another one."""
    old = f"GET /a,10.0,{OLD},{SOON},"
    renewed = Change("response-times", "GET /a", f"{old}500,", f"GET /a,630.0,{AT},{SOON},500,", 630.0)
    text = end.join([FULL, old + maximum, ""])
    carried = carry(text, [renewed], entries=entries, ignored={"GET /a": datetime.fromisoformat(SOON)})
    assert carried.text == end.join([FULL, f"GET /a,630.0,{AT},{kept},{maximum}", ""])
    assert (carried.newer, carried.refused, carried.unreadable) == ((), (), ())


@ENDS
@pytest.mark.parametrize("entries", [True, False])
@pytest.mark.parametrize(
    ("own", "held", "milliseconds", "same"),
    [
        (",10,", ",500,", "20.0", False),  # over the lower maximum, within that of develop
        (",10,", "", "20.0", False),  # a row without one has the default
        (",10,", ",500,", "630.0", True),
        (",900,It waits.", ",500,", "630.0", False),  # within the higher one, over that of develop
        (",900,It waits.", ",500,", "20.0", True),
        (",500,", ",900,It waits.", "630.0", False),
    ],
)
def test_below_another_maximum_only_a_reported_duration_changes_what_its_row_says(
    *, end: str, entries: bool, own: str, held: str, milliseconds: str, same: bool
) -> None:
    """`own` is the maximum of the VM's line and `held` that of develop's. Beside entries a run over the maximum says
    the time of its own run where it takes the place of a good one."""
    old, new = f"GET /a,10.0,{OLD},", f"GET /a,{milliseconds},{AT},"
    text = end.join([FULL, old + held, ""])
    ends = AT if entries and float(milliseconds) > (900 if "900" in held else 500) else ""
    for measured in (True, False):
        renewed = Change("response-times", "GET /a", old + own, new + own, float(milliseconds) if measured else None)
        carried = carry(text, [renewed], entries=entries)
        taken = measured or same
        assert carried.text == (end.join([FULL, new + ends + held, ""]) if taken else text)
        assert (carried.newer, carried.refused) == ((), () if taken else (renewed,))


@ENDS
@pytest.mark.parametrize(
    ("name", "header", "old", "new"),
    [
        ("test-results", HEAD.strip(), f"test,{OLD},1.5,2,fail,", f"test,{AT},1.7,2,pass,"),
        ("response-times", TIME_HEAD.strip(), f"endpoint,10.0,{OLD},", f"endpoint,11.0,{AT},"),
        ("response-times", FULL, f"endpoint,10.0,{OLD},,500,", f"endpoint,11.0,{AT},,500,"),
    ],
    ids=["tests", "four columns", "six columns"],
)
def test_the_header_is_no_row_also_for_one_named_like_its_first_column(
    end: str, name: str, header: str, old: str, new: str
) -> None:
    entry = header.partition(",")[0]
    quoted = f'"{entry}"'
    never = f"{entry},0,0,{',500,' if header == FULL else ''}"
    alone = end.join([header, ""])
    for entries in (True, False):
        for held in (old, old.replace(entry, quoted, 1)):  # as it was, and changed around its run
            text = end.join([header, held, ""])
            carried = carry(text, [Change(name, entry, old, new)], entries=entries)
            assert carried.text == end.join([header, held.partition(",")[0] + new.removeprefix(entry), ""])
            assert (carried.newer, carried.refused, carried.unreadable, carried.gone) == ((), (), (), ())
            carried = carry(text, [Change(name, entry, header, new)], entries=entries)
            assert (carried.text, carried.newer) == (text, (entry,))
        like = Change(name, entry, header, new)
        carried = carry(alone, [like], entries=entries)
        assert (carried.text, carried.newer, carried.gone) == (alone, (), (like,))
    carried = carry(alone, [Change(name, entry, never, new)], entries=True)
    assert (carried.text, carried.newer) == (end.join([header, new, ""]), ())


@ENDS
def test_such_a_line_follows_the_rules_of_every_other_one(end: str) -> None:
    """Nothing enters below another header, into a line without a known form, or from a line nobody can take apart; a
    row that stands twice has no line of its own."""
    old, new = f"GET /a,10.0,{OLD},", f"GET /a,11.0,{AT},"
    renewed = Change("response-times", "GET /a", old, new)
    for header, held in (("<<<<<<< HEAD", ",500,"), (FULL, ",500"), (FULL, ",500,why,more"), (FULL, ',5"0,')):
        text = end.join([header, old + held, ""])
        carried = carry(text, [renewed], entries=True)
        assert (carried.text, carried.newer, carried.refused, carried.unreadable) == (text, (), (), (renewed,))
    text = end.join([FULL, f"{old},500,", ""])
    for becomes in (f'"{new}', f'GET /a,1"1,{AT},', f"{new},500,why,more", "GET /a,11.0", ""):
        odd = Change("response-times", "GET /a", old, becomes)
        carried = carry(text, [odd], entries=True)
        assert (carried.text, carried.newer, carried.refused, carried.unreadable) == (text, (), (odd,), ())
    text = end.join([FULL, f"{old},500,", f"{old},900,", ""])
    carried = carry(text, [renewed], entries=True)
    assert (carried.text, carried.newer) == (text, ("GET /a",))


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


@pytest.mark.parametrize(
    "line", ["a,fail", "a,pass by hand", '"a",fail', ""], ids=["as it was", "newer", "changed", "no line"]
)
def test_a_row_an_entry_took_out_of_the_list_stays_gone_whatever_line_the_file_has(line: str) -> None:
    text = f"{HEAD}{line}\nb,pass\n" if line else f"{HEAD}b,pass\n"
    out, other = change("a", "a,fail" if line else "a,0,0,", "a,pass"), change("b", "b,pass", "b,fail")
    carried = carry(text, [out, other], entries=True, ignored={}, left={"a"})
    assert carried.text == text.replace("b,pass", "b,fail")
    assert (carried.newer, carried.refused, carried.gone, carried.entered) == ((), (), (out,), (other,))
    # a list without entries says it by its lines alone
    alone = carry(LIST, [change("a", "a,fail", "a,pass")], entries=False, left={"a"})
    assert (alone.text, alone.gone) == (LIST.replace("a,fail", "a,pass"), ())


def test_a_row_that_never_ran_and_left_a_list_without_entries_does_not_come_back() -> None:
    new = change("gone", "gone,0,0,", "gone,1,2,pass")
    carried = carry(LIST, [new], entries=False)
    assert (carried.text, carried.newer, carried.gone) == (LIST, (), (new,))
