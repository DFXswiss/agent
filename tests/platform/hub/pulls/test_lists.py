"""The lists of test runs and response times of the core repositories in the hub (ADR-2784, `agent_hub.pulls.lists`):
which files are read, what a file's rows become, and the pull reader's read of them on a real PostgreSQL with GitHub as
a double. No repository here is real."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.http import maximum
from agent_hub.measuring import plan, repositories, store
from agent_hub.measuring import told as measuring
from agent_hub.pulls import graphql, list_entries, lists, moves
from agent_hub.pulls.github_app import GraphQLAnswer, GraphQLIssue
from agent_hub.pulls.graphql import AnswerInvalid
from agent_hub.pulls.lists import NEVER, RUN, TESTS, TIMES, UNREADABLE, ListUnreadable, Row, Spec, Wanted
from agent_hub.pulls.reader import Reader
from agent_hub.pulls.redbranch import told as red_told
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.pulls.github_double import blob_id
from tests.platform.hub.pulls.test_pull_reader import (  # noqa: F401 - its fixtures
    NAME,
    Scene,
    entries,
    frames,
    key,
    meanwhile,
    pool,
    scene,
)
from tests.platform.hub.quiet import quiet

ROOT = Path(__file__).resolve().parents[4]
AT = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
TEST_HEADER = "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n"
TIME_HEADER = "endpoint,duration_ms,measured_at,ignored_until\n"
FULL_HEADER = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n"
TEST_PATH, TIME_PATH = "docs/test-results.csv", "docs/response-times.csv"
SHA = "a" * 40
ENTRY = "20261120T120000Z-0011aabb.csv"


# --- the files -----------------------------------------------------------------------------------------------------


def test_the_files_of_a_repository_follow_its_listed_branches() -> None:
    found = lists.specs("dfxswiss/invented", ("main", "staging", "develop"))
    assert [(spec.branch, spec.list, spec.path) for spec in found] == [
        ("develop", TESTS, TEST_PATH),
        ("develop", TIMES, TIME_PATH),
        ("staging", TESTS, TEST_PATH),
        ("staging", TIMES, TIME_PATH),
    ]
    assert found[0].expression == "refs/heads/develop:docs/test-results.csv"
    assert [spec.production for spec in found[:2]] == [None, "refs/heads/develop:docs/production-values.csv"]
    [own] = [spec for spec in lists.specs("DFXswiss/agent", ("develop",)) if spec.list == TIMES]
    assert own.production == "refs/heads/develop:docs/platform/measurements/production-values.csv"
    assert lists.specs("dfxswiss/invented", ("main",)) == ()
    assert lists.specs(None, ("develop",))[0].path == TEST_PATH


def test_the_two_lists_of_this_repository_are_read_whole() -> None:
    """The paths of `PATHS` and the forms of the parser are those of the files this repository keeps."""
    for spec in lists.specs("DFXswiss/agent", ("develop",)):
        folder = list_entries.held(ROOT / spec.path)
        text = lists.texts(spec.list, (ROOT / spec.path).read_text(encoding="utf-8"), folder)
        rows = lists.parse(spec.list, text)
        assert len(rows) > 100
        assert not [row.entry for row in rows if row.state == UNREADABLE or row.ignored_unreadable]


# --- the rows ------------------------------------------------------------------------------------------------------


def test_the_rows_of_a_list_of_test_runs() -> None:
    text = TEST_HEADER + (
        "a,2026-11-20T10:00:00Z,12.5,2,pass,\n"
        "\n"
        '"b, with a comma",2026-11-20T11:00:00+01:00,0.000,1,fail,2026-12-01T00:00:00Z\n'
        "c,0,0,,,\n"
        "d,0,0,,,soon\n"
        "old form,2026-11-20T10:00:00Z,1,1,pass\n"
    )
    assert lists.parse(TESTS, text) == (
        Row("a", RUN, AT, 12.5, 2, "pass"),
        Row("b, with a comma", RUN, AT, 0.0, 1, "fail", datetime(2026, 12, 1, tzinfo=UTC)),
        Row("c", NEVER),
        Row("d", NEVER, ignored_unreadable=True),
        Row("old form", RUN, AT, 1.0, 1, "pass"),
    )


@pytest.mark.parametrize(
    ("line", "row"),
    [
        ("a,yesterday,1,1,pass,", Row("a", UNREADABLE, cores=1, result="pass")),
        ("a,2026-11-20T10:00:00,1,1,pass,", Row("a", UNREADABLE, cores=1, result="pass")),
        ("a,0001-01-01T00:00:00+05:00,1,1,pass,", Row("a", UNREADABLE, cores=1, result="pass")),
        # a failed run without a readable time still says that it failed (`scripts/heavy_results_check.py`)
        ("a,,1,1,fail,", Row("a", UNREADABLE, cores=1, result="fail")),
        ("a,2026-11-20T10:00:00Z,1,1,maybe,", Row("a", UNREADABLE, AT, 1.0, 1)),
        ("a,2026-11-20T10:00:00Z,long,many,pass,", Row("a", RUN, AT, result="pass")),
        ("a,2026-11-20T10:00:00Z,nan,999999,pass,", Row("a", RUN, AT, result="pass")),
        ("a,2026-11-20T10:00:00Z,-1,1,pass,", Row("a", RUN, AT, cores=1, result="pass")),
        ("a,b", Row("a", UNREADABLE)),
        ("a,0,0,,,,", Row("a", UNREADABLE)),
        ("a,0,0,,,2026-13-01T00:00:00Z", Row("a", NEVER, ignored_unreadable=True)),
        # no time and no result: never run, whatever the other columns hold
        ("a,0,0,0,,2026-12-01T00:00:00Z", Row("a", NEVER, ignored_until=datetime(2026, 12, 1, tzinfo=UTC))),
        ("a,,,,,", Row("a", NEVER)),
        ("a,0,0,0,pass,", Row("a", UNREADABLE, cores=0, result="pass")),
    ],
)
def test_a_test_row_out_of_form_is_kept_and_named(line: str, row: Row) -> None:
    assert lists.parse(TESTS, TEST_HEADER + line + "\n") == (row,)


def test_the_rows_of_a_list_of_response_times() -> None:
    text = "endpoint,duration_ms,measured_at\n" + (
        "GET /a,12.34,2026-11-20T10:00:00Z\nGET /b,0,0\nGET /c,x,2026-11-20T10:00:00Z\nGET /d,5,0\n"
        "GET /e,120,2026-11-20T10:00:00Z,2026-12-01T00:00:00Z\nGET /f,,\n"
    )
    assert lists.parse(TIMES, text) == (
        Row("GET /a", RUN, AT, 12.34),
        Row("GET /b", NEVER),
        Row("GET /c", UNREADABLE),
        Row("GET /d", UNREADABLE),
        Row("GET /e", RUN, AT, 120.0, ignored_until=datetime(2026, 12, 1, tzinfo=UTC)),
        Row("GET /f", NEVER),
    )


def test_a_row_names_its_maximum_and_one_from_before_none() -> None:
    """The six columns of the owner's rule of 2026-12-30, beside the forms from before it; a row with another number of
    fields is named as unreadable."""
    header = ",".join(lists.HEADERS[TIMES]) + "\n"
    assert header == "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n"
    text = header + (
        "GET /a,12.34,2026-11-20T10:00:00Z,,500,\n"
        'GET /b,900,2026-11-20T10:00:00Z,2026-12-01T00:00:00Z,1000,"It waits, by its nature."\n'
        "GET /c,0,0,,fast,\nGET /d,0,0,\nGET /e,0,0,,500\nGET /f,0,0,,500,why,more\n"
    )
    assert lists.parse(TIMES, text) == (
        Row("GET /a", RUN, AT, 12.34, maximum=500.0),
        Row("GET /b", RUN, AT, 900.0, ignored_until=datetime(2026, 12, 1, tzinfo=UTC), maximum=1000.0),
        Row("GET /c", NEVER),
        Row("GET /d", NEVER),
        Row("GET /e", UNREADABLE),
        Row("GET /f", UNREADABLE),
    )
    with pytest.raises(ListUnreadable):
        lists.parse(TIMES, header.replace(",max_reason", "") + "GET /a,0,0,,500\n")


@pytest.mark.parametrize("header", [TIME_HEADER, "endpoint,duration_ms,measured_at\n"])
def test_a_row_with_a_maximum_below_a_header_without_it_is_unreadable(header: str) -> None:
    text = header + "GET /a,0,0,,500,\nGET /b,0,0,\nGET /c,0,0\n"
    assert lists.parse(TIMES, text) == (Row("GET /a", UNREADABLE), Row("GET /b", NEVER), Row("GET /c", NEVER))


def test_an_entry_renews_a_row_of_a_list_with_the_maxima() -> None:
    """An entry names no maximum: the row keeps the one of the file, and a row only an entry has gets none."""
    text = FULL_HEADER + "GET /a,0,0,,900,It waits.\n"
    entry = "00000000,2026-11-20T10:00:00Z,12.5,,GET /a\n00000000,2026-11-20T10:00:00Z,7,,GET /b\n"
    found = lists.texts(TIMES, text, {ENTRY: entry})
    assert found == FULL_HEADER + (
        "GET /a,12.5,2026-11-20T10:00:00Z,,900,It waits.\nGET /b,7,2026-11-20T10:00:00Z,,,\n"
    )
    assert lists.parse(TIMES, found) == (Row("GET /a", RUN, AT, 12.5, maximum=900.0), Row("GET /b", RUN, AT, 7.0))


@pytest.mark.parametrize(("header", "fixed"), [(TIME_HEADER, ""), (FULL_HEADER, ",900,It waits.")])
def test_a_list_with_crlf_has_the_rows_of_the_one_with_lf(header: str, fixed: str) -> None:
    """A single line comes without its end (`lists.fields`), so with one it is none the hub reads."""
    line = f"GET /a,5,2026-11-20T10:00:00Z,{fixed}"
    entry = {ENTRY: "00000000,2026-11-20T11:00:00Z,7,,GET /b\n"}
    text = f"{header}{line}\n"
    ended = text.replace("\n", "\r\n")
    row = Row("GET /a", RUN, AT, 5.0, maximum=900.0 if fixed else None)
    assert lists.parse(TIMES, ended) == lists.parse(TIMES, text) == (row,)
    assert lists.texts(TIMES, ended, entry) == lists.texts(TIMES, text, entry)
    crlf = {name: one.replace("\n", "\r\n") for name, one in entry.items()}
    assert lists.texts(TIMES, ended, crlf) == lists.texts(TIMES, text, entry)
    assert lists.row_of(TIMES, line) == row
    for end in ("\r\n", "\r", "\n"):
        read = (lists.one_line(line + end), lists.fields(line + end), lists.written(line + end))
        assert (*read, lists.row_of(TIMES, line + end)) == (False, None, None, None)


def test_a_row_that_stands_twice_is_unreadable() -> None:
    assert lists.parse(TIMES, TIME_HEADER + "GET /a,0,0,\nGET /a,1,2026-11-20T10:00:00Z,\n") == (
        Row("GET /a", UNREADABLE),
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "endpoint,duration_ms\nGET /a,1\n",
        FULL_HEADER.replace(",max_reason", "") + "GET /a,0,0,,500\n",
        FULL_HEADER.replace("max_ms,max_reason", "max_reason,max_ms") + "GET /a,0,0,,,500\n",
        TIME_HEADER + ",1,0,\n",
        TIME_HEADER + "GET /\x00,1,0,\n",
        TIME_HEADER + "x" * 1025 + ",1,0,\n",
        TIME_HEADER + '"GET /a"b,0,0,\n',
    ],
    ids=["empty", "header", "five columns", "other order", "no name", "nul", "name too long", "quote"],
)
def test_a_file_out_of_form_is_refused_as_a_whole(text: str) -> None:
    with pytest.raises(ListUnreadable) as refused:
        lists.parse(TIMES, text)
    assert refused.value.code == "unreadable"


@pytest.mark.parametrize(
    ("name", "line", "known"),
    [
        (TIMES, FULL_HEADER, True),
        (TIMES, TIME_HEADER, True),
        (TIMES, "endpoint,duration_ms,measured_at\n", True),
        (TIMES, '"endpoint",duration_ms,measured_at\n', True),
        (TESTS, TEST_HEADER, True),
        (TESTS, TIME_HEADER, False),
        (TIMES, FULL_HEADER.replace("max_ms,max_reason", "max_reason,max_ms"), False),
        (TIMES, FULL_HEADER.replace(",max_reason", ""), False),
        (TIMES, "endpoint,duration_ms\n", False),
        (TIMES, "<<<<<<< HEAD\n", False),
        (TIMES, "\ufeff" + TIME_HEADER, False),
        (TIMES, "\n", False),
    ],
)
def test_a_line_is_a_header_of_the_list_where_the_file_is_one(name: str, line: str, known: bool) -> None:
    columns = lists.header(name, line.rstrip("\n"))
    assert (columns is not None) == known
    if known:
        assert (columns, lists.parse(name, line)) == (tuple(line.strip().replace('"', "").split(",")), ())
    else:
        with pytest.raises(ListUnreadable):
            lists.parse(name, line)


@pytest.mark.parametrize(
    ("line", "fields", "written"),
    [
        ("a,,b", ("a", "", "b"), ("a", "", "b")),
        (",a,", ("", "a", ""), ("", "a", "")),
        ('"a, ""b""",,"5"', ('a, "b"', "", "5"), ('"a, ""b"""', "", '"5"')),
        ('a"b,5', ('a"b', "5"), None),  # a quote no writer leaves so: readable, but its form is not compared
        ('"a"b,5', None, None),
        ('"a,5', None, None),
        ("", None, None),
        ("\ra,5", None, None),
        ("a,5\r", None, None),
        ("a,5\nb,6", None, None),
        ('"a\nb",5', None, None),
        ("a\u2028b,5", None, None),
        ("a\tb,5", None, None),
    ],
)
def test_a_single_line_is_read_as_the_file_is(
    line: str, fields: tuple[str, ...] | None, written: tuple[str, ...] | None
) -> None:
    assert (lists.fields(line), lists.written(line)) == (fields, written)


