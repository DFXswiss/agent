"""U-TOOL (ADR-906 section 6; work package WM-10): the agent tool's resolver, splitter and client evaluator of the
query language against the shared vectors of `contracts/vectors/query/` - `split.json`, `evaluate.json` and
`days.json`, the files of the web client's twin (WM-11) - and its field lists against `contracts/query/fields.json`.

The hub is tested against the same `evaluate.json`, `days.json` and `fields.json`
(`tests/platform/hub/tasks/test_query_vectors.py`): what the hub selects from its tables is what the client selects
from the rows the hub answers.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from random import Random
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from agent_platform import querydays, queryplan, taskquery
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.tool.query_grammar import PRODUCTIONS, Grammar

VECTORS = CONTRACTS / "vectors" / "query"


def _load(name: str) -> Any:
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


SPLIT, EVALUATE, DAYS = _load("split.json"), _load("evaluate.json"), _load("days.json")
VALUES = _load("values.json")
FIELDS = json.loads((CONTRACTS / "query" / "fields.json").read_text(encoding="utf-8"))
ROWS: list[Mapping[str, Any]] = EVALUATE["rows"]


def _names(found: dict[str, Any]) -> queryplan.Names:
    return queryplan.Names(found["tables"], found["fields"])


NAMES = _names(SPLIT["names"])


def _plan(text: str) -> queryplan.Plan:
    return queryplan.split(queryplan.resolve(taskquery.parse(text), NAMES))


def _refusal(text: str) -> tuple[str, str]:
    with pytest.raises(queryplan.PlanError) as refused:
        _plan(text)
    return refused.value.code, refused.value.name


def _reader(zone: str = "UTC") -> queryplan.Reader:
    reader = EVALUATE["reader"]
    return queryplan.Reader(reader["user"], datetime.fromisoformat(reader["now"]), ZoneInfo(zone))


# --- the field lists ---


def test_the_tables_are_the_field_lists_of_the_contract() -> None:
    """The contract file of the field lists says of each field and function what the tool's tables say; the hub's
    registry is compared with the same file (`test_query_vectors.py`)."""
    hub = [
        {
            "name": name,
            "aliases": list(entry.aliases),
            "kind": entry.kind,
            "codes": list(entry.codes),
            "ranked": entry.ranked,
            "nullable": entry.nullable,
            "row": entry.row,
            "group": entry.group,
            "order": entry.order,
            "operators": list(queryplan.operators(entry)),
        }
        for name, entry in queryplan.HUB_FIELDS.items()
    ]
    functions = [
        {
            "name": name,
            "list": entry.is_list,
            "result": entry.result,
            "args": list(entry.args),
            "optional": entry.optional,
            "codes": list(entry.codes),
            "reader": entry.reader,
        }
        for name, entry in queryplan.FUNCTIONS.items()
    ]
    client = [
        {
            "name": name,
            "aliases": list(entry.aliases),
            "kind": entry.kind,
            "row": entry.row,
            "sort": entry.sort,
            "operators": list(queryplan.operators(entry)),
        }
        for name, entry in queryplan.CLIENT_FIELDS.items()
    ]
    assert FIELDS["hub"] == {"fields": hub, "functions": functions}
    assert FIELDS["client"]["fields"] == client
    assert FIELDS["client"]["custom"] == {
        "operators": {kind: list(found) for kind, found in queryplan.CUSTOM_OPERATORS.items()},
        "sorts": list(queryplan.CUSTOM_SORTS),
    }
    assert FIELDS["names"] == {name: entry.names for name, entry in queryplan.FIELDS.items() if entry.names}
    # a name is one name of the language, and a field a query is ordered by is in the rows
    names = [*queryplan.FIELDS, *(alias for entry in queryplan.FIELDS.values() for alias in entry.aliases)]
    assert len(set(names)) == len(names)
    assert all(entry.row for entry in queryplan.FIELDS.values() if entry.order or entry.sort)
    assert all(entry.evaluator == queryplan.CLIENT for entry in queryplan.CLIENT_FIELDS.values())


# --- resolve and split ---


def test_the_split_vectors_cover_every_refusal() -> None:
    """Every refusal of the resolver's and the splitter's table has a vector with the field or function it names."""
    refused = [case["error"] for case in SPLIT["cases"] if "error" in case]
    assert {error["code"] for error in refused} == set(queryplan.CODES)
    assert all(set(error) == {"code", "name"} and isinstance(error["name"], str) and error["name"] for error in refused)
    assert sum("hub" in case for case in SPLIT["cases"]) >= 25


@pytest.mark.parametrize("case", SPLIT["cases"], ids=[f"{i}:{c['text'][:40]}" for i, c in enumerate(SPLIT["cases"])])
def test_a_query_resolves_and_splits_as_the_shared_vectors_say(case: dict[str, Any]) -> None:
    if "error" in case:
        assert _refusal(case["text"]) == (case["error"]["code"], case["error"]["name"])
        return
    resolved = queryplan.resolve(taskquery.parse(case["text"]), NAMES)
    plan = queryplan.split(resolved)
    assert resolved == case["resolved"]
    assert (plan.hub, plan.client, plan.client_order) == (case["hub"], case["client"], case["client_order"])
    assert plan.scans is (case["client"] is not None or bool(case["client_order"]))


VALUE_KINDS: Mapping[str, str] = {
    "handle": "handle", "date": "date", "duration": "duration", "integer": "number", "decimal": "number",
    "key": "key", "word": "string", "quoted": "string", "instant": "string", "id": "string",
    "function_user": "fn", "function_time": "fn", "function_list": "fn", "function_unknown": "fn",
    "function_args": "fn",
}  # fmt: skip
"""The kinds of value of `values` in `split.json`, each with the key the parser gives a value of it in the tree: every
production of `value` of the grammar - with the texts and the functions told apart by what a place could take."""


def _place(text: str) -> str:
    """The kind of place of the first clause of a text: the kind of its field, a custom field by its type."""
    written = taskquery.parse(text)["where"]["field"]
    if "cf" in written:
        return f"cf:{NAMES.custom(written['cf'])['type']}"
    return queryplan.FIELDS[written["name"]].kind


def test_the_split_vectors_hold_every_kind_of_value_in_every_kind_of_place() -> None:
    """`values` of `split.json`: what the resolver answers is fixed for every kind of place - the kind of a field
    of the tables, a custom field by its type - with every kind of value the grammar can put there, so that no
    pair is decided by whichever check comes first in one implementation. A kind of field or a type of custom
    field that a package adds fails this test until its rows exist. The functions stand also inside a bracketed
    list, after `IN` without brackets and among the arguments of a function."""
    places = {
        *(entry.kind for entry in queryplan.FIELDS.values()),
        *(f"cf:{kind}" for kind in queryplan.CUSTOM_OPERATORS),
    }
    assert len(places) == 15  # with the kind `day` of the dates (WM-09)
    produced = {"string", "number", "date", "duration", "key", "handle", "fn"}  # the keys of a value of the tree
    assert set(VALUE_KINDS.values()) == produced
    plain = [row for row in SPLIT["values"] if ":" not in row["value"] and row["value"] != "list"]
    assert sorted((row["place"], row["value"]) for row in plain) == sorted(
        (place, value) for place in places for value in VALUE_KINDS
    )
    for row in plain:
        tree = taskquery.parse(row["text"])["where"]
        assert _place(row["text"]) == row["place"], row
        assert (tree["op"], set(tree["value"]) - {"args"}) == ("=", {VALUE_KINDS[row["value"]]}), row
    # a bracketed list in every kind of place: of values the place takes, and with one of another form - where the
    # tables give the place no `IN`, both are refused as an operator
    for kind in ("list", "list:decimal"):
        lists = {row["place"]: row for row in SPLIT["values"] if row["value"] == kind}
        assert set(lists) == places, kind
        for place, row in lists.items():
            tree = taskquery.parse(row["text"])["where"]
            assert (_place(row["text"]), tree["op"], len(tree["values"])) == (place, "in", 2), row
            if place.startswith("cf:"):
                allowed = queryplan.CUSTOM_OPERATORS[place[3:]]
            else:
                allowed = queryplan.operators(queryplan.FIELDS[tree["field"]["name"]])
            assert (row.get("error", {}).get("code") == "operator") is (queryplan.IN not in allowed), row
    more = [row for row in SPLIT["values"] if ":" in row["value"]]
    assert {row["value"].split(":")[0] for row in more} == {"list", "in", "argument"}
    assert all(row["value"].split(":")[1] in VALUE_KINDS and _place(row["text"]) == row["place"] for row in more)
    # every place that takes `IN` has a function inside a list or after `IN`
    listed = {row["place"] for row in more if row["value"].split(":")[0] in ("list", "in")}
    assert listed >= {place for place in places if place not in ("time", "cf:date", "cf:bool", "cf:text")}
    assert all(("taken" in row) != ("error" in row) for row in SPLIT["values"])


@pytest.mark.parametrize("row", SPLIT["values"], ids=[row["text"][:50] for row in SPLIT["values"]])
def test_a_value_is_taken_or_refused_as_the_shared_vectors_say(row: dict[str, Any]) -> None:
    """A row of `values`: the value is taken, or refused with the code and the name the file states - a function by
    the one rule of functions (`queryplan._function`): unknown, then form and kind with the field of the clause,
    then arguments with the function."""
    if "error" in row:
        assert _refusal(row["text"]) == (row["error"]["code"], row["error"]["name"])
    else:
        assert row["taken"] is True
        _plan(row["text"])


FUZZ_FIELDS = (
    *("status", "priority", "assignee", "reporter", "topic", "project", "workgroup", "task", "number", "created"),
    *("updated", "closed", "state", "overview", "situation", "title", "description", "text", "label", "repository"),
    *("github_org", "summary", "nosuch", 'cf["Phase"]', 'cf["Score"]', 'cf["Due"]', 'cf["Nope"]'),
)
FUZZ_OPS = ("=", "!=", "<", "<=", ">", ">=", "~", "!~", "IN", "NOT IN", "IS EMPTY", "IS NOT EMPTY")
FUZZ_VALUES = (
    "todo", "TODO", "high", "ada", "nobody", "Security", "research", "#12", "#999", "5", "-5", "1.5", "2026-12-11",
    "-7d", "+1w", '"2026-12-11T10:00:00.000Z"', "currentUser()", "now()", "now(-2h)", "startOfDay()", "endOfWeek(+1w)",
    "startOfDay(x)", "linkedTasks(#12)", "linkedTasks(#12, blocks)", "linkedTasks()", "nope()", "currentUser(1)",
    "yes", "red", "Fix", '"x y"', "0193a000-0000-7000-8000-000000000101", "ABC-12",
    # functions inside one another, to the bound of the parser and beyond it
    "linkedTasks(linkedTasks(#12))", "linkedTasks(currentUser())", "currentUser(currentUser())", "now(now())",
    "startOfDay(startOfDay(-1d))", "startOfDay(now(), -1d)", "nope(nope())", "linkedTasks(nope(now()))",
    "now(now(now()))", "linkedTasks(#12, linkedTasks(#12, linkedTasks(#12)))",
)  # fmt: skip


def _fuzz_clause(random: Random) -> str:
    field, op = random.choice(FUZZ_FIELDS), random.choice(FUZZ_OPS)
    if op.endswith("EMPTY"):
        return f"{field} {op}"
    if op.endswith("IN"):
        if random.random() < 0.3:
            return f"{field} {op} {random.choice(FUZZ_VALUES)}"
        return f"{field} {op} ({', '.join(random.choice(FUZZ_VALUES) for _value in range(random.randint(1, 3)))})"
    return f"{field} {op} {random.choice(FUZZ_VALUES)}"


def _planned(text: str) -> tuple[queryplan.Plan | None, str]:
    """The plan of a text, or the code of the refusal of the part that refused it: the parser, the resolver or the
    splitter (`taskquery.CODES`, `queryplan.CODES`). Any other exception is not caught here and fails the test that
    asked."""
    try:
        return queryplan.split(queryplan.resolve(taskquery.parse(text), NAMES)), ""
    except (taskquery.QueryError, queryplan.PlanError) as refused:
        return None, refused.code


def test_the_resolver_and_the_splitter_answer_a_plan_or_their_own_refusal() -> None:
    """A deterministic fuzz: 4000 queries of known and unknown fields, every operator and values of every form.
    Each is parsed, resolved, split and - when it is a plan - evaluated over the shared rows; the only failures are
    the own refusals of the parser, the resolver and the splitter, never another exception."""
    random = Random(906)
    reader = _reader("Europe/Zurich")
    plans = refusals = 0
    seen: set[str] = set()
    for _round in range(4000):
        clauses = [_fuzz_clause(random) for _clause in range(random.randint(1, 4))]
        text = clauses[0]
        for clause in clauses[1:]:
            text = f"{random.choice(('NOT ', ''))}({text}) {random.choice(('AND', 'OR'))} {clause}"
        if random.random() < 0.3:
            text += f" ORDER BY {random.choice(FUZZ_FIELDS)} {random.choice(('ASC', 'DESC', ''))}"
        plan, code = _planned(text)
        if plan is None:
            seen.add(code)
            refusals += 1
            continue
        plans += 1
        kept = [row for row in ROWS if queryplan.matches(plan.client, row, reader)]
        assert len(queryplan.sort_rows(kept, plan.client_order)) == len(kept), text
    assert plans > 150
    assert refusals > 1500
    assert {"field_unknown", "operator", "value", "order"} <= seen <= {*queryplan.CODES, *taskquery.CODES}
    assert {"too_deep", "function_args"} <= seen  # functions inside one another: the parser's bound, the resolver's


def test_the_resolver_answers_every_text_of_the_grammar() -> None:
    """A deterministic fuzz over the grammar itself (`query_grammar.Grammar`): 4000 texts written production by
    production - every alternative of every production, with the names of fields and functions the resolver knows
    and names it does not, functions inside one another and brackets to the bounds and beyond. Each is parsed,
    resolved, split and - when it is a plan - evaluated over the shared rows and ordered; the only failures are the
    own refusals of the parser, the resolver and the splitter."""
    random = Random(906)
    known = [name for name in (*queryplan.FIELDS, "project", "urgency", "owner", "summary", "nosuch") if name != "cf"]
    grammar = Grammar(
        random,
        fields=known,
        functions=(*queryplan.FUNCTIONS, "nope"),
        words=("todo", "high", "Ada", "Security", "research", "red", "Fix", "yes", "blocks", "x"),
    )
    reader = _reader("Europe/Zurich")
    plans = refusals = 0
    seen: set[str] = set()
    for _round in range(4000):
        text, _inside = grammar.query()
        plan, code = _planned(text)
        if plan is None:
            seen.add(code)
            refusals += 1
            continue
        plans += 1
        kept = [row for row in ROWS if queryplan.matches(plan.client, row, reader)]
        assert len(queryplan.sort_rows(kept, plan.client_order)) == len(kept), text
    assert grammar.used == set(PRODUCTIONS), sorted(set(PRODUCTIONS) - grammar.used)
    assert plans > 100, plans
    assert refusals > 1500, refusals
    assert seen <= {*queryplan.CODES, *taskquery.CODES}
    assert {"too_deep", "too_many", "function_args", "function_form", "function_unknown", "value"} <= seen, seen


def test_the_hub_part_holds_ids_and_codes_only() -> None:
    """Names never reach the hub: what goes to it is the tree of IDs, codes, numbers and dates."""
    plan = _plan('topic = Security AND assignee IN (Ada, bob) AND status = TODO AND title ~ "Ada Security"')
    sent = json.dumps(plan.hub)
    for name in ("Security", "Ada", "bob", "TODO"):
        assert name not in sent
    assert plan.client == {"field": "title", "op": "~", "value": "Ada Security"}
    assert plan.hub["where"]["and"][1]["values"] == [
        "0193a000-0000-7000-8000-0000000000b1",
        "0193a000-0000-7000-8000-0000000000b2",
    ]


def test_a_query_that_cannot_be_split_is_the_clients_or_refused() -> None:
    whole = _plan("label = security OR status = todo")
    assert (whole.hub, whole.scans) == ({}, True)
    assert _plan("status = todo").scans is False
    # a predicate over a hub value the rows do not carry, in a part the client would have to evaluate
    assert _refusal("title ~ x OR task IN linkedTasks(#1)") == ("not_evaluable", "task")
    assert _refusal("NOT (title ~ x AND NOT task IN linkedTasks(#1))") == ("not_evaluable", "task")
    # joined with AND it is the hub's part
    joined = _plan("title ~ x AND task IN linkedTasks(#1)")
    assert joined.hub == {
        "where": {"field": "task", "op": "in", "list": {"fn": "linkedTasks", "args": [{"number": 1}]}}
    }
    assert queryplan._carried({"field": "status", "op": "=", "value": "todo"}) is True


def test_names_resolve_by_id_and_in_any_case() -> None:
    table = {"tables": {"topics": {"t1": "Same", "t2": "same", "t3": "Other"}}, "fields": {}}
    names = _names(table)
    assert names.id_of("topics", " other ", "topic") == "t3"
    assert (
        names.id_of("topics", "0193a000-0000-7000-8000-0000000000c9", "topic") == "0193a000-0000-7000-8000-0000000000c9"
    )
    for text, code in (("same", "value_ambiguous"), ("nope", "value_unknown")):
        with pytest.raises(queryplan.PlanError) as refused:
            names.id_of("topics", text, "topic")
        assert (refused.value.code, refused.value.name) == (code, "topic")
    with pytest.raises(queryplan.PlanError) as refused:
        names.id_of("people", "ada", "assignee")
    assert refused.value.code == "value_unknown"
    twice = _names(
        {
            "tables": {},
            "fields": {
                "t1": [{"id": "f1", "name": "Score", "type": "integer"}],
                "t2": [{"id": "f2", "name": "score", "type": "date"}],
            },
        }
    )
    assert twice.custom("f2")["type"] == "date"
    with pytest.raises(queryplan.PlanError) as refused:
        twice.custom("SCORE")
    assert (refused.value.code, refused.value.name) == ("field_ambiguous", "SCORE")
    options = {
        "id": "f",
        "name": "Phase",
        "type": "single",
        "options": [{"id": "o1", "label": "A"}, {"id": "o2", "label": "a"}],
    }
    with pytest.raises(queryplan.PlanError) as refused:
        queryplan._option(options, "A", "Phase")
    assert refused.value.code == "value_ambiguous"
    assert queryplan._option(options, "o2", "Phase") == "o2"


def test_values_of_another_form_than_the_field() -> None:
    for text, refusal in (
        ("number = 9007199254740992", ("value", "number")),
        ("task = #0", ("value", "task")),
        ('created = "2026-02-30"', ("value", "created")),
        ("priority IN (low, nope)", ("value_unknown", "priority")),
        ("assignee = startOfDay()", ("function_form", "assignee")),
        ("task IN linkedTasks(-1d)", ("function_args", "linkedTasks")),
        ("task IN linkedTasks(#1, now())", ("function_args", "linkedTasks")),
        ("label IN linkedTasks(#1)", ("function_form", "label")),
        ('cf["Score"] IN linkedTasks(#1)', ("function_form", "Score")),
        ("title = now()", ("function_form", "title")),
        ('cf["Score"] = 1.5', ("value", "Score")),
        ('cf["Due"] = tomorrow', ("value", "Due")),
    ):
        assert _refusal(text) == refusal, text
    resolved = queryplan.resolve(taskquery.parse('created >= "2026-11-21" AND number = -3 AND task = #7'), NAMES)
    assert [leaf["value"] for leaf in resolved["where"]["and"]] == ["2026-11-21", -3, {"number": 7}]


# --- evaluate ---


def test_the_evaluate_vectors_cover_both_sides() -> None:
    cases = EVALUATE["cases"]
    assert sum(case["hub"] and case["client"] for case in cases) > 80
    assert sum(not case["hub"] for case in cases) > 50
    assert EVALUATE["names"] == SPLIT["names"]


@pytest.mark.parametrize(
    "case", EVALUATE["cases"], ids=[f"{i}:{c['tz']}:{c['text'][:40]}" for i, c in enumerate(EVALUATE["cases"])]
)
def test_a_condition_selects_the_rows_the_shared_vectors_say(case: dict[str, Any]) -> None:
    resolved = queryplan.resolve(taskquery.parse(case["text"]), _names(EVALUATE["names"]))
    assert resolved["where"] == case["where"]
    plan = queryplan.split(resolved)
    assert (plan.client is None) is case["hub"]
    if not case["client"]:
        # only the hub evaluates a list function: the rows carry none of its rows
        assert not all(queryplan._carried(leaf) for leaf in queryplan._leaves(case["where"]))
        return
    reader = _reader(case["tz"])
    assert [index for index, item in enumerate(ROWS) if queryplan.matches(case["where"], item, reader)] == case[
        "matches"
    ]


@pytest.mark.parametrize("order", EVALUATE["orders"], ids=[order["text"] for order in EVALUATE["orders"]])
def test_an_order_sorts_the_rows_as_the_shared_vectors_say(order: dict[str, Any]) -> None:
    resolved = queryplan.resolve(taskquery.parse(order["text"]), _names(EVALUATE["names"]))
    assert resolved["order"] == order["order"]
    assert ("order" in queryplan.split(resolved).hub) is order["hub"]
    found = queryplan.sort_rows(list(reversed(ROWS)), order["order"])
    assert [ROWS.index(item) for item in found] == order["tasks"]


def _pair(leaf: Mapping[str, Any]) -> tuple[str, str]:
    """The field and the operator of a clause; a custom field stands for its type."""
    written = leaf["field"]
    return (written if isinstance(written, str) else f"cf:{written['type']}"), str(leaf["op"])


def _pairs() -> list[tuple[str, str]]:
    """Every pair of a field and an operator the tool's tables allow (equal to `contracts/query/fields.json`,
    `test_the_tables_are_the_field_lists_of_the_contract`): what a second implementation must answer."""
    named = [(name, op) for name, entry in queryplan.FIELDS.items() for op in queryplan.operators(entry)]
    return [*named, *((f"cf:{kind}", op) for kind, found in queryplan.CUSTOM_OPERATORS.items() for op in found)]


CLAUSES: list[dict[str, Any]] = EVALUATE["clauses"]
EMPTINESS = (queryplan.EMPTY, queryplan.NOT_EMPTY)
NEGATIVE = (queryplan.NE, queryplan.UNLIKE, queryplan.NOT_IN)
HELD_RULE: Mapping[str, tuple[bool | None, bool | None, bool | None, bool | None]] = {
    "matching": (True, True, None, None),
    "other": (False, False, None, None),
    "value": (None, None, False, True),
    "missing": (False, False, True, False),
    "wrong_type": (False, False, True, False),
    "locked": (False, False, False, False),
    "unknown_code": (False, False, False, True),
    "beside_locked": (True, True, False, True),
    "part_locked_hit": (True, False, False, True),
    "part_locked_miss": (False, False, False, True),
}
"""What an item of `clauses` answers by what it holds (`held`) - to a positive comparison, to a negative one (`!=`,
`!~`, `NOT IN`), to `empty`, to `not_empty`; None: no such item. The rule of ADR-906 section 6, written here a second
time and not read from the evaluator: a value of another type than its field is no value, like a missing one; a
locked field passes nothing; a code the client does not know passes no comparison and is a value; a field that is
readable beside locked ones is read as it is; and of `text` with one part locked only what is certain passes - a
readable text that is found passes the positive comparison and fails the negative one, one that is not found passes
neither, and the field is not empty."""


def _ruled(held: str, op: str) -> bool | None:
    positive, negative, empty, not_empty = HELD_RULE[held]
    if op in EMPTINESS:
        return empty if op == queryplan.EMPTY else not_empty
    return negative if op in NEGATIVE else positive


def test_a_field_of_the_ticket_is_locked_on_its_own_and_the_fields_of_a_task_together() -> None:
    """The three answers of `_sealed_value`. `sealed.meta_locked` names the locked fields of the ticket, each on
    its own; `sealed.locked` locks the labels and the custom field values together; neither hides a field of the
    other. `text` over title and description: locked when one part is locked and the other no text, `Partly` with
    the readable texts when the other is a text."""
    assert set(queryplan.TICKET_FIELDS) == {
        str(entry.row) for entry in queryplan.CLIENT_FIELDS.values() if entry.kind == queryplan.TEXT
    } - {"text"}
    score = {"cf": "0193a000-0000-7000-8000-0000000000e1", "type": "integer"}
    held = {"title": "A", "description": "b", "repository": "o/r", "github_org": "o", "labels": ["x"]}
    sealed = {**held, "values": {score["cf"]: 5}}
    value = queryplan._sealed_value
    for name in queryplan.TICKET_FIELDS:
        others = [key for key in queryplan.TICKET_FIELDS if key != name]
        assert value(name, {**sealed, "meta_locked": [name]}) is queryplan.LOCKED
        assert value(name, {**sealed, "meta_locked": others, "locked": True}) == held[name]
        assert value(name, {"meta_locked": others}) is None
        assert value(name, {**sealed, "meta_locked": True}) == held[name]  # no list: no field is named
    for written in ("label", score):
        assert value(written, {**sealed, "locked": True}) is queryplan.LOCKED
        assert value(written, {**sealed, "meta_locked": list(queryplan.TICKET_FIELDS)}) not in (None, queryplan.LOCKED)
        assert value(written, {"meta_locked": list(queryplan.TICKET_FIELDS)}) is None
    assert value("text", sealed) == ["A", "b"]
    assert value("text", {**sealed, "meta_locked": ["repository"]}) == ["A", "b"]
    assert value("text", {**sealed, "meta_locked": ["title"]}) == queryplan.Partly(("b",))
    assert value("text", {**sealed, "meta_locked": ["description"]}) == queryplan.Partly(("A",))
    assert value("text", {**sealed, "meta_locked": ["title", "description"]}) is queryplan.LOCKED
    assert value("text", {"title": 7, "meta_locked": ["description"]}) is queryplan.LOCKED
    assert value("text", {"description": "", "meta_locked": ["title"]}) is queryplan.LOCKED
    assert value("text", {"title": "", "meta_locked": ["github_org"]}) is None
    assert repr(queryplan.LOCKED) == "LOCKED"


def test_the_evaluate_vectors_hold_every_pair_of_a_field_and_an_operator() -> None:
    """The web client's evaluator (WM-11) is built from the vectors alone, so they lack no pair the field lists
    allow: every pair is in a case over the shared rows - the hub fields there against the hub's tables as well -
    and has one clause of `clauses` with a value that matches, one that does not, a missing one and one of another
    type (for `empty` and `not_empty`: a value, a missing one, one of another type). A field or an operator that a
    package adds to the tables fails this test until its vectors exist."""
    pairs = _pairs()
    # with the five fields of WM-03, the three of the time (WM-16b), the two dates (WM-09) and the sprint and the points
    # (WM-07)
    assert len(pairs) == len(set(pairs)) == 302
    in_cases = {_pair(leaf) for case in EVALUATE["cases"] for leaf in queryplan._leaves(case["where"])}
    assert [pair for pair in pairs if pair not in in_cases] == []
    held: dict[tuple[str, str], set[str]] = {}
    for clause in CLAUSES:
        assert set(clause["where"]) <= {"field", "op", "value", "values"}, clause["text"]  # one clause, no tree
        assert _pair(clause["where"]) not in held, clause["text"]
        held[_pair(clause["where"])] = {item["held"] for item in clause["items"]}
    assert set(held) == set(pairs)
    for (name, op), kinds in held.items():
        wanted = {"value"} if op in EMPTINESS else {"matching", "other"}
        assert kinds >= wanted | {"missing", "wrong_type"}, (name, op)
        assert kinds <= set(HELD_RULE), (name, op)
        # a locked row for every sealed field, a code of a newer hub for every field of codes; for a field of the
        # ticket the row of a locked older event with a readable newer one - the field is readable beside locked
        # ones -, and for `text` its two parts, one of them locked
        assert ("locked" in kinds) is (name not in queryplan.HUB_FIELDS), (name, op)
        assert ("beside_locked" in kinds) is (name in queryplan.TICKET_FIELDS or name == "cf:text"), (name, op)
        partly = {"part_locked_miss"} if op in EMPTINESS else {"part_locked_hit", "part_locked_miss"}
        assert kinds & {"part_locked_hit", "part_locked_miss"} == (partly if name == "text" else set()), (name, op)
        assert ("unknown_code" in kinds) is (name in queryplan.HUB_FIELDS and bool(queryplan.FIELDS[name].codes))


@pytest.mark.parametrize("clause", CLAUSES, ids=[clause["text"][:50] for clause in CLAUSES])
def test_a_clause_answers_every_single_value_as_the_shared_vectors_say(clause: dict[str, Any]) -> None:
    """`clauses` of `evaluate.json`: one clause against single rows. The answer the file states is the answer of the
    rule its `held` names (`HELD_RULE`) and the answer of the evaluator; a hub value of another kind than its field
    is named by `row_problem` and never evaluated. A `locked` item passes neither the clause nor either question
    for an empty value."""
    where = clause["where"]
    written = where["field"]
    assert queryplan.resolve(taskquery.parse(clause["text"]), _names(EVALUATE["names"]))["where"] == where
    op = where["op"]
    reader = _reader()
    for item in clause["items"]:
        assert set(item) <= {"held", "row", "sealed", "match", "problem", "passed_over"}, item
        row = {"row": item.get("row", {}), "sealed": item.get("sealed", {})}
        assert queryplan.row_problem(row["row"]) == item.get("problem"), item
        if "problem" in item:
            assert (item["held"], "match" in item) == ("wrong_type", False), item
            continue
        if item["held"] == "locked":
            for asked in EMPTINESS:
                assert queryplan.matches({"field": written, "op": asked}, row, reader) is False, item
        if item["held"] in ("locked", "beside_locked", "part_locked_hit", "part_locked_miss"):
            assert item["sealed"].get("locked") is True or item["sealed"]["meta_locked"], item
        ruled = _ruled(item["held"], op)
        assert item["match"] is ruled, item
        assert queryplan.matches(where, row, reader) is ruled, item
        # `NOT` is the plain negation, also over no value
        assert queryplan.matches({"not": where}, row, reader) is not ruled, item
        # what the readable fields fix of the answer, and whether the row is one a lock kept out (`count.locked`)
        known = _fixed(item["held"], op)
        assert queryplan._known_answer(where, row, reader) is known, item
        assert known in (None, ruled), item
        assert item.get("passed_over", False) is (known is None), item
        assert queryplan.passed_over(where, row, reader) is (known is None), item
        assert queryplan._known_answer({"not": where}, row, reader) is (None if known is None else not known), item
        assert queryplan.passed_over({"not": where}, row, reader) is False, item  # no answer is unknown and true


def _fixed(held: str, op: str) -> bool | None:
    """The answer of a clause as far as the readable fields fix it, written a second time (ADR-906 section 6): a
    locked field fixes nothing; of `text` with one part locked the field is not empty, a readable text that is found
    fixes every comparison, and one that is not found fixes none; everything else is the answer itself."""
    if held == "locked":
        return None
    if held == "part_locked_miss" and op not in EMPTINESS:
        return None
    return _ruled(held, op)


def test_a_row_is_passed_over_only_when_a_locked_field_decides() -> None:
    """`passed_over`, the count `locked` of a scan: a row the condition does not select and whose answer hangs on a
    locked field. `AND` is false with one false part and `OR` true with one true part whatever the unknown ones
    hold; a row that is selected - also through `NOT` over a locked clause - is not passed over; no condition
    passes nothing over."""
    reader = _reader()
    row = {"row": {"number": 1}, "sealed": {"title": None, "meta_locked": ["title"], "labels": ["x"], "values": {}}}
    locked = {"field": "title", "op": "~", "value": "a"}
    true = {"field": "label", "op": "=", "value": "x"}
    false = {"field": "label", "op": "=", "value": "y"}
    hub_true = {"field": "number", "op": "=", "value": 1}
    hub_false = {"field": "number", "op": "=", "value": 2}
    cases: list[tuple[dict[str, Any] | None, bool | None, bool]] = [
        (None, True, False),
        (locked, None, True),
        ({"not": locked}, None, False),  # selected: the plain negation
        (true, True, False),
        (false, False, False),
        (hub_true, True, False),
        (hub_false, False, False),
        ({"and": [locked, true]}, None, True),
        ({"and": [true, locked]}, None, True),
        ({"and": [locked, false]}, False, False),
        ({"and": [false, locked]}, False, False),
        ({"and": [locked, hub_false]}, False, False),
        ({"and": [true, hub_true]}, True, False),
        ({"or": [locked, true]}, True, False),
        ({"or": [true, locked]}, True, False),
        ({"or": [locked, false]}, None, True),
        ({"or": [false, locked]}, None, True),
        ({"or": [false, hub_false]}, False, False),
        ({"not": {"and": [locked, false]}}, True, False),
        ({"not": {"or": [locked, true]}}, False, False),
        ({"not": {"or": [locked, false]}}, None, False),
        ({"and": [{"or": [locked, false]}, {"not": false}]}, None, True),
        ({"and": [{"not": locked}, hub_true]}, None, False),
    ]
    for node, known, over in cases:
        if node is not None:
            assert queryplan._known_answer(node, row, reader) is known, node
            if known is not None:
                assert queryplan.matches(node, row, reader) is known, node
        assert queryplan.passed_over(node, row, reader) is over, node


JSON_VALUES: tuple[Any, ...] = (
    None, True, False, 0, 5, -1, 2.5, 7.0, 10**30, 1e30, 2**53, 2**53 - 1, -(2**53), float("inf"), float("nan"), "",
    " ", "x", "5", "yes", "2026-11-21", "2026-02-30", "0000-01-01", "0001-01-01", "9999-12-31",
    "2026-11-21T00:00:00.000Z", "20261121", [], {}, [1], ["x"], ["x", 5, None, "", "y"], [[]], [{}], [""],
    {"a": 1}, {"x": "x"},
)  # fmt: skip
"""JSON values of every type, and texts and numbers at the edges of the types of the sealed fields."""
TYPED_VALUES: Mapping[str, tuple[tuple[Any, Any], ...]] = {
    queryplan.TEXT: tuple((held, held) for held in JSON_VALUES if isinstance(held, str) and held != ""),
    queryplan.LABELS: ((["x"], ["x"]), (["x", 5, None, "", "y"], ["x", "y"])),
    "integer": ((0, 0), (5, 5), (-1, -1), (2**53 - 1, 2**53 - 1)),
    "date": (("2026-11-21", "2026-11-21"), ("0001-01-01", "0001-01-01"), ("9999-12-31", "9999-12-31")),
    "bool": ((True, True), (False, False)),
}
"""Per type of a sealed field: the values of `JSON_VALUES` that are a value of the type, each with the value read
from it. Every other value of the list is no value of that type."""


def _typed(kind: str, held: Any) -> Any:
    """What `TYPED_VALUES` says a value is for a type; None: no value. Values are told apart with their JSON type:
    `True`, `1` and `1.0` are three values."""
    table = TYPED_VALUES[{"single": queryplan.TEXT, "multi": queryplan.LABELS}.get(kind, kind)]
    found = [read for given, read in table if type(given) is type(held) and repr(given) == repr(held)]
    return found[0] if found else None


def test_a_sealed_value_that_is_not_of_the_type_of_its_field_is_no_value() -> None:
    """`usable`, the one step every clause and every order reads a sealed value through: per type of a sealed field
    every JSON value is the value the table says or no value. Then every operator the tables allow, for every
    sealed field, over every JSON value: a value that is no value of the type passes no comparison - also `!=`,
    `NOT IN` and `!~` -, passes `IS EMPTY` and fails `IS NOT EMPTY`, and is ordered last."""
    assert set(queryplan.TYPED) == {queryplan.TEXT, queryplan.LABELS, *queryplan.CUSTOM_OPERATORS}
    assert {entry.kind for entry in queryplan.CLIENT_FIELDS.values()} == {queryplan.TEXT, queryplan.LABELS}
    for kind in queryplan.TYPED:
        for held in JSON_VALUES:
            found, wanted = queryplan.usable(kind, held), _typed(kind, held)
            assert found == wanted, (kind, held)
            assert type(found) is type(wanted), (kind, held)
        assert sum(_typed(kind, held) is not None for held in JSON_VALUES) >= 2, kind
    reader = _reader()
    by_pair = {_pair(clause["where"]): clause["where"] for clause in CLAUSES}
    checked = 0
    for (name, op), where in by_pair.items():
        if name in queryplan.HUB_FIELDS:
            continue
        kind = queryplan._kind(where["field"])
        for held in JSON_VALUES:
            if _typed(kind, held) is not None:
                continue
            if name == "text":
                sealed: dict[str, Any] = {"title": held, "description": held}
            elif name.startswith("cf:"):
                sealed = {"values": {where["field"]["cf"]: held}}
            else:
                sealed = {str(queryplan.FIELDS[name].row): held}
            item = {"row": {"task_id": "x"}, "sealed": sealed}
            assert queryplan.matches(where, item, reader) is (op == queryplan.EMPTY), (name, op, held)
            checked += 1
    assert checked > 2500
    # the values of a task that are no object hold no value of any field
    phase = by_pair["cf:single", "!="]
    for values in (None, 7, "x", [phase["field"]["cf"]], True):
        assert queryplan.matches(phase, {"row": {}, "sealed": {"values": values}}, reader) is False
        assert queryplan.matches(by_pair["cf:single", "empty"], {"row": {}, "sealed": {"values": values}}, reader)


def test_no_condition_passes_every_row_and_a_row_without_a_usable_value_is_ordered_last() -> None:
    reader = _reader()
    assert all(queryplan.matches(None, item, reader) for item in ROWS)
    score = "0193a000-0000-7000-8000-0000000000e1"
    odd = {"row": {"task_id": "x"}, "sealed": {"values": {score: "five"}, "labels": None}}
    assert queryplan.matches({"field": {"cf": score, "type": "integer"}, "op": ">=", "value": 1}, odd, reader) is False
    assert queryplan.matches({"field": {"cf": score, "type": "integer"}, "op": "!=", "value": 1}, odd, reader) is False
    assert queryplan.matches({"field": {"cf": score, "type": "text"}, "op": "~", "value": "fiv"}, odd, reader) is True
    assert queryplan.matches({"field": "label", "op": "empty"}, odd, reader) is True
    assert queryplan.matches({"field": "status", "op": "=", "value": "todo"}, odd, reader) is False
    assert queryplan.matches({"field": "situation", "op": "empty"}, odd, reader) is True
    # a row without a usable value is ordered last, whatever the direction: a value of another type, a locked task
    rows = [
        odd,
        {"row": {"task_id": "y"}, "sealed": {"values": {score: 5}}},
        {"row": {"task_id": "z"}, "sealed": {"values": {score: 7}}},
        {"row": {"task_id": "w"}, "sealed": {"values": {score: 9}, "locked": True}},
        {"row": {"task_id": "v"}, "sealed": {"values": {score: 2**53}}},
    ]

    def order(written: Any, direction: str) -> list[str]:
        found = queryplan.sort_rows(rows, [{"field": written, "dir": direction}])
        return [item["row"]["task_id"] for item in found]

    assert order({"cf": score, "type": "integer"}, "desc") == ["z", "y", "x", "w", "v"]
    assert order({"cf": score, "type": "integer"}, "asc") == ["y", "z", "x", "w", "v"]
    assert order({"cf": score, "type": "text"}, "asc") == ["x", "z", "y", "w", "v"]
    assert [item["row"]["task_id"] for item in queryplan.sort_rows(rows, [])] == ["z", "y", "x", "w", "v"]
    days = [
        {"row": {"task_id": "a"}, "sealed": {"values": {score: "2026-11-21"}, "title": "b"}},
        {"row": {"task_id": "b"}, "sealed": {"values": {score: "tomorrow"}, "title": 7}},
        {"row": {"task_id": "c"}, "sealed": {"values": {score: "1850-06-01"}, "title": " A "}},
        {"row": {"task_id": "d"}, "sealed": {"values": {score: "2026-02-30"}, "title": ""}},
    ]
    by_day = queryplan.sort_rows(days, [{"field": {"cf": score, "type": "date"}, "dir": "asc"}])
    assert [item["row"]["task_id"] for item in by_day] == ["c", "a", "d", "b"]
    by_title = queryplan.sort_rows(days, [{"field": "title", "dir": "desc"}])
    assert [item["row"]["task_id"] for item in by_title] == ["a", "c", "d", "b"]
    # a locked ticket and a task without a title have no place among the titles: both after every title, in either
    # direction, among themselves by the task ID descending - whichever of the two a task is
    unknown = {"row": {"task_id": "e"}, "sealed": {"title": "zz", "meta_locked": ["title"]}}
    for direction, first in (("desc", ["a", "c"]), ("asc", ["c", "a"])):
        found = queryplan.sort_rows([*days, unknown], [{"field": "title", "dir": direction}])
        assert [item["row"]["task_id"] for item in found] == [*first, "e", "d", "b"]


def _accepts(text: str) -> bool:
    """Whether the parser, the resolver and the splitter take the text; their only refusals are their own."""
    return _planned(text)[0] is not None


def _runs(text: str) -> None:
    """The client part of an accepted query is evaluated over the shared rows in zones at both ends of the offsets."""
    plan = _plan(text)
    assert plan.client is not None, text
    for zone in ("UTC", "Pacific/Kiritimati", "Etc/GMT+12", "America/St_Johns"):
        kept = [row for row in ROWS if queryplan.matches(plan.client, row, _reader(zone))]
        assert len(queryplan.sort_rows(kept, plan.client_order)) == len(kept)


def test_the_resolver_takes_the_times_the_shared_vectors_say() -> None:
    """`values.json`: every instant, day and duration at an edge is taken or refused by the tool exactly as the file
    says, which the hub's check of a tree is tested against as well. A value the resolver takes can be computed by
    everything after it: it is evaluated here in a client part."""
    runs = _runs
    for row in VALUES["instants"]:
        assert (querydays.parse_instant(row["text"]) is not None) is row["ok"], row
        for text in (f'created = "{row["text"]}"', f'title ~ zz OR closed > "{row["text"]}"'):
            assert _accepts(text) is row["ok"], text
        # a date field holds days, never an instant
        assert _accepts(f'cf["Due"] = "{row["text"]}"') is False
        if row["ok"]:
            for op in ("=", "!=", "<", "<=", ">", ">="):
                runs(f'title ~ zz OR updated {op} "{row["text"]}"')
    for row in VALUES["days"]:
        assert (querydays.parse_day(row["text"]) is not None) is row["ok"], row
        assert _accepts(f"created = {row['text']}") is row["ok"], row
        assert _accepts(f'created = "{row["text"]}"') is row["ok"], row  # a quoted day is a day as well
        if row["ok"]:
            for op in ("=", "!=", "<", "<=", ">", ">="):
                runs(f'title ~ zz OR closed {op} {row["text"]} OR cf["Due"] {op} {row["text"]}')
    for row in VALUES["durations"]:
        assert (querydays.parse_duration(row["text"]) is not None) is row["ok"], row
        assert _accepts(f"created = {row['text']}") is row["ok"], row
        assert _accepts(f"created = startOfDay({row['text']})") is row["ok"], row
        if row["ok"]:
            written = row["text"]
            runs(f'title ~ zz OR created >= {written} OR closed < endOfWeek({written}) OR cf["Due"] <= {written}')
            runs(f"title ~ zz OR updated = startOfDay({written}) OR closed != endOfDay({written})")


def test_the_resolver_takes_the_numbers_and_zones_the_shared_vectors_say() -> None:
    runs = _runs
    for row in VALUES["integers"]:
        assert _accepts(f"number = {row['value']}") is row["ok"], row
        assert _accepts(f'cf["Score"] = {row["value"]}') is row["ok"], row
        if row["ok"]:
            runs(f'title ~ zz OR number < {row["value"]} OR cf["Score"] >= {row["value"]}')
    for row in VALUES["task_numbers"]:
        if row["value"] >= 0:
            assert _accepts(f"task = #{row['value']}") is row["ok"], row
            assert _accepts(f"task IN linkedTasks(#{row['value']})") is row["ok"], row
    for row in VALUES["zones"]:
        assert (querydays.zone_of(row["name"]) is not None) is row["ok"], row
    assert str(querydays.zone_of("UTC")) == "UTC"


def test_a_zone_is_asked_against_the_list_of_names_not_the_file_system(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool's rule is the hub's: a name is a zone only when the zone database lists it. On a file system that
    ignores case the loader would take `Europe/zurich`; with a loader that takes every name those names are still
    none, and a listed name whose file cannot be read is none either."""
    assert "Europe/Zurich" in querydays.zone_names()
    monkeypatch.setattr(querydays, "ZoneInfo", lambda _name: UTC)
    assert querydays.zone_of("Europe/Zurich") is UTC
    for name in ("Europe/zurich", "Europe/ZURICH", "Etc/utc", "America/argentina/Buenos_Aires", "Europe/Nowhere"):
        assert querydays.zone_of(name) is None, name

    def unreadable(_name: str) -> Any:
        raise OSError("no zone file")

    monkeypatch.setattr(querydays, "ZoneInfo", unreadable)
    assert querydays.zone_of("Europe/Zurich") is None
    assert querydays.zone_of("UTC") is UTC


