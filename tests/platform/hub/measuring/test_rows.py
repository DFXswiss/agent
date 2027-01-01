"""The changed rows of a measuring run in the lists of a newer head (`agent_hub.measuring.rows`)."""

from __future__ import annotations

from datetime import datetime

import pytest

from agent_hub.measuring import rules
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


@pytest.mark.parametrize(("good", "taken"), [(None, True), (True, False), (False, True)])
@pytest.mark.parametrize("named", ["500,", "900,It waits."])
def test_a_line_is_judged_by_the_maximum_it_gets(named: str, good: bool | None, taken: bool) -> None:
    """630 ms are over the 500 ms of the line on develop, whatever maximum the change names."""
    at = "2026-12-20T01:00:00Z"
    text = f"endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\nGET /a,9,{at},,500,\n"
    becomes = "GET /a,630,2026-12-27T01:00:00Z,"
    new = Change("response-times", "GET /a", f"GET /a,9,{at},,{named}", f"{becomes},{named}", good)
    carried = carry(text, [new], entries=False)
    assert carried.text == (text.replace(f"GET /a,9,{at},", becomes) if taken else text)
    assert carried.refused == (() if taken else (new,))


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


OLD, AT = "2026-12-20T01:00:00Z", "2026-12-27T01:00:00Z"
SOON, LATER = "2026-12-30T00:00:00Z", "2027-01-10T00:00:00Z"
FULL = TIME_HEAD.strip() + ",max_ms,max_reason"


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
        left = () if taken else (renewed,)
        unknown = has is None  # then the ignore alone keeps the line out, and it is named so
        assert (carried.refused, carried.moved) == (() if unknown else left, left if unknown else ())
        assert (carried.newer, carried.unreadable) == ((), ())
        assert [one.becomes for one in carried.entered] == ([f"{name},{AT},1.7,4,{becomes}"] if taken else [])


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
        assert rules.ignored(row) == (writes == SOON)
    # without entries nothing could bring it back, and a good run needs no such time
    if brings == "":
        carried = carry(text, [renewed], entries=False)
        kept = held.partition(",")[2]
        assert carried.entered[0].becomes == (renewed.becomes if name == "a" else f"{name},{AT},1.7,4,fail,{kept}")
    passed = change("a", renewed.was, f"a,{AT},1.7,4,pass,")
    assert carry(text, [passed], entries=True, ignored=ignored).entered[0].becomes == f"{name},{AT},1.7,4,pass,"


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
    renewed = Change("response-times", "GET /a", f"{old}500,", f"GET /a,630.0,{AT},{SOON},500,")
    text = end.join([FULL, old + maximum, ""])
    carried = carry(text, [renewed], entries=entries, ignored={"GET /a": datetime.fromisoformat(SOON)})
    assert carried.text == end.join([FULL, f"GET /a,630.0,{AT},{kept},{maximum}", ""])
    assert (carried.newer, carried.refused, carried.unreadable) == ((), (), ())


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


def test_a_row_that_never_ran_and_left_a_list_without_entries_does_not_come_back() -> None:
    new = change("gone", "gone,0,0,", "gone,1,2,pass")
    carried = carry(LIST, [new], entries=False)
    assert (carried.text, carried.newer, carried.gone) == (LIST, (), (new,))