@pytest.mark.parametrize(
    "line",
    ["GET /a,5,2026-11-20T10:00:00Z,,900,why", '"GET /a, b",0,0,', "GET /a,x,0,", "GET /a,0,0,,1,2,3", ",0,0,"],
)
def test_the_row_of_a_line_is_the_one_of_the_file(line: str) -> None:
    try:
        [row] = lists.parse(TIMES, FULL_HEADER + line)
    except ListUnreadable:
        assert lists.row_of(TIMES, line) is None
    else:
        assert lists.row_of(TIMES, line) == row


def test_a_long_name_holds_no_other_row_back() -> None:
    """A name no repair can take (over 200 bytes) is kept with every row beside it."""
    long = "GET /" + "x" * 1019
    assert lists.parse(TIMES, TIME_HEADER + f"GET /a,0,0,\n{long},0,0,\nGET /b,0,0,\n") == (
        Row("GET /a", NEVER),
        Row(long, NEVER),
        Row("GET /b", NEVER),
    )


def test_a_file_with_too_many_rows_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lists, "MAX_ROWS", 2)
    assert len(lists.parse(TIMES, TIME_HEADER + "a,0,0,\nb,0,0,\n")) == 2
    with pytest.raises(ListUnreadable) as refused:
        lists.parse(TIMES, TIME_HEADER + "a,0,0,\nb,0,0,\nc,0,0,\n")
    assert refused.value.code == "too_large"
    with pytest.raises(ListUnreadable) as repeated:  # the rows count, not their names
        lists.parse(TIMES, TIME_HEADER + "a,0,0,\n" * 3)
    assert repeated.value.code == "too_large"