def test_the_tools_rules_are_the_hubs_rules_in_the_contract() -> None:
    """What a pattern of the contract can state of a value, it states, and the tool's rule is that pattern: the
    zone name of `tz` in the four request schemas, a duration, the bounds of an integer."""
    api = CONTRACTS / "api"
    patterns = {
        json.loads((api / f"{name}.request.json").read_text(encoding="utf-8"))["properties"]["tz"]["pattern"]
        for name in ("workgroup-tasks", "orgs-tasks", "orgs-tasks-counts", "me-tasks-counts")
    }
    assert patterns == {f"^({querydays.UTC_NAME}|{querydays.ZONE_RE.pattern})$"}
    objects = json.loads((api / "objects.json").read_text(encoding="utf-8"))["$defs"]
    duration = objects["query_duration"]["properties"]["duration"]["pattern"]
    assert re.sub(r"[()]", "", querydays.DURATION_RE.pattern) == duration.strip("^$")
    integer = next(item for item in objects["query_value"]["anyOf"] if item.get("type") == "integer")
    assert (integer["minimum"], integer["maximum"]) == (-queryplan.NUMBER_MAX, queryplan.NUMBER_MAX)


def test_a_function_takes_a_person(monkeypatch: pytest.MonkeyPatch) -> None:
    """The argument kind `user` (the hub's `ARGUMENT_KINDS`): a function a later package enters in `FUNCTIONS` takes
    a person - a name or an ID of the organization, or `currentUser()` - and the hub part carries the user's ID or
    the function for the hub to resolve."""
    watched = queryplan.Function(
        queryplan.TASK, args=(queryplan.USER, queryplan.CODE), optional=1, codes=("x",), is_list=True
    )
    monkeypatch.setitem(cast(dict[str, Any], queryplan.FUNCTIONS), "watchedBy", watched)
    monkeypatch.setitem(queryplan._FUNCTION_NAMES, "watchedby", "watchedBy")
    # a function of a person that takes a person: as an argument it would nest, which the hub does not take
    same = queryplan.Function(queryplan.USER, args=(queryplan.USER,), optional=1)
    monkeypatch.setitem(cast(dict[str, Any], queryplan.FUNCTIONS), "sameAs", same)
    monkeypatch.setitem(queryplan._FUNCTION_NAMES, "sameas", "sameAs")
    ada = "0193a000-0000-7000-8000-0000000000b1"

    def args(text: str) -> Any:
        return _plan(text).hub["where"]["list"]["args"]

    assert args("task IN watchedBy(Ada)") == [ada]
    assert args(f"task IN watchedBy({ada}, X)") == [ada, "x"]
    assert args("task NOT IN watchedBy(currentUser())") == [{"fn": "currentUser", "args": []}]
    assert args("task IN watchedBy(sameAs())") == [{"fn": "sameAs", "args": []}]
    assert _plan("assignee = sameAs(Ada)").hub["where"]["value"] == {"fn": "sameAs", "args": [ada]}
    for text in (
        "task IN watchedBy(nobody)",
        "task IN watchedBy(now())",
        "task IN watchedBy(currentUser(1))",
        "task IN watchedBy(watchedBy(Ada))",
        "task IN watchedBy(sameAs(Ada))",
        "task IN watchedBy(-7d)",
        "task IN watchedBy()",
    ):
        assert _refusal(text) == ("function_args", "watchedBy"), text
    # a function inside a function inside a function is no text of the language: the parser's refusal, at its name
    with pytest.raises(taskquery.QueryError) as refused:
        taskquery.parse("task IN watchedBy(sameAs(currentUser()))")
    assert (refused.value.code, refused.value.position) == ("too_deep", 25)


