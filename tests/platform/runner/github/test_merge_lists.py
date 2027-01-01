"""U-RUN-github: the merge of a generated list by its rows (ADR-3037, `agent_runner.github.merge_lists`): the same
result as the scripts of the lists, for every triple of rows of both lists, and no merge where the rows do not decide
it."""

from __future__ import annotations

import importlib.util
import itertools
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

from agent_runner.github import merge3, merge_lists

ROOT = Path(__file__).resolve().parents[4]
LABELS = merge3.Labels("feature", "main")
NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
SOON, LATER = "2027-01-02T00:00:00Z", "2027-01-09T00:00:00Z"
TESTS = "test,last_run,duration_seconds,cpu_cores,result,ignored_until"
TIMES = "endpoint,duration_ms,measured_at,ignored_until"
FULL = f"{TIMES},max_ms,max_reason"
TEST_ROWS = (
    "0,0,,,",
    f"0,0,,,{SOON}",
    "2026-12-24T10:00:00Z,1.000,1,pass,",
    "2026-12-24T10:00:00Z,2.000,1,fail,",
    f"2026-12-24T10:00:00Z,2.000,1,fail,{SOON}",
    f"2026-12-25T10:00:00Z,3.000,2,fail,{LATER}",
    "2026-12-25T10:00:00Z,4.000,2,pass,",
    "2026-12-25T10:00:00Z,4.000,2,,",
    "2999-01-01T00:00:00Z,5.000,2,pass,",
    f"2999-01-01T00:00:00Z,5.000,2,fail,{SOON}",
)
TIME_ROWS = (
    "0,0,",
    f"0,0,{SOON}",
    "12.5,2026-12-24T10:00:00.000Z,",
    f"640.2,2026-12-24T11:00:00.000Z,{SOON}",
    f"650.2,2026-12-25T10:00:00.125Z,{LATER}",
    "650.2,2026-12-25T10:00:00.125Z,",
    "9.1,2026-12-25T10:00:00.126Z,",
)
"""From the oldest measurement to the newest."""


def script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"merge_lists_{name}", ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def listed(header: str, *rows: str, blank: bool = True) -> str:
    return header + "\n" + ("\n\n" if blank else "\n").join(rows) + ("\n" if rows else "")


def marked(ours: str, old: str, theirs: str) -> str:
    """The whole file as one conflict, as `--resolve` of the scripts reads it."""
    return f"<<<<<<< ours\n{ours}||||||| old\n{old}=======\n{theirs}>>>>>>> theirs\n"


def merged(old: str | None, ours: str, theirs: str) -> str | None:
    answer = merge_lists.merge(None if old is None else old.encode(), ours.encode(), theirs.encode(), now=NOW)
    return None if answer is None else answer.decode()


def test_the_rows_of_the_test_runs_merge_as_their_script_does() -> None:
    results = script("last_test_results")
    for ours, old, theirs in itertools.product(TEST_ROWS, repeat=3):
        sides = [listed(TESTS, f"hub/a,{row}", f"hub/b,{TEST_ROWS[2]}") for row in (ours, old, theirs)]
        rows = results.resolved(marked(*sides), ["hub/a", "hub/b"], NOW)
        assert merged(sides[1], sides[0], sides[2]) == results.text_of(rows), (ours, old, theirs)


def test_a_run_one_side_set_back_stays_beside_a_conflict_of_another_row() -> None:
    """A revert brings the older run of its row back; the other side left that row alone and renewed another one."""
    results = script("last_test_results")
    early, late = TEST_ROWS[2], TEST_ROWS[6]
    old = listed(TESTS, f"hub/a,{late}", f"hub/b,{TEST_ROWS[0]}")
    back = listed(TESTS, f"hub/a,{early}", f"hub/b,{early}")
    on = listed(TESTS, f"hub/a,{late}", f"hub/b,{late}")
    want = listed(TESTS, f"hub/a,{early}", f"hub/b,{late}")
    for ours, theirs in ((back, on), (on, back)):
        assert merged(old, ours, theirs) == want
        assert results.text_of(results.resolved(marked(ours, old, theirs), ["hub/a", "hub/b"], NOW)) == want
        # without the ancestor nothing tells who changed the row, so the newer run stays
        assert merged(None, ours, theirs) == on
        shown = f"<<<<<<< ours\n{ours}=======\n{theirs}>>>>>>> theirs\n"
        assert results.text_of(results.resolved(shown, ["hub/a", "hub/b"], NOW)) == on