def test_a_text_github_cut_or_did_not_give_is_refused() -> None:
    """Also when the part that came is a list in order."""
    row, entry = TIME_HEADER + "GET /a,0,0,\n", {ENTRY: "00000000,2026-11-20T10:00:00Z,7,,GET /b\n"}
    assert lists.read(TIMES, row, entry, "", cut=False) == (Row("GET /a", NEVER), Row("GET /b", RUN, AT, 7.0))
    for text, cut, code in ((row, True, "too_large"), (None, True, "too_large"), (None, False, "unreadable")):
        with pytest.raises(ListUnreadable) as refused:
            lists.read(TIMES, text, entry, "", cut=cut)
        assert refused.value.code == code


# --- the queries ---------------------------------------------------------------------------------------------------


def test_the_queries_ask_the_blob_ids_and_the_contents() -> None:
    query = graphql.reconcile_query(1, 2)
    assert "$branch0: String!, $list0: String!, $list1: String!, $entries0: String!, $entries1: String!" in query
    assert "entries1: object(expression: $entries1) @include(if: $first) { oid }" in query
    assert "list1: object(expression: $list1) @include(if: $first) { oid }" in query
    assert "list0" not in graphql.reconcile_query(1)
    assert "production" not in query
    query = graphql.reconcile_query(1, 2, production=[1])
    assert "$entries1: String!, $production1: String!" in query
    assert "production1: object(expression: $production1) @include(if: $first) { oid }" in query
    assert "production0" not in query
    content = graphql.lists_query(2)
    assert "rateLimit { remaining resetAt }" in content
    assert "$list0: GitObjectID!, $list1: GitObjectID!" in content
    assert "list1: object(oid: $list1) { ... on Blob { isTruncated text } }" in content
    assert "entries" not in content
    content = graphql.lists_query(2, [1])
    assert "$list1: GitObjectID!, $entries1: GitObjectID!" in content
    tree = "{ ... on Tree { entries { name object { ... on Blob { isTruncated text } } } } }"
    assert f"entries1: object(oid: $entries1) {tree}" in content
    assert "production" not in content
    content = graphql.lists_query(2, [1], [1])
    assert "$production1: GitObjectID!, $entries1: GitObjectID!" in content
    assert "production1: object(oid: $production1) { ... on Blob { isTruncated text } }" in content


def test_the_contents_of_an_answer() -> None:
    def answer(blob: Any) -> GraphQLAnswer:
        return GraphQLAnswer({"repository": {"list0": blob}})

    assert graphql.parse_lists(answer({"isTruncated": False, "text": "x"}), 1) == (graphql.ListText("x"),)
    assert graphql.parse_lists(answer({"isTruncated": True, "text": "x"}), 1) == (graphql.ListText("x", cut=True),)
    assert graphql.parse_lists(answer({"isTruncated": False, "text": None}), 1) == (graphql.ListText(None),)
    assert graphql.parse_lists(answer({}), 1) == (graphql.ListText(None),)  # a directory
    assert graphql.parse_lists(answer(None), 1) == (None,)
    for wrong in ({"text": "x"}, {"isTruncated": False, "text": 5}):
        with pytest.raises(AnswerInvalid):
            graphql.parse_lists(answer(wrong), 1)


def test_the_entries_of_an_answer() -> None:
    def answer(*files: Any, tree: bool = True) -> GraphQLAnswer:
        found = {"entries": list(files)} if tree else None
        return GraphQLAnswer({"repository": {"list0": {"isTruncated": False, "text": "x"}, "entries0": found}})

    note = {"name": "README.md", "object": {"isTruncated": True, "text": "about"}}
    file = {"name": "a.csv", "object": {"isTruncated": False, "text": "1"}}
    cut = {"name": "b.csv", "object": {"isTruncated": True, "text": "2"}}
    assert graphql.parse_lists(answer(note, file), 1, [0]) == (graphql.ListText("x", entries={"a.csv": "1"}),)
    assert graphql.parse_lists(answer(file, cut), 1, [0]) == (
        graphql.ListText("x", True, {"a.csv": "1", "b.csv": "2"}),
    )
    assert graphql.parse_lists(answer(tree=False), 1, [0]) == (None,)
    file_there = GraphQLAnswer({"repository": {"list0": {"isTruncated": False, "text": "x"}, "entries0": {}}})
    assert graphql.parse_lists(file_there, 1, [0]) == (graphql.ListText("x"),)
    for none in ({}, None, {"isTruncated": False, "text": None}):  # a folder, a file that is no text
        assert graphql.parse_lists(answer(file, {"name": "b.csv", "object": none}), 1, [0]) == (graphql.ListText(None),)
    with pytest.raises(AnswerInvalid):
        graphql.parse_lists(answer({"name": "a.csv", "object": {"isTruncated": False, "text": 5}}), 1, [0])


def test_the_values_of_production_of_an_answer() -> None:
    whole = {"isTruncated": False, "text": "x"}

    def found(beside: Any, *issues: GraphQLIssue) -> tuple[graphql.ListText | None, ...]:
        data = {"repository": {"list0": whole, "entries0": {"entries": []}, "production0": beside}}
        return graphql.parse_lists(GraphQLAnswer(data, issues), 1, [0], [0])

    assert found({"isTruncated": False, "text": "y"}) == (graphql.ListText("x", production="y"),)
    assert found({"isTruncated": True, "text": "y"}) == (graphql.ListText("x", True, production="y"),)
    assert found(None) == (None,)  # another one is there by now: the list is asked for again
    assert found({}) == found({"isTruncated": False, "text": None}) == (graphql.ListText(None),)
    assert found(whole, GraphQLIssue("INTERNAL", ("repository", "production0", "text"))) == (None,)


@pytest.mark.parametrize("none", [None, {"isTruncated": False, "text": None}], ids=["no object", "no text"])
def test_a_part_of_a_list_github_failed_to_read_is_no_unreadable_one(none: Any) -> None:
    whole = {"isTruncated": False, "text": "x"}
    tree = {"entries": [{"name": "a.csv", "object": none}]}
    data = {"repository": {"list0": whole, "entries0": tree, "list1": whole, "list2": {**whole, "text": None}}}
    healthy = graphql.ListText("x")
    for path, found in (
        (("repository", "entries0", "entries", 0, "object"), (None, healthy, graphql.ListText(None))),
        (("repository", "list2", "text"), (graphql.ListText(None), healthy, None)),
        ((), (None, healthy, None)),  # GitHub does not say which part
    ):
        answer = GraphQLAnswer(data, (GraphQLIssue("INTERNAL", path),))
        assert graphql.parse_lists(answer, 3, [0]) == found
    broken = GraphQLAnswer(
        {"repository": {"list0": whole, "entries0": {"entries": None}, "list1": whole}},
        (GraphQLIssue("INTERNAL", ("repository", "entries0", "entries")),),
    )
    assert graphql.parse_lists(broken, 2, [0]) == (None, healthy)


def test_a_file_and_its_folder_have_one_id() -> None:
    assert (lists.identity(None, SHA), lists.identity(SHA, None)) == (None, SHA)
    both = lists.identity(SHA, "b" * 40)
    assert both is not None
    assert re.fullmatch(r"[0-9a-f]{40}", both)
    assert both not in (SHA, lists.identity(SHA, "c" * 40), lists.identity("c" * 40, "b" * 40))
    # the values of production say something only of a list with entries
    assert lists.identity(SHA, None, "d" * 40) == SHA
    assert lists.identity(SHA, "b" * 40, "d" * 40) not in (both, lists.identity(SHA, "b" * 40, "e" * 40))