def test_every_function_of_a_time_has_its_own_row() -> None:
    """A function that answers one time is computed by its own row of `MOMENTS`, never by the form of its name: the
    rows are exactly the functions of the table that answer a time, each row is the rule of days for its unit and
    edge, and a function without a row is a `KeyError` where it would be computed."""
    timed = {name for name, entry in queryplan.FUNCTIONS.items() if entry.result == queryplan.TIME}
    assert set(queryplan.MOMENTS) == timed
    assert all(not queryplan.FUNCTIONS[name].is_list and queryplan.FUNCTIONS[name].reader for name in timed)
    zone = ZoneInfo("Europe/Zurich")
    now = datetime(2026, 11, 21, 12, 0, 0, 123000, tzinfo=UTC)  # a Saturday
    expected = {
        "now": now,
        "startOfDay": querydays.start_of(querydays.DAY, now, zone),
        "endOfDay": querydays.end_of(querydays.DAY, now, zone),
        "startOfWeek": querydays.start_of(querydays.WEEK, now, zone),
        "endOfWeek": querydays.end_of(querydays.WEEK, now, zone),
    }
    assert set(expected) == timed
    assert len(set(expected.values())) == len(expected)
    reader = queryplan.Reader("u", now, zone)
    for name, moment in expected.items():
        assert queryplan._moment_of({"fn": name, "args": []}, reader) == moment, name
    # a function of a time that a later package entered in the table only
    with pytest.raises(KeyError):
        queryplan._moment_of({"fn": "startOfSprint", "args": []}, reader)