def test_a_run_of_the_future_never_hides_a_real_failure() -> None:
    """The parity test above holds the script to the same; a failure of the future stays, for it hides nothing."""
    ahead, failed = f"hub/a,{TEST_ROWS[8]}", f"hub/a,{TEST_ROWS[3]}"
    wrong, real, never = listed(TESTS, ahead), listed(TESTS, failed), listed(TESTS, f"hub/a,{TEST_ROWS[0]}")
    for old in (None, wrong, real, never):
        assert merged(old, wrong, real) == real
        assert merged(old, real, wrong) == real
    red = listed(TESTS, f"hub/a,{TEST_ROWS[9]}")
    passed = listed(TESTS, f"hub/a,{TEST_ROWS[2]}")
    assert merged(never, red, passed) == merged(never, passed, red) == red


def test_an_endpoint_one_side_measured_merges_as_its_script_does() -> None:
    """Both sides measured it: a value of production goes before a newer one of a test, and no row says which one is
    of production, so the session decides (`CONTRIBUTING.md`, "Priority 1 owner rules")."""
    times = script("response_times")
    names = ["POST /v1/a", "GET /v1/b"]

    def value(row: str) -> str:
        return row.rpartition(",")[0]

    left = 0
    for ours, old, theirs in itertools.product(TIME_ROWS, repeat=3):
        sides = [listed(TIMES, f"{names[0]},{row}", f"{names[1]},{TIME_ROWS[2]}") for row in (ours, old, theirs)]
        answer = merged(sides[1], sides[0], sides[2])
        if len({value(ours), value(old), value(theirs)}) == 3:
            assert answer is None, (ours, old, theirs)
            left += 1
        elif TIME_ROWS.index(old) <= min(TIME_ROWS.index(ours), TIME_ROWS.index(theirs)):
            rows = times.resolved(marked(*sides), names)
            assert answer == times.text_of(rows, header=TIMES.split(",")), (ours, old, theirs)
    assert left > 0


def test_an_older_value_one_side_entered_stays() -> None:
    """A side that puts an older value back, such as one of production, changed the row; the other side did not."""
    old, back = (listed(TIMES, f"GET /v1/a,{TIME_ROWS[at]}") for at in (6, 2))
    assert merged(old, back, old) == back
    assert merged(old, old, back) == back
    assert merged(None, old, back) is None
    assert merged(None, old, old) == old


@pytest.mark.parametrize("row", [TIME_ROWS[2], TIME_ROWS[4]])
def test_the_maximum_of_an_endpoint_merges_as_its_script_does(row: str) -> None:
    """The side that changed it stays, the lower one when both did; a side from before the columns says none."""
    times = script("response_times")
    names = ["POST /v1/a", "GET /v1/b"]
    kinds = (",500,", ",900,It waits.", ",2000,It waits longer.", ",50,")
    for ours, old, theirs in itertools.product(kinds, repeat=3):
        sides = [
            listed(FULL, f"{names[0]},{row}{maximum}", f"{names[1]},{TIME_ROWS[2]},500,")
            for maximum in (ours, old, theirs)
        ]
        want = times.text_of(times.resolved(marked(*sides), names))
        assert merged(sides[1], sides[0], sides[2]) == want, (ours, old, theirs)
    bare = listed(TIMES, f"{names[0]},{row}", f"{names[1]},{TIME_ROWS[2]}")
    high = listed(FULL, f"{names[0]},{row},900,It waits.", f"{names[1]},{TIME_ROWS[2]},500,")
    assert merged(bare, bare, high) == merged(bare, high, bare) == merged(high, bare, high) == high


def test_a_value_is_good_by_the_maximum_of_its_own_row() -> None:
    """One side ignored the old value, the other one measured 700 ms: that takes the ignored time back under a maximum
    of 900 ms and keeps it under the default."""
    old, new = "999.0,2026-12-24T10:00:00.000Z", "700.0,2026-12-25T10:00:00.000Z"
    for maximum, until in (("900,why", ""), ("500,", SOON)):
        before, ignored, after, want = (
            listed(FULL, f"GET /v1/a,{value},{time},{maximum}")
            for value, time in ((old, ""), (old, SOON), (new, ""), (new, until))
        )
        assert merged(before, ignored, after) == merged(before, after, ignored) == want


def test_two_lists_with_the_maxima_merge_by_their_rows() -> None:
    """Each side measured another endpoint: both values stay, and no row loses its maximum or its reason."""
    early, late = TIME_ROWS[2], TIME_ROWS[6]
    waits, plain = '900,"It waits, long."', "500,"

    def version(a: str, b: str) -> str:
        return listed(FULL, f"GET /v1/a,{a},{waits}", f"GET /v1/b,{b},{plain}", blank=False)

    old, ours, theirs = version(early, early), version(late, early), version(early, late)
    assert merged(old, ours, theirs) == merged(old, theirs, ours) == version(late, late)
    # both sides measured the same endpoint: the maxima decide nothing of it
    assert merged(old, ours, version("8.0,2026-12-26T10:00:00.000Z,", early)) is None