def test_entries_out_of_form_refuse_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    for folder in ({"other.csv": ""}, {ENTRY: "a,b\n"}, {ENTRY: '"'}):
        with pytest.raises(ListUnreadable, match="unreadable"):
            lists.texts(TIMES, TIME_HEADER, folder)
    with pytest.raises(ListUnreadable, match="unreadable"):
        lists.texts(TIMES, TIME_HEADER, {ENTRY: ""}, '"')
    monkeypatch.setattr(lists, "MAX_FILES", 0)
    with pytest.raises(ListUnreadable, match="too_large"):
        lists.texts(TIMES, TIME_HEADER, {ENTRY: ""})


# --- the reader ----------------------------------------------------------------------------------------------------


@pytest.fixture
def held(scene: Scene) -> Scene:  # noqa: F811 - the fixture of the reader's tests
    scene.github.repos[NAME].files = {
        ("develop", TEST_PATH): TEST_HEADER + "a,2026-11-20T10:00:00Z,12.5,2,pass,\nb,0,0,,,\n",
        ("develop", TIME_PATH): TIME_HEADER + "GET /a,12,2026-11-20T10:00:00Z,\n",
        ("staging", TEST_PATH): TEST_HEADER + "a,2026-11-20T10:00:00Z,12.5,2,fail,\n",
    }
    return scene


def _files(scene: Scene) -> dict[tuple[str, str], tuple[Any, ...]]:  # noqa: F811
    rows = scene.writer.execute(
        "SELECT branch, list, seen_sha, seen_at, blob_sha, written_at, refused_sha, refused FROM hub.core_list"
    ).fetchall()
    return {(row[0], row[1]): tuple(row[2:]) for row in rows}


def _failed(scene: Scene) -> dict[tuple[str, str], datetime | None]:  # noqa: F811
    """Since when GitHub fails on each file."""
    rows = scene.writer.execute("SELECT branch, list, failed_at FROM hub.core_list").fetchall()
    return {(row[0], row[1]): row[2] for row in rows}


def _rows(scene: Scene, branch: str, name: str) -> list[tuple[Any, ...]]:  # noqa: F811
    return scene.writer.execute(
        "SELECT entry, state, at, duration, cores, result, gone_at FROM hub.core_list_row"
        " WHERE branch = %s AND list = %s ORDER BY entry",
        (branch, name),
    ).fetchall()


def test_the_first_pass_reads_every_list_with_one_query(held: Scene) -> None:
    held.run()
    assert held.operations() == ["reconcile", "pull", "pull", "pull", "lists"]
    assert held.github.queries[0][1]["list0"] == "refs/heads/develop:docs/test-results.csv"
    assert len([name for name in held.github.queries[-1][1] if name.startswith("list")]) == 3
    text = held.github.repos[NAME].files[("develop", TEST_PATH)]
    files = _files(held)
    assert files[("develop", TESTS)] == (blob_id(text), FIXED_NOW, lists.mark(blob_id(text)), FIXED_NOW, None, None)
    assert files[("staging", TIMES)] == (None, FIXED_NOW, None, None, None, None)  # the branch keeps no such list
    assert _rows(held, "develop", TESTS) == [
        ("a", "run", AT, 12.5, 2, "pass", None),
        ("b", "never", None, None, None, None, None),
    ]
    assert _rows(held, "staging", TESTS) == [("a", "run", AT, 12.5, 2, "fail", None)]
    heads = "SELECT count(*) FROM hub.core_branch WHERE head_sha = lists_sha AND name IN ('develop', 'staging')"
    assert held.one(heads) == (2,)  # the commits these files belong to


def _limits(scene: Scene) -> list[tuple[Any, ...]]:  # noqa: F811
    return scene.writer.execute(
        "SELECT entry, duration, maximum FROM hub.core_list_row WHERE branch = 'develop' AND list = %s ORDER BY entry",
        (TIMES,),
    ).fetchall()


def test_a_list_of_another_repository_with_its_maxima_is_taken_over(held: Scene) -> None:
    """With the six columns the hub keeps the maximum of each row, also one that changes alone; with the four from
    before, none."""
    files, header = held.github.repos[NAME].files, ",".join(lists.HEADERS[TIMES]) + "\n"
    held.run()
    assert _limits(held) == [("GET /a", 12.0, None)]
    rows = 'GET /a,12,2026-11-20T10:00:00Z,,500,\nGET /b,700,2026-11-20T10:00:00Z,,{},"It waits, by its nature."\n'
    for limit in ("900", "800"):
        files["develop", TIME_PATH] = header + rows.format(limit)
        held.run(300)
        assert _limits(held) == [("GET /a", 12.0, 500.0), ("GET /b", 700.0, float(limit))]
    seen, _, written, _, refused, _ = _files(held)["develop", TIMES]
    assert (written, refused) == (lists.mark(seen), None)


def _read_again() -> str:
    """The statement of the migration that has the lists of response times read again."""
    text = (ROOT / "src/agent_hub/db/migrations/20261230141308_core_list_maximum.sql").read_text(encoding="utf-8")
    [statement] = re.findall(r"^UPDATE [^;]*;$", text, re.MULTILINE)
    return str(statement)


def test_the_migration_of_the_maxima_has_a_refused_list_read_again(held: Scene) -> None:
    files = held.github.repos[NAME].files
    files["develop", TIME_PATH], files["develop", TEST_PATH] = "no list\n", "no list\n"
    held.run()
    assert [_files(held)["develop", kind][5] for kind in (TIMES, TESTS)] == ["unreadable"] * 2
    held.writer.execute(_read_again())
    assert [_files(held)["develop", kind][5] for kind in (TIMES, TESTS)] == [None, "unreadable"]
    held.run(300)
    assert held.operations().count("lists") == 2
    assert _files(held)["develop", TIMES][5] == "unreadable"  # it is no list for this hub either


def test_the_migration_has_a_list_the_hub_before_held_read_again(held: Scene) -> None:
    """A hub that took the six columns over without the maxima holds the file: unchanged, it is read no more, and every
    row would be judged by the default."""
    held.github.repos[NAME].files["develop", TIME_PATH] = (
        ",".join(lists.HEADERS[TIMES]) + '\nGET /a,12,2026-11-20T10:00:00Z,,900,"It waits, by its nature."\n'
    )
    held.run()
    held.writer.execute("UPDATE hub.core_list_row SET maximum = NULL WHERE list = %s", (TIMES,))
    before = _files(held)
    held.run(300)
    assert held.operations().count("lists") == 1
    assert _limits(held) == [("GET /a", 12.0, None)]
    held.writer.execute(_read_again())
    seen, seen_at, *_ = before["develop", TIMES]
    assert _files(held) == before | {("develop", TIMES): (seen, seen_at, None, None, None, None)}
    assert _limits(held) == [("GET /a", 12.0, None)]  # the rows stay until the file is read
    held.run(300)
    assert held.operations().count("lists") == 2
    assert _limits(held) == [("GET /a", 12.0, 900.0)]
    after, read = _files(held), lists.mark(seen)
    assert after["develop", TIMES] == (seen, seen_at, read, FIXED_NOW + timedelta(seconds=600), None, None)
    assert after["develop", TESTS] == before["develop", TESTS]