def test_an_end_names_the_last_day_of_its_day_or_week() -> None:
    """A day of the calendar against an end (`ENDS`): the end is the first instant after its day or week, so the day
    it names is the last one of that day or week, in the reader's zone - never the following day; a start and now name
    the day they fall on."""
    assert queryplan.ENDS.issubset(queryplan.MOMENTS)
    now = datetime(2026, 11, 21, 23, 30, 0, tzinfo=UTC)  # a Saturday in UTC, Sunday 00:30 in Zurich
    for zone, today, tomorrow, sunday in (
        (UTC, "2026-11-21", "2026-11-22", "2026-11-22"),
        (ZoneInfo("Europe/Zurich"), "2026-11-22", "2026-11-23", "2026-11-22"),
        (ZoneInfo("Pacific/Kiritimati"), "2026-11-22", "2026-11-23", "2026-11-22"),
    ):
        reader = queryplan.Reader("u", now, zone)
        assert queryplan._day_of({"fn": "endOfDay", "args": []}, reader) == today
        assert queryplan._day_of({"fn": "startOfDay", "args": []}, reader) == today
        assert queryplan._day_of({"fn": "now", "args": []}, reader) == today
        assert queryplan._day_of({"fn": "endOfWeek", "args": []}, reader) == sunday
        assert queryplan._day_of({"fn": "endOfDay", "args": [{"duration": "1d"}]}, reader) == tomorrow
        assert queryplan._day_of("2026-11-30", reader) == "2026-11-30"