def test_the_maximum_of_an_endpoint_is_the_one_of_the_side_that_changed_it() -> None:
    """The lower one when both did; an ignored time beside it is merged as before."""

    def version(maximum: str, until: str = "") -> str:
        return listed(FULL, f"GET /v1/a,{TIME_ROWS[4].rpartition(',')[0]},{until},{maximum}")

    old, high, low = "500,", "2000,It waits.", "900,It waits."
    for ours, before, theirs, want in (
        (high, old, old, high),
        (old, old, high, high),
        (old, high, high, old),
        (high, old, low, low),
        (low, old, high, low),
        (",", high, high, high),  # an empty one says none, so the other side's stays
        (high, high, ",", high),
        (",", ",", ",", old),  # neither side says one, so the row gets the default
    ):
        assert merged(version(before), version(ours), version(theirs)) == version(want), (ours, before, theirs)
    assert merged(None, version(high), version(low)) == version(low)
    assert merged(version(old), version(high), version(old, SOON)) == version(high, SOON)


def test_a_side_from_before_the_maxima_takes_none_away() -> None:
    """A row only that side has gets the default."""
    row = TIME_ROWS[2]
    old = listed(TIMES, f"GET /v1/a,{row}")
    full = listed(FULL, f"GET /v1/a,{row},900,It waits.")
    more = listed(TIMES, f"GET /v1/a,{row}", f"GET /v1/b,{row}")
    want = listed(FULL, f"GET /v1/a,{row},900,It waits.", f"GET /v1/b,{row},500,")
    assert merged(old, full, more) == merged(old, more, full) == want


@pytest.mark.parametrize("wrong", ["0,why", "fast,", "-5,", "500", "500,why,more"])
def test_a_maximum_that_is_none_leaves_the_conflict(wrong: str) -> None:
    good, bad = (listed(FULL, f"GET /v1/a,{TIME_ROWS[2]},{maximum}") for maximum in ("500,", wrong))
    assert merged(good, good, bad) is None


@pytest.mark.parametrize("header", [TIMES, TIMES.removesuffix(",ignored_until")])
def test_a_row_with_a_maximum_below_a_header_without_it_leaves_the_conflict(header: str) -> None:
    """The merge would write the row without its maximum, and nobody would see it."""
    row = f"GET /v1/a,{TIME_ROWS[2]}"
    good = listed(header, row if header == TIMES else row.removesuffix(","))
    odd = listed(header, f"{row},900,It waits.")
    assert merged(good, good, good) == good
    assert merged(good, odd, good) is merged(good, good, odd) is merged(odd, good, good) is None
    assert merged(good, odd, listed(FULL, f"{row},900,It waits.")) is None


def test_rows_of_one_side_stay_and_a_removed_one_goes() -> None:
    kept, gone, mine, held = (f"hub/{name},{TEST_ROWS[2]}" for name in ("kept", "gone", "a", "z"))
    old = listed(TESTS, gone, kept)
    answer = merged(old, listed(TESTS, mine, kept), listed(TESTS, gone, kept, held))
    assert answer == listed(TESTS, mine, kept, held)
    # the other side renewed the removed row: nothing here can tell whether the test still exists
    renewed = f"hub/gone,{TEST_ROWS[6]}"
    assert merged(old, listed(TESTS, kept), listed(TESTS, renewed, kept)) is None
    assert merged(old, listed(TESTS, renewed, kept), listed(TESTS, kept)) is None
    # both sides added the file
    assert merged(None, listed(TESTS, mine), listed(TESTS, held)) == listed(TESTS, mine, held)


def test_the_order_of_the_endpoints_is_the_path_then_the_method() -> None:
    row = TIME_ROWS[2]
    ours, theirs = listed(TIMES, f"POST /v1/a,{row}"), listed(TIMES, f"GET /v1/b,{row}", f"GET /v1/a,{row}")
    want = listed(TIMES, f"GET /v1/a,{row}", f"POST /v1/a,{row}", f"GET /v1/b,{row}")
    assert merged(listed(TIMES), ours, theirs) == want