def test_a_refused_branch_keeps_no_list_of_the_same_answer(held: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reconciliation answered before a delivered push of `develop` writes neither that branch's head nor the blob
    IDs of its lists it was answered with the older head (`store.BranchWritten.older`): `lists_sha` and the lists stay
    of the same answer, and the branch's next read keeps them. The other branch's lists are kept as before."""
    held.run()
    repo, pushed = held.repo(), "9" * 40
    files = held.github.repos[NAME].files
    files[("develop", TEST_PATH)] = TEST_HEADER + "b,2026-11-20T10:00:00Z,3,1,pass,\n"
    files[("staging", TEST_PATH)] = TEST_HEADER + "b,2026-11-20T10:00:00Z,4,1,pass,\n"
    before = _files(held)
    held.clock.advance(60)

    def push() -> None:  # its hand-off, after GitHub answered and before the hub has the answer
        with held.writer.transaction():
            held.writer.execute(
                "UPDATE hub.core_branch SET head_sha = %s, read_at = %s WHERE repo_id = %s AND name = 'develop'",
                (pushed, held.clock(), repo.id),
            )
            moves.move(held.writer, repo.id, repo.org_id, "develop", held.clock())

    with monkeypatch.context() as patch:
        meanwhile(held, patch, push)
        held.reader.loop.run_until_complete(held.reader.reconcile(held.context, repo))
    after = _files(held)
    for name in (TESTS, TIMES):
        assert after[("develop", name)] == before[("develop", name)], f"the refused branch's {name} was kept"
    assert after[("staging", TESTS)][0] == blob_id(files[("staging", TEST_PATH)])
    lists_sha = "SELECT head_sha, lists_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    assert held.one(lists_sha, repo.id)[0] == pushed
    assert held.one(lists_sha, repo.id)[1] != pushed


def test_a_head_with_the_lists_of_the_one_before_is_told_once_its_lists_are_known(
    held: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delivered push moved the head; the next read finds neither another head nor another list, but from now on the
    lists belong to this head, and the judge of the red branches counts their rows (ADR-4679)."""
    held.run()
    repo = held.repo()
    held.writer.execute("UPDATE hub.core_branch SET lists_sha = %s WHERE repo_id = %s", ("9" * 40, repo.id))
    told: list[Any] = []
    monkeypatch.setattr(red_told, "announce", told.extend)
    for _ in range(2):
        held.run(600)
        assert told.count(repo.id) == 1


def test_a_stored_list_of_develop_is_told_as_one(held: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-5456: a row of it may be what a task waits for; one of `staging` changes only its branch."""
    held.run()
    told: list[bool] = []
    monkeypatch.setattr(red_told, "announce", lambda _repos, *, lists=False: told.append(lists))
    files = held.github.repos[NAME].files
    for branch, lists_told in (("develop", 1), ("staging", 0)):
        files[(branch, TEST_PATH)] = TEST_HEADER + "a,2026-11-20T10:00:00Z,13.5,2,fail,\n"
        told.clear()
        held.run(600)
        assert (told != [], told.count(True)) == (True, lists_told)


def test_an_unchanged_list_is_neither_read_nor_written_again(held: Scene) -> None:
    held.run()
    before = _files(held)
    held.run(600)
    held.run(600)
    assert held.operations().count("lists") == 1
    assert _files(held) == before
    # the history holds only the three files' first `blob_sha`: no row was written twice
    assert held.one("SELECT count(*) FROM hub.row_history WHERE table_name LIKE 'core_list%%'") == (3,)


def test_the_rows_that_wait_for_lists_hear_of_every_reconciliation(
    held: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With whether an ID changed (ADR-2852, `agent_hub.measuring.told.heads`)."""
    told: list[bool] = []
    monkeypatch.setattr(measuring, "heads", lambda *_given, changed: told.append(changed))
    held.run()
    assert told == [True]
    told.clear()
    held.run(60)
    assert told
    assert not any(told)
    held.github.repos[NAME].files[("develop", TEST_PATH)] = TEST_HEADER + "b,0,0,,,\n"
    told.clear()
    held.run(60)
    assert told.count(True) == 1


def test_a_changed_list_is_read_at_most_every_five_minutes(held: Scene) -> None:
    held.run()
    files = held.github.repos[NAME].files
    files[("develop", TEST_PATH)] = TEST_HEADER + "b,2026-11-20T10:00:00Z,3,1,pass,\n"
    held.run(60)
    # the stored rows stay, and the file row says that a newer one waits
    seen, _, blob, _, _, _ = _files(held)[("develop", TESTS)]
    assert seen == blob_id(files[("develop", TEST_PATH)])
    assert blob != lists.mark(seen)
    assert held.operations().count("lists") == 1
    held.run(240)
    assert held.operations().count("lists") == 2
    gone = FIXED_NOW + timedelta(seconds=300)
    assert _rows(held, "develop", TESTS) == [
        ("a", "run", AT, 12.5, 2, "pass", gone),
        ("b", "run", AT, 3.0, 1, "pass", None),
    ]
    # the row comes back: it is there again, and what it was is kept
    files[("develop", TEST_PATH)] = TEST_HEADER + "a,0,0,,,\nb,2026-11-20T10:00:00Z,3,1,pass,\n"
    held.run(300)
    assert _rows(held, "develop", TESTS)[0] == ("a", "never", None, None, None, None, None)


def test_the_wait_between_two_reads_holds_across_a_restart(held: Scene) -> None:
    held.run()
    held.reader = Reader(held.reader.app, queue=held.queue)
    held.github.repos[NAME].files[("develop", TEST_PATH)] = TEST_HEADER + "b,0,0,,,\n"
    held.run(299)
    assert held.operations().count("lists") == 1
    held.run(60)
    assert held.operations().count("lists") == 2
    assert [row[-1] is None for row in _rows(held, "develop", TESTS)] == [False, True]


def test_the_entries_of_a_list_count_and_are_read_when_they_change(held: Scene) -> None:
    """The rows are those of the file with its entries, and a new entry alone is read like a changed file."""
    files = held.github.repos[NAME].files
    folder = TEST_PATH.removesuffix(".csv")
    files["develop", f"{folder}/{ENTRY}"] = "0011aabb,2026-11-20T12:00:00Z,3.000,1,fail,,a\n"
    files["develop", f"{folder}/README.md"] = "What these files are.\n"
    held.run()
    failed = ("a", "run", AT + timedelta(hours=2), 3.0, 1, "fail", None)
    never = ("b", "never", None, None, None, None, None)
    assert _rows(held, "develop", TESTS) == [failed, never]
    seen, _, written, *_ = _files(held)["develop", TESTS]
    assert seen != blob_id(files["develop", TEST_PATH])
    assert written == lists.mark(seen)
    held.run(600)
    assert held.operations().count("lists") == 1
    files["develop", f"{folder}/{ENTRY.replace('T12', 'T13')}"] = "0011aabb,2026-11-20T13:00:00Z,4.000,1,pass,,b\n"
    held.run(600)
    assert held.operations().count("lists") == 2
    assert _rows(held, "develop", TESTS) == [failed, ("b", "run", AT + timedelta(hours=3), 4.0, 1, "pass", None)]
    assert _files(held)["develop", TESTS][0] != seen


def test_a_row_that_came_back_holds_its_value_of_production(held: Scene) -> None:
    """The repository's scripts read the row so (ADR-3245 point 3), and a changed file of these values alone is read
    like a changed list. It costs no query of its own."""
    files = held.github.repos[NAME].files
    folder, beside = TIME_PATH.removesuffix(".csv"), ("develop", "docs/production-values.csv")
    files["develop", TIME_PATH] = TIME_HEADER + "GET /a,353.4,2026-11-20T10:00:00.000Z,\n"
    files["develop", f"{folder}/{ENTRY}"] = "0011aabb,2026-11-20T10:00:00.000Z,0,gone,GET /a\n"
    files["develop", f"{folder}/{ENTRY.replace('T12', 'T13')}"] = "0011aabb,0,0,new,GET /a\n"
    held.run()
    never = [("GET /a", "never", None, None, None, None, None)]
    assert _rows(held, "develop", TIMES) == never
    files[beside] = "endpoint,duration_ms,measured_at\nGET /a,353.4,2026-11-20T10:00:00.000Z\n"
    held.run(600)
    assert _rows(held, "develop", TIMES) == [("GET /a", "run", AT, 353.4, None, None, None)]
    assert held.operations().count("lists") == 2
    assert set(held.operations()) == {"reconcile", "pull", "lists"}
    # GitHub fails to name the file: the list stays as it is and says so
    held.github.part_errors = [{"type": "INTERNAL", "message": "no", "path": ["repository", "production1"]}]
    text = files.pop(beside)
    held.run(600)
    assert _failed(held)["develop", TIMES] is not None
    assert _rows(held, "develop", TIMES)[0][1] == "run"
    held.github.part_errors = []
    held.run(600)
    assert _rows(held, "develop", TIMES) == never
    files[beside] = text.replace("353.4", "353.5")  # another value than the line holds
    held.run(600)
    assert _rows(held, "develop", TIMES) == never


@pytest.mark.parametrize("text", ["no folder\n", ""], ids=["a text", "empty"])
def test_a_file_in_place_of_the_folder_holds_no_list_back(held: Scene, text: str) -> None:
    """It has no entries, as for the scripts, and both lists of the query are taken over."""
    folder = TEST_PATH.removesuffix(".csv")
    held.github.repos[NAME].files["develop", folder] = text
    named = {"cursor": None, "first": True, "guard": False, "entries0": f"refs/heads/develop:{folder}"}
    named["entries1"] = f"{named['entries0']}-none"
    answer = held.github._reconcile(held.github.repos[NAME], named)
    assert (answer["entries0"], answer["entries1"]) == ({"oid": blob_id(text)}, None)
    held.run()
    assert [row[0] for row in _rows(held, "develop", TESTS)] == ["a", "b"]
    for kind in (TESTS, TIMES):
        seen, _, written, *_, refused, _ = _files(held)["develop", kind]
        assert (written, refused) == (lists.mark(seen), None)


def test_an_entry_github_failed_to_read_is_asked_for_again(held: Scene) -> None:
    """The list waits under the same ID and is not refused; the other list of the query is taken over."""
    github = held.github.repos[NAME]
    line = "0011aabb,2026-11-20T12:00:00Z,3.000,1,fail,,a\n"
    github.files["develop", f"{TEST_PATH.removesuffix('.csv')}/{ENTRY}"] = line
    github.lost.add(blob_id(line))
    path = ["repository", "entries0", "entries", 0, "object"]
    held.github.list_errors = [{"type": "INTERNAL", "message": "Something went wrong.", "path": path}]
    held.run()
    seen, _, written, *_, refused, _ = _files(held)["develop", TESTS]
    assert seen is not None
    assert (written, refused) == (None, None)
    assert _files(held)["develop", TIMES][2] is not None
    github.lost.clear()
    held.github.list_errors = []
    held.run(300)
    now_seen, _, written, *_ = _files(held)["develop", TESTS]
    assert (now_seen, written) == (seen, lists.mark(seen))
    assert _rows(held, "develop", TESTS)[0][:2] == ("a", "run")


def test_a_list_that_vanishes_keeps_its_rows_and_says_so(held: Scene) -> None:
    held.run()
    sha = _files(held)[("develop", TIMES)][2]
    del held.github.repos[NAME].files[("develop", TIME_PATH)]
    held.run(60)
    assert _files(held)[("develop", TIMES)][:3] == (None, FIXED_NOW + timedelta(seconds=60), sha)
    assert _rows(held, "develop", TIMES) == [("GET /a", "run", AT, 12.0, None, None, None)]


def test_a_refused_list_keeps_the_last_rows_with_its_reason(held: Scene) -> None:
    held.run()
    github = held.github.repos[NAME]
    good = _files(held)
    wrong, long = "no list\n", TIME_HEADER + "GET /b,0,0,\n"
    github.files[("develop", TEST_PATH)], github.files[("develop", TIME_PATH)] = wrong, long
    github.truncated.add(blob_id(long))
    held.run(300)
    files = _files(held)
    assert files[("develop", TESTS)][4:] == (lists.mark(blob_id(wrong)), "unreadable")
    assert files[("develop", TIMES)][4:] == (lists.mark(blob_id(long)), "too_large")
    assert files[("develop", TESTS)][2] == good[("develop", TESTS)][2]
    assert [row[0] for row in _rows(held, "develop", TESTS)] == ["a", "b"]
    held.run(300)
    assert held.operations().count("lists") == 2  # a refused file is not read again
    github.files[("develop", TEST_PATH)] = TEST_HEADER + "a,0,0,,,\n"
    held.run(300)
    assert _files(held)[("develop", TESTS)][4:] == (None, None)


def test_a_measuring_run_of_a_repository_with_the_maxima_is_planned(
    held: Scene,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hub takes over the list with the six columns, so a run of its lists gets its VMs."""
    files = held.github.repos[NAME].files
    files["develop", TIME_PATH] = (
        FULL_HEADER + 'GET /a,12,2026-11-20T10:00:00Z,,900,"It waits, long."\nGET /b,0,0,,500,\n'
    )
    held.run()
    seen, _, written, _, refused, _ = _files(held)["develop", TIMES]
    assert (written, refused) == (lists.mark(seen), None)
    repo_id, org_id = held.one("SELECT id, org_id FROM hub.core_repo WHERE full_name = %s", NAME)
    monkeypatch.setattr(repositories, "measured", lambda: (repositories.Repository(NAME, 2, 30),))
    shas = [_files(held)["develop", name][0] for name in sorted((TESTS, TIMES))]
    begun = store.start(held.writer, org_id=org_id, repo_id=repo_id, head=SHA, lists=shas, now=FIXED_NOW, person=org_id)
    assert plan.plan_run(held.writer, begun.run_id, FIXED_NOW)
    planned = held.writer.execute(
        "SELECT list, entry FROM hub.measuring_row WHERE run_id = %s ORDER BY list, entry", (begun.run_id,)
    ).fetchall()
    assert planned == [(TIMES, "GET /a"), (TIMES, "GET /b"), (TESTS, "a"), (TESTS, "b")]


@pytest.mark.parametrize("marks", [False, True], ids=["another mark", "its rules"])
def test_a_list_a_hub_with_other_columns_refused_is_read_again(held: Scene, marks: bool) -> None:
    """Also after a rollback and the way forward again, where no migration runs a second time. A hub before `READER`
    kept another mark; one with it marks its own rules."""
    files = held.github.repos[NAME].files
    files["develop", TIME_PATH], files["develop", TEST_PATH] = FULL_HEADER + "GET /a,0,0,,500,\n", "no list\n"
    with pytest.MonkeyPatch.context() as before:  # the reader of that hub knew the four columns alone
        before.setattr(lists, "HEADERS", {**lists.HEADERS, TIMES: list_entries.TIMES.header})
        if not marks:
            before.setattr(lists, "mark", lambda sha: sha)
        else:
            before.setattr(lists, "READER", "before")
        held.run()
        held.run(300)
        assert held.operations().count("lists") == 1
        assert [_files(held)["develop", name][5] for name in (TIMES, TESTS)] == ["unreadable"] * 2
    held.run(300)
    seen, _, written, _, _, refused = _files(held)["develop", TIMES]
    assert (written, refused) == (lists.mark(seen), None)
    seen = _files(held)["develop", TESTS][0]
    assert _files(held)["develop", TESTS][4:] == (lists.mark(seen), "unreadable")
    held.run(300)
    assert held.operations().count("lists") == 2  # what this hub refused itself it does not read again


@pytest.mark.parametrize("marks", [False, True], ids=["the ID alone", "its rules"])
def test_a_list_a_hub_with_other_rules_took_over_is_read_again(held: Scene, marks: bool) -> None:
    """The hub before #4666 took a row with a maximum below a header without it for a run. The file stays the same, and
    its row is judged anew by the first read of this hub, once. A hub before `READER` kept the ID of the file alone."""
    held.github.repos[NAME].files["develop", TIME_PATH] = TIME_HEADER + "GET /a,12,2026-11-20T10:00:00Z,,900,why\n"
    own = lists._row
    with pytest.MonkeyPatch.context() as before:
        before.setattr(lists, "_row", lambda name, fields, _columns: own(name, fields, len(lists.HEADERS[name])))
        if marks:
            before.setattr(lists, "READER", "before")
        else:
            before.setattr(lists, "mark", lambda sha: sha)
        held.run()
        held.run(300)
        assert held.operations().count("lists") == 1
        assert _rows(held, "develop", TIMES) == [("GET /a", "run", AT, 12.0, None, None, None)]
    seen, named, earlier, _, _, _ = _files(held)["develop", TIMES]
    assert earlier != lists.mark(seen)  # so no reader of the tables takes these rows for current ones
    held.run(300)
    assert held.operations().count("lists") == 2  # one query for the three files
    assert _rows(held, "develop", TIMES) == [("GET /a", "unreadable", None, None, None, None, None)]
    assert _files(held)["develop", TIMES][:3] == (seen, named, lists.mark(seen))
    before_that = _files(held)
    held.run(300)
    assert held.operations().count("lists") == 2
    assert _files(held) == before_that


def test_the_migration_takes_the_mark_from_the_unreadable_lists_of_response_times_alone(held: Scene) -> None:
    held.run()
    marks = {
        ("develop", TIMES): "unreadable",
        ("staging", TIMES): "too_large",
        ("develop", TESTS): "unreadable",
    }
    for (branch, name), code in marks.items():
        held.writer.execute(
            "UPDATE hub.core_list SET refused_sha = %s, refused = %s WHERE branch = %s AND list = %s",
            (SHA, code, branch, name),
        )
    before = _files(held)
    [migration] = Path(migrate.__file__).with_name("migrations").glob("*_response_times_read_again.sql")
    held.writer.execute(migration.read_text(encoding="utf-8"))
    cleared = ("develop", TIMES)
    assert _files(held) == {**before, cleared: (*before[cleared][:4], None, None)}
    assert [_files(held)[file][4:] for file in list(marks)[1:]] == [(SHA, "too_large"), (SHA, "unreadable")]


def test_a_list_that_is_no_text_is_refused_as_unreadable(held: Scene) -> None:
    github = held.github.repos[NAME]
    binary = blob_id(github.files[("develop", TEST_PATH)])
    github.binary.add(binary)
    held.run()
    assert _files(held)[("develop", TESTS)][2:] == (None, None, lists.mark(binary), "unreadable")
    assert _files(held)[("develop", TIMES)][5] is None  # the other files of the query are taken over


def test_a_blob_github_does_not_find_holds_no_other_list_back(held: Scene) -> None:
    github = held.github.repos[NAME]
    sha = blob_id(github.files[("develop", TEST_PATH)])
    github.lost.add(sha)
    held.run()
    assert _files(held)[("develop", TESTS)] == (sha, FIXED_NOW, None, None, None, None)  # it waits, it is not refused
    assert _files(held)[("develop", TIMES)][3] == FIXED_NOW
    github.lost.clear()
    held.run(300)
    assert _files(held)[("develop", TESTS)][2] == lists.mark(sha)


@pytest.mark.parametrize(
    ("path", "kept"),
    [(["repository", "list1"], {("develop", TIMES)}), (None, {("develop", TESTS), ("develop", TIMES)})],
    ids=["the file", "no path"],
)
def test_a_part_of_the_answer_that_failed_is_no_missing_list(
    held: Scene, path: list[str] | None, kept: set[tuple[str, str]], caplog: pytest.LogCaptureFixture
) -> None:
    """GitHub answers null for a file it could not read and for one the branch does not have; only the first has an
    error, and the row of its file stays as it is, with the time of the first failure until GitHub answers again."""
    held.run()
    before = _files(held)
    github = held.github.repos[NAME]
    del github.files[("develop", TEST_PATH)], github.files[("develop", TIME_PATH)]
    held.github.part_errors = [
        {"type": "INTERNAL", "message": "Something went wrong.", **({"path": path} if path else {})}
    ]
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        held.run(60)
    after = _files(held)
    assert {file for file in before if after[file] == before[file]} == kept | {("staging", TESTS), ("staging", TIMES)}
    since = FIXED_NOW + timedelta(seconds=60)
    failed = _failed(held)
    assert {file for file, at in failed.items() if at == since} >= kept
    assert {file for file in failed if failed[file] is None} >= {("develop", TESTS), ("develop", TIMES)} - kept
    assert "response-times of develop: GitHub failed" in caplog.text
    held.run(60)
    assert _failed(held) == failed
    held.github.part_errors = []
    held.run(60)
    assert set(_failed(held).values()) == {None}
    assert [_files(held)[("develop", name)][0] for name in (TESTS, TIMES)] == [None, None]


def test_a_list_github_never_answered_is_no_missing_one(held: Scene) -> None:
    held.github.part_errors = [
        {"type": "INTERNAL", "message": "Something went wrong.", "path": ["repository", "list0"]}
    ]
    github = held.github.repos[NAME]
    text = github.files.pop(("develop", TEST_PATH))
    held.run()
    assert _files(held)[("develop", TESTS)] == (None, None, None, None, None, None)
    assert _failed(held)[("develop", TESTS)] == FIXED_NOW
    # GitHub answers again, with the ID it named before the failure for the others: only the mark goes
    named = _files(held)[("develop", TIMES)]
    github.files[("develop", TEST_PATH)] = text
    held.github.part_errors = []
    held.run(300)
    assert _files(held)[("develop", TESTS)][:2] == (blob_id(text), FIXED_NOW + timedelta(seconds=300))
    assert _failed(held)[("develop", TESTS)] is None
    assert _files(held)[("develop", TIMES)] == named


def test_an_answer_after_a_failure_keeps_when_the_file_was_named(held: Scene) -> None:
    repo, spec = held.repo(), Spec("develop", TESTS, TEST_PATH)
    later = [FIXED_NOW + timedelta(minutes=minute) for minute in range(4)]
    with held.writer.transaction():
        assert lists.see(held.writer, repo, (spec,), {spec: SHA}, later[0]) == (True, (Wanted(spec, SHA),))
        assert lists.see(held.writer, repo, (spec,), {}, later[1]) == (True, ())
        assert lists.see(held.writer, repo, (spec,), {}, later[2]) == (False, ())
        assert _failed(held) == {("develop", TESTS): later[1]}
        assert lists.see(held.writer, repo, (spec,), {spec: SHA}, later[3]) == (True, (Wanted(spec, SHA),))
    assert _files(held)[("develop", TESTS)][:2] == (SHA, later[0])
    assert _failed(held) == {("develop", TESTS): None}


@pytest.mark.parametrize("failure", ["unavailable", "invalid_answer", "repository"])
def test_a_failed_read_of_the_lists_touches_no_reconciliation(
    held: Scene, failure: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {
        "unavailable": httpx.Response(502),
        "invalid_answer": httpx.Response(
            200, json={"data": {"rateLimit": {"remaining": 4990, "resetAt": held.github.reset_at}, "repository": {}}}
        ),
        "repository": httpx.Response(
            200,
            json={
                "data": {"rateLimit": {"remaining": 4990, "resetAt": held.github.reset_at}, "repository": None},
                "errors": [{"type": "NOT_FOUND", "path": ["repository"], "message": "Could not resolve."}],
            },
        ),
    }
    handle = held.github.handle

    def failing(request: httpx.Request) -> httpx.Response:
        if b"query Lists" in request.content:
            held.github.answers.append(answers[failure])
        return handle(request)

    assert held.reader.app is not None
    monkeypatch.setattr(held.reader.app, "_transport", httpx.MockTransport(failing))
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        held.run()
    assert (f"failed: {failure}" in caplog.text) == (failure != "repository")
    assert held.one("SELECT read_failure, read_error, reconciled_at FROM hub.core_repo WHERE full_name = %s", NAME) == (
        None,
        None,
        FIXED_NOW,
    )
    assert _files(held)[("develop", TESTS)][2] is None


def test_a_hold_of_the_read_itself_ends_the_pass(held: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    handle = held.github.handle

    def limited(request: httpx.Request) -> httpx.Response:
        if b"query Lists" in request.content and held.operations().count("lists") == 0:
            held.github.answers.append(httpx.Response(429, headers={"retry-after": "30"}))
        return handle(request)

    assert held.reader.app is not None
    monkeypatch.setattr(held.reader.app, "_transport", httpx.MockTransport(limited))
    held.run()
    assert held.reader.was_held
    assert _files(held)[("develop", TESTS)][2] is None
    held.run(300)
    assert held.operations().count("lists") == 2
    assert _files(held)[("develop", TESTS)][2] is not None


def test_a_hold_before_the_lists_ends_the_pass_and_they_are_read_after_it(held: Scene) -> None:
    held.run()
    held.github.repos[NAME].files[("develop", TEST_PATH)] = TEST_HEADER + "a,0,0,,,\n"
    held.github.remaining = 150  # the reconciliation's own answer spends the budget below the guard's pause
    held.run(300)
    assert held.reader.was_held
    assert held.operations().count("lists") == 1
    held.github.remaining = 4990
    held.github.reset_at = "2026-11-21T14:00:00Z"
    held.run(3600)
    held.run(300)
    assert held.operations().count("lists") == 2
    assert _rows(held, "develop", TESTS)[0][1] == "never"


# --- the writes ----------------------------------------------------------------------------------------------------


def test_a_statement_takes_a_bounded_number_and_size_of_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lists, "BATCH", 3)
    monkeypatch.setattr(lists, "BATCH_BYTES", 10)

    def parts(*names: str) -> list[list[str]]:
        return [list(names[batch]) for batch in lists._batches(names)]

    assert parts() == []
    assert parts("a", "b", "c", "d") == [["a", "b", "c"], ["d"]]
    assert parts("aaaaa", "bbbbb", "c") == [["aaaaa", "bbbbb"], ["c"]]
    assert parts("ééé", "ééé") == [["ééé"], ["ééé"]]  # bytes, not characters
    assert parts("a", "b" * 11, "c") == [["a"], ["b" * 11], ["c"]]  # a name above the bound goes alone


def test_the_names_that_vanished_are_marked_by_their_keys_alone(held: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mark of a batch reads its own rows, not every row the list ever had: with the plan PostgreSQL keeps for a
    repeated statement as well (ADR-1191), whatever number of rows `BATCH` and `BATCH_BYTES` allow
    today."""
    monkeypatch.setattr(lists, "BATCH", 250)
    monkeypatch.setattr(lists, "BATCH_BYTES", 1024 * 1024)
    repo, spec = held.repo(), Spec("develop", TESTS, TEST_PATH)
    turns = [[Row(f"{turn} {index} {'x' * 100}", NEVER) for index in range(2 * lists.BATCH)] for turn in "abc"]
    read: list[int] = []

    class Counted:
        def execute(self, statement: str, params: tuple[Any, ...]) -> Any:
            if not statement.startswith("UPDATE hub.core_list_row"):
                return held.writer.execute(statement, params)
            fetched = (
                "SELECT coalesce(idx_tup_fetch, 0) + coalesce(seq_tup_read, 0)"
                " FROM pg_catalog.pg_stat_xact_user_tables WHERE relid = 'hub.core_list_row'::regclass"
            )
            before = held.one(fetched)[0]
            found = held.writer.execute(statement, params, prepare=True)
            read.append(held.one(fetched)[0] - before)
            return found

    with held.writer.transaction():
        held.writer.execute("SET LOCAL plan_cache_mode = force_generic_plan")
        lists.see(held.writer, repo, (spec,), {spec: SHA}, FIXED_NOW)
        for rows in turns:
            lists.write(Counted(), repo, Wanted(spec, SHA), rows, FIXED_NOW)
    found = _rows(held, "develop", TESTS)
    assert len(found) == 6 * lists.BATCH
    assert {row[0] for row in found if row[-1] is None} == {row.entry for row in turns[-1]}
    assert read == [lists.BATCH] * 4


# --- the time of the statements ------------------------------------------------------------------------------------


@pytest.mark.timing
@pytest.mark.parametrize("size", [30, lists.MAX_ENTRY_BYTES])
def test_every_statement_of_a_list_stays_below_the_maximum(held: Scene, migrated_db: HubDatabase, size: int) -> None:
    """ADR-1191: each statement of `see`, `write` and `refuse` at the largest list the hub takes, over the rows of 40
    lists (ten repositories): a first write, one that changes every row, one that changes none, three that replace every
    name and one that removes all but one; with names of today's length and with the longest ones the hub takes. Each
    list is one the hub reads from a file (`lists.parse`).

    Each of the seven is one read of a repository as `Reader.read_lists` writes it: its four lists back to back, each in
    a transaction of its own, so a list meets what the ones before it left the database to do. The database is quiet
    before each read alone: `reserve` keeps `reader.LISTS_SECONDS` between two reads of one repository. The reads of
    several repositories in one pass, which follow each other without that wait, are not measured here."""
    repo = held.repo()
    files = lists.specs(NAME, lists.BRANCHES)
    assert len(files) == 4
    spec = files[0]
    columns = ",2026-11-20T10:00:00Z,1,1,pass,\n"
    # names no compression of the database shortens
    names = [hashlib.shake_128(str(index).encode()).hexdigest(size // 2) for index in range(lists.MAX_ROWS)]
    many = lists.parse(TESTS, TEST_HEADER + "".join(name + columns for name in names))
    assert (len(many), many[0]) == (lists.MAX_ROWS, Row(names[0], RUN, AT, 1.0, 1, "pass"))
    later = [Row(row.entry, RUN, AT + timedelta(hours=1), 2.0, 1, "pass") for row in many]
    taken: list[float] = []

    class Timed:
        def __init__(self, connection: psycopg.Connection[Any]) -> None:
            self.connection = connection

        def execute(self, *args: Any) -> Any:
            started = time.perf_counter()
            found = self.connection.execute(*args)
            taken.append(time.perf_counter() - started)
            return found

    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute("SET search_path = pg_catalog, hub, pg_temp")
        for index in range(10):
            row = owner.execute(
                "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (gen_random_uuid(), %s, %s, %s)"
                " RETURNING id",
                (repo.org_id, f"dfxswiss/volume-{index}", FIXED_NOW),
            ).fetchone()
            assert row is not None
            owner.execute(
                "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_at)"
                " SELECT %s, %s, b, l, 'x', %s FROM unnest(ARRAY['develop', 'staging']) b,"
                " unnest(ARRAY['test-results', 'response-times']) l",
                (repo.org_id, row[0], FIXED_NOW),
            )
            owner.execute(
                "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state)"
                " SELECT org_id, repo_id, branch, list, 'entry ' || n, 'never' FROM hub.core_list,"
                " generate_series(1, 700) n WHERE repo_id = %s",
                (row[0],),
            )
    timed = Timed(held.writer)
    others_of = [[replace(row, entry=f"{turn}{row.entry[1:]}") for row in many] for turn in "xyz"]
    for rows in (many, later, later, *others_of, later[:1]):
        quiet(migrated_db, "hub.core_list", "hub.core_list_row")
        with held.writer.transaction():
            lists.see(timed, repo, files, {spec: SHA}, FIXED_NOW)
            lists.see(timed, repo, files, dict.fromkeys(files, SHA), FIXED_NOW)
            assert lists.reserve(timed, repo, FIXED_NOW, timedelta(0))
        for file in files:
            with held.writer.transaction():
                lists.write(timed, repo, Wanted(file, SHA), rows, FIXED_NOW)
        with held.writer.transaction():
            lists.refuse(timed, repo, Wanted(files[-1], SHA), "unreadable")
    print("the slowest statement in ms:", round(max(taken) * 1000, 1), "of", len(taken))
    gone = len(files) * (4 * lists.MAX_ROWS - 1)
    assert held.one("SELECT count(*) FROM hub.core_list_row WHERE gone_at IS NOT NULL") == (gone,)
    assert max(taken) < maximum.DEFAULT_SECONDS