def test_a_row_of_another_shape_is_named() -> None:
    """`row_problem`: a value of a hub field that is not of the field's kind names the field; a field the row does
    not hold is no problem. Every row of the shared vectors fits."""
    assert [queryplan.row_problem(item["row"]) for item in ROWS] == [None] * len(ROWS)
    assert queryplan.row_problem({}) is None
    assert queryplan.row_problem({"task_id": "t", "attention": None, "closed_at": None}) is None
    good = dict(ROWS[0]["row"])
    for key, value, name in (
        ("number", "1", "number"), ("number", True, "number"), ("number", 1.0, "number"),
        ("created_at", 1795262400, "created"), ("created_at", "yesterday", "created"),
        ("created_at", "2026-02-31T00:00:00.000Z", "created"), ("closed_at", "0000-01-01T00:00:00.000Z", "closed"),
        ("created_at", "2026-11-20T23:30:00Z", "created"), ("created_at", "2026-11-20T23:30:00.000+00:00", "created"),
        ("last_activity_at", ["2026-11-20T23:30:00.000Z"], "updated"), ("closed_at", {}, "closed"),
        ("status", 3, "status"), ("urgency", ["high"], "priority"), ("state", {"a": 1}, "state"),
        ("task_id", 7, "task"), ("wg_id", 7, "workgroup"), ("topic_id", [], "topic"), ("assignee_id", 0, "assignee"),
        ("owner_id", False, "reporter"), ("attention", {"overview": 5}, "overview"),
        ("attention", {"situation": ["todo"]}, "situation"),
    ):  # fmt: skip
        assert queryplan.row_problem({**good, key: value}) == name, (key, value)
    # a row holds any time of the calendar, also outside the years a query names
    far = {
        "row": {**good, "created_at": "9999-12-31T23:59:59.999Z", "closed_at": "0001-01-01T00:00:00.000Z"},
        "sealed": {},
    }
    assert queryplan.row_problem(far["row"]) is None
    late = {"field": "created", "op": ">", "value": "2999-12-31T23:59:59.999Z"}
    assert queryplan.matches(late, far, _reader()) is True
    for zone in ("Pacific/Kiritimati", "Etc/GMT+12"):
        assert queryplan.matches({"field": "closed", "op": "<", "value": "1900-01-01"}, far, _reader(zone)) is True
        assert queryplan.matches({"field": "created", "op": ">", "value": "2999-12-31"}, far, _reader(zone)) is True
    # an attention record of another type holds no overview and no situation
    assert queryplan.row_problem({**good, "attention": "none"}) is None
    # a code this client does not know is a text: it fits, passes no clause that names codes and is ordered last
    newer = {"row": {**good, "urgency": "critical", "task_id": "n"}, "sealed": {}}
    assert queryplan.row_problem(newer["row"]) is None
    reader = _reader()
    assert queryplan.matches({"field": "priority", "op": ">=", "value": "low"}, newer, reader) is False
    by_priority = [{"field": "priority", "dir": "asc"}]
    assert [item["row"]["task_id"] for item in queryplan.sort_rows([newer, ROWS[0]], by_priority)][-1] == "n"