def test_the_form_of_the_file_stays() -> None:
    """Without blank lines and without the last column, as in a list from before them (ADR-2777)."""
    short = TESTS.removesuffix(",ignored_until")
    run = "2026-12-24T10:00:00Z,1.000,1,pass"
    ours, theirs = (listed(short, f"hub/{name},{run}", f"hub/m,{run}", blank=False) for name in ("a", "b"))
    old = listed(short, f"hub/m,{run}", blank=False)
    assert merged(old, ours, theirs) == listed(short, *(f"hub/{name},{run}" for name in ("a", "b", "m")), blank=False)
    # an ignored row has the column in such a file as well, and one side with the column gives it to every row
    red = f"hub/b,2026-12-24T10:00:00Z,1.000,1,fail,{SOON}"
    want = listed(short, f"hub/a,{run}", red, f"hub/m,{run}", blank=False)
    assert merged(old, ours, listed(short, red, f"hub/m,{run}", blank=False)) == want
    answer = merged(old, ours, listed(TESTS, f"hub/m,{run},", blank=False))
    assert answer == listed(TESTS, f"hub/a,{run},", f"hub/m,{run},", blank=False)


def test_a_row_without_a_maximum_gets_the_default_in_a_file_that_has_them() -> None:
    row = TIME_ROWS[2]
    old = listed(TIMES, f"GET /v1/a,{row}")
    ours = listed(FULL, f"GET /v1/a,{row},500,")
    theirs = listed(TIMES, f"GET /v1/a,{row}", f"GET /v1/b,{row}")
    want = listed(FULL, f"GET /v1/a,{row},500,", f"GET /v1/b,{row},500,")
    assert merged(old, ours, theirs) == want
    for wrong in ("0,why", "fast,", "-5,"):
        assert merged(ours, ours, listed(FULL, f"GET /v1/a,{row},{wrong}")) is None


@pytest.mark.parametrize("path", ["test-results.csv", "measurements/response-times.csv"])
def test_the_lists_of_this_repository_are_read_and_written_as_they_are(path: str) -> None:
    text = (ROOT / "docs" / "platform" / path).read_bytes()
    assert merge_lists.merge(text, text, text) == text


GOOD = listed(TESTS, f"hub/a,{TEST_ROWS[2]}")


@pytest.mark.parametrize(
    "other",
    [
        "",
        "a,b,c\n1,2,3\n",
        listed(TIMES, f"GET /v1/a,{TIME_ROWS[2]}"),
        listed(TESTS, "hub/a,2026-12-24T10:00:00Z,1.000"),
        listed(TESTS, "hub/a,yesterday,1.000,1,pass,"),
        listed(TESTS, "hub/a,2026-13-24T10:00:00Z,1.000,1,pass,"),
        listed(TESTS, "hub/a,2026-12-24T10:00:00Z,fast,1,pass,"),
        listed(TESTS, "hub/a,2026-12-24T10:00:00Z,-1,1,pass,"),
        listed(TESTS, "hub/a,2026-12-24T10:00:00Z,1.000,1,green,"),
        listed(TESTS, "hub/a,0,1.000,1,pass,"),
        listed(TESTS, "hub/a,2026-12-24T10:00:00Z,1.000,1,pass,soon"),
        listed(TESTS, f"hub/a,{TEST_ROWS[2]}", f"hub/a,{TEST_ROWS[6]}"),
        listed(TESTS, f'"hub/a"x,{TEST_ROWS[2]}'),
        GOOD.replace("\n", "\r\n"),
    ],
)
def test_a_version_that_is_no_such_list_leaves_the_conflict(other: str) -> None:
    assert merged(GOOD, GOOD, GOOD) == GOOD
    assert merged(GOOD, GOOD, other) is None
    assert merged(GOOD, other, GOOD) is None
    assert merged(other, GOOD, GOOD) is None


def test_a_time_of_another_form_leaves_the_conflict() -> None:
    good = listed(TIMES, f"GET /v1/a,{TIME_ROWS[2]}")
    for row in ("0,2026-12-24T10:00:00.000Z,", "1.5,0,", "1.5,2026-12-24T10:00:00Z,", "nan,2026-12-24T10:00:00.000Z,"):
        assert merged(good, good, listed(TIMES, f"GET /v1/a,{row}")) is None
    assert merge_lists.merge(good.encode(), good.encode(), b"\xff\xfe") is None


def test_only_a_conflict_of_the_lines_is_merged_by_rows() -> None:
    old, ours, theirs = (listed(TESTS, f"hub/a,{TEST_ROWS[at]}").encode() for at in (0, 2, 6))
    assert merge3.merge_text(old, ours, theirs, LABELS)[1] is True
    assert merge_lists.merge_text(old, ours, theirs, LABELS) == (theirs, False)
    # a clean merge of the lines and the conflict of any other file stay what they are
    assert merge_lists.merge_text(old, ours, old, LABELS) == (ours, False)
    other = (b"x = 1\n", b"x = 2\n", b"x = 3\n", LABELS)
    assert merge_lists.merge_text(*other) == merge3.merge_text(*other)