FUZZ_HELD: tuple[Any, ...] = (
    None, True, False, 0, 5, -1, 2.5, 10**30, "", "todo", "high", "critical", "x", "2026-11-21",
    "2026-11-21T12:00:00.000Z",
    "0193a000-0000-7000-8000-0000000000b1", "0193a000-0000-7000-8000-0000000000d1", [], {}, [1], ["x"], [[]], [{}],
    {"a": 1}, [None], ["0193a000-0000-7000-8000-0000000000d1", 5, None, {}],
)  # fmt: skip


def test_the_evaluator_reads_any_row_it_accepted_and_any_sealed_values() -> None:
    """A deterministic fuzz of the client's evaluation: rows whose hub values are of any JSON type - evaluated only
    when `row_problem` accepts them, as the tool does - and sealed values of any JSON type, which a member wrote and
    nobody checked. Every condition and every order of the shared vectors is applied; none ever fails."""
    random = Random(906)
    reader = _reader("Europe/Zurich")
    conditions = [case["where"] for case in EVALUATE["cases"] if case["client"]]
    orders = [order["order"] for order in EVALUATE["orders"]]
    keys = sorted({str(entry.row).split(".")[0] for entry in queryplan.HUB_FIELDS.values()})
    customs = sorted({key for item in ROWS for key in item["sealed"]["values"]})
    items: list[dict[str, Any]] = []
    refused = 0
    for _round in range(3000):
        base = random.choice(ROWS)
        row = dict(base["row"])
        for key in random.sample(keys, random.randint(0, 3)):
            row[key] = random.choice(FUZZ_HELD)
        if random.random() < 0.2:
            row["attention"] = {name: random.choice(FUZZ_HELD) for name in ("overview", "situation")}
        if random.random() < 0.1:
            del row[random.choice(sorted(row))]
        sealed = {
            **{key: random.choice((base["sealed"].get(key), random.choice(FUZZ_HELD))) for key in base["sealed"]},
            "values": {
                key: random.choice(FUZZ_HELD) for key in random.sample(customs, random.randint(0, len(customs)))
            },
            "locked": random.choice((False, False, True, None, "yes")),
        }
        if queryplan.row_problem(row) is not None:
            refused += 1
            continue
        items.append({"row": row, "sealed": sealed})
    assert refused > 500
    assert len(items) > 800
    for where in conditions:
        assert all(type(queryplan.matches(where, item, reader)) is bool for item in items)
    for order in orders:
        assert len(queryplan.sort_rows(items, order)) == len(items)
    # and every plan the resolver fuzz accepts: its client part, its hub part where the rows carry every value of
    # it (as a client evaluates a query that cannot be split), and its order, over rows of any shape
    sample = items[:200]
    plans = rounds = 0
    while plans < 200:  # as many texts as it takes for 200 plans, whatever the seed (about one text in fourteen)
        rounds += 1
        assert rounds <= 40_000, plans
        clauses = [_fuzz_clause(random) for _clause in range(random.randint(1, 3))]
        text = f" {random.choice(('AND', 'OR'))} ".join(clauses)
        if random.random() < 0.3:
            text += f" ORDER BY {random.choice(FUZZ_FIELDS)} {random.choice(('ASC', 'DESC'))}"
        plan = _planned(text)[0]
        if plan is None:
            continue
        plans += 1
        parts = [plan.client]
        hub_where = plan.hub.get("where")
        if hub_where is not None and all(queryplan._carried(leaf) for leaf in queryplan._leaves(hub_where)):
            parts.append(hub_where)
        for part in parts:
            assert all(type(queryplan.matches(part, item, reader)) is bool for item in sample), text
        order = plan.client_order or plan.hub.get("order") or []
        assert len(queryplan.sort_rows(sample, order)) == len(sample), text


def test_the_tools_zone_check_answers_a_zone_or_none_whatever_the_name() -> None:
    random = Random(906)
    parts = (
        *("Europe", "America", "Zurich", "New_York", "Etc", "GMT+1", "UTC", "posix", "right", "zone.tab", "tzdata.zi"),
        *("leapseconds", "localtime", "..", ".", "", "x" * 33, "\x00", "Zürich", "a b", "-", "0"),
    )
    zones = 0
    for _round in range(3000):
        found = querydays.zone_of("/".join(random.choice(parts) for _part in range(random.randint(1, 4))))
        zones += found is not None
        assert found is None or datetime(2026, 7, 15, 12, tzinfo=found).utcoffset() is not None
    assert 20 < zones < 1500


def test_an_instant_is_its_millisecond() -> None:
    """The rows carry milliseconds: now with its microseconds is compared as its millisecond, as the hub compares."""
    reader = queryplan.Reader("u", datetime(2026, 11, 21, 12, 0, 0, 123456, tzinfo=UTC))
    item = {"row": {"task_id": "x", "created_at": "2026-11-21T12:00:00.123Z"}, "sealed": {}}
    for value in ({"fn": "now", "args": []}, {"duration": "0m"}):
        found = {
            op: queryplan.matches({"field": "created", "op": op, "value": value}, item, reader)
            for op in ["=", "!=", "<", "<=", ">", ">="]
        }
        assert found == {"=": True, "!=": False, "<": False, "<=": True, ">": False, ">=": True}, value


# --- the rule of days ---


def _instant(case: dict[str, Any]) -> datetime:
    zone = ZoneInfo(case["tz"])
    if case["rule"] == "day_start":
        return querydays.day_start(date.fromisoformat(case["day"]), zone)
    now = datetime.fromisoformat(case["now"])
    if case["rule"] == "shifted":
        duration = querydays.parse_duration(case["duration"])
        assert duration is not None
        return querydays.shifted(now, zone, duration)
    return (querydays.start_of if case["rule"] == "start_of" else querydays.end_of)(case["unit"], now, zone)


def test_the_rule_of_days_follows_the_shared_vectors() -> None:
    for case in DAYS["cases"]:
        found = _instant(case).astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        assert found == case["instant"], case


def test_a_zone_a_day_and_a_duration_of_a_text() -> None:
    assert str(querydays.zone_of("Europe/Zurich")) == "Europe/Zurich"
    for name in ("", "Mars/Olympus", "Europe", "/etc/localtime", "a/b/c/d/e", "Europe/Zürich"):
        assert querydays.zone_of(name) is None
    assert str(querydays.parse_day("2026-11-21")) == "2026-11-21"
    for text in ("2026-02-30", "1899-12-31", "3000-01-01", "21.11.2026"):
        assert querydays.parse_day(text) is None
    assert querydays.parse_duration("-7d") == (-7, "d")
    assert querydays.parse_duration("+2w") == (2, "w")
    for text in ("7", "100000d", "1.5d"):
        assert querydays.parse_duration(text) is None


def test_a_zone_name_out_of_form_never_reaches_the_zone_database(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def recorded(name: str) -> Any:
        asked.append(name)
        return UTC

    monkeypatch.setattr(querydays, "ZoneInfo", recorded)
    for name in ("", "../etc/passwd", "/etc/localtime", "Europe//Zurich", "Europe/Zurich/", "x" * 33, "a/b/c/d/e"):
        assert querydays.zone_of(name) is None
    assert asked == []
    assert querydays.zone_of("Europe/Zurich") is UTC
    assert asked == ["Europe/Zurich"]


def test_the_machine_names_its_zone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`TZ`, else where `/etc/localtime` points, else `/etc/timezone`, else UTC - and only a zone that exists."""
    link, named, missing = tmp_path / "localtime", tmp_path / "timezone", tmp_path / "none"
    link.symlink_to("/usr/share/zoneinfo/America/New_York")
    named.write_text("Asia/Kolkata\n", encoding="utf-8")
    monkeypatch.setattr(querydays, "LOCALTIME", link)
    monkeypatch.setattr(querydays, "TIMEZONE", named)
    monkeypatch.setenv("TZ", ":Europe/Zurich")
    assert querydays.machine_zone() == "Europe/Zurich"
    monkeypatch.setenv("TZ", "Not/AZone")
    assert querydays.machine_zone() == "America/New_York"
    monkeypatch.delenv("TZ")
    assert querydays.machine_zone() == "America/New_York"
    monkeypatch.setattr(querydays, "LOCALTIME", named)  # a file, no link
    assert querydays.machine_zone() == "Asia/Kolkata"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.symlink_to(named)  # a link that names no zone
    monkeypatch.setattr(querydays, "LOCALTIME", elsewhere)
    monkeypatch.setattr(querydays, "TIMEZONE", missing)
    assert querydays.machine_zone() == "UTC"
    named.write_bytes(b"\xff\xfe")
    monkeypatch.setattr(querydays, "TIMEZONE", named)
    assert querydays.machine_zone() == "UTC"


TEXTS = json.loads((CONTRACTS / "vectors" / "query" / "texts.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", TEXTS["cases"], ids=[ascii(case["text"])[:40] for case in TEXTS["cases"]])
def test_a_sealed_text_is_compared_in_the_normal_form_on_both_sides(case: dict[str, Any]) -> None:
    """`texts.json`: the stored text and the text of the query are both brought into the normal form before they
    are compared, so a composed and a decomposed writing match within one runtime - for `=`, `IN` and `~` alike."""
    item = {"row": ROWS[0]["row"], "sealed": {**ROWS[0]["sealed"], "title": case["title"], "description": None}}
    plan = _plan(case["text"])
    assert plan.client is not None
    assert queryplan.matches(plan.client, item, _reader()) is case["match"]


def test_a_name_is_looked_up_in_the_normal_form() -> None:
    """A name of a query resolves to the thing stored under the other writing of that name; the order by a text
    puts both writings at one place."""
    decomposed, composed = "Jo\u0308rg", "J\u00f6rg"
    names = queryplan.Names({"people": {"p1": decomposed, "p2": "Ada"}}, {})
    assert names.id_of("people", composed, "assignee") == "p1"
    assert queryplan.folded(decomposed) == queryplan.folded(f" {composed.upper()} ") == composed.lower()
    assert queryplan.searched(decomposed) == queryplan.searched(composed)
