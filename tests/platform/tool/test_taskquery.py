"""U-TOOL (ADR-906 section 6; work package WM-10): the agent tool's parser of the query language against the shared
vectors `contracts/vectors/query/parse.json` - the file the web client's parser of WM-11 reads as well - and the
bounds of a query text."""

from __future__ import annotations

import inspect
import json
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from random import Random
from typing import Any

import pytest

from agent_platform import taskquery
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.tool.query_grammar import PRODUCTIONS, Grammar

VECTORS = json.loads((CONTRACTS / "vectors" / "query" / "parse.json").read_text(encoding="utf-8"))
CASES: list[dict[str, Any]] = VECTORS["cases"]
LETTERS = json.loads((CONTRACTS / "vectors" / "query" / "letters.json").read_text(encoding="utf-8"))


def _refusal(text: str) -> tuple[str, int]:
    with pytest.raises(taskquery.QueryError) as refused:
        taskquery.parse(text)
    return refused.value.code, refused.value.position


def test_the_vectors_cover_trees_and_every_refusal() -> None:
    """Every refusal of the parser's table has a vector with its position - also the bound of the length, for a
    text over it as written and for one over it only in its normal form: a second parser is built from the file."""
    refused = [case for case in CASES if "error" in case]
    assert {case["error"]["code"] for case in refused} == set(taskquery.CODES)
    assert all(
        type(case["error"]["position"]) is int and set(case["error"]) == {"code", "position"} for case in refused
    )
    longer = [len(case["text"]) > taskquery.MAX_TEXT for case in refused if case["error"]["code"] == "too_long"]
    assert sorted(longer) == [False, True]
    assert sum("tree" in case for case in CASES) > 50


@pytest.mark.parametrize("case", CASES, ids=[f"{index}:{case['text'][:40]}" for index, case in enumerate(CASES)])
def test_a_text_parses_as_the_shared_vectors_say(case: dict[str, Any]) -> None:
    if "error" in case:
        assert _refusal(case["text"]) == (case["error"]["code"], case["error"]["position"])
    else:
        assert taskquery.parse(case["text"]) == case["tree"]


def test_a_text_that_ends_after_in_is_refused_at_its_end() -> None:
    """The parser reads no token after the end token: a text cut off after `IN` is the refusal `end`, never an
    exception of another kind (the tool would answer `internal`)."""
    assert _refusal("status IN") == ("end", 9)
    assert _refusal("status NOT IN") == ("end", 13)
    assert _refusal("status IN  ") == ("end", 11)
    # every token that is no word has no function either
    assert _refusal("status IN #12") == ("value", 10)
    assert _refusal('status IN "x"') == ("value", 10)
    assert _refusal("status IN ,") == ("value", 10)


def test_every_cut_of_a_vector_is_a_tree_or_a_refusal() -> None:
    """Every text of the vectors cut off after each of its characters parses or is refused by the parser itself, and
    the refusal names a position inside the text or its end - of the text in its normal form, in which positions
    count and which is the longer one for a few characters (the `too_long` case of U+0958)."""
    cuts = 0
    for case in CASES:
        text = case["text"]
        for end in range(len(text) + 1):
            tree, refusal = _answer(text[:end])
            if refusal is None:
                assert set(tree) == {"where", "order"}
            else:
                assert refusal[0] in taskquery.CODES
                assert 0 <= refusal[1] <= max(end, len(taskquery.normal(text[:end])))
            cuts += 1
    assert cuts > 3000


def _answer(text: str) -> tuple[Any, tuple[str, int] | None]:
    """What the parser answers: the tree, or its own refusal by code and position. Any other exception is not caught
    here and fails the test that asked."""
    try:
        return taskquery.parse(text), None
    except taskquery.QueryError as refused:
        return None, (refused.code, refused.position)


FUZZ_TOKENS = (
    *("a", "status", "cf", "AND", "and", "OR", "NOT", "not", "IN", "in", "IS", "EMPTY", "ORDER", "order", "BY", "by"),
    *("ASC", "DESC", "f", "now", "linkedTasks", "1", "-7d", "2026-12-01", "2026-02-30", "ABC-12", "+5", "-x", "1.5"),
    *("x.y", "=", "!=", "<", "<=", ">", ">=", "~", "!~", "(", ")", "[", "]", ","),
    *('"x y"', '"', '"\\"', '"\\q"', "#12", "#", "#1x", "$", "\U0001f600", "!", "\t", ""),
)


def test_the_parser_answers_a_tree_or_its_own_refusal_whatever_the_text() -> None:
    """A deterministic fuzz: 4000 random sequences of the language's tokens and of characters outside it. The parser
    only ever returns a tree or raises `QueryError` with one of its codes - never another exception."""
    random = Random(906)
    trees = refusals = 0
    seen: set[str] = set()
    for _round in range(4000):
        joiner = random.choice((" ", " ", " ", ""))
        text = joiner.join(random.choice(FUZZ_TOKENS) for _token in range(random.randint(0, 14)))
        tree, refusal = _answer(text)
        if refusal is None:
            assert set(tree) == {"where", "order"}, text
            assert taskquery.depth(tree["where"]) <= taskquery.MAX_DEPTH
            trees += 1
        else:
            assert refusal[0] in taskquery.CODES, text
            assert 0 <= refusal[1] <= len(text), text
            seen.add(refusal[0])
            refusals += 1
    assert trees > 100
    assert refusals > 1000
    # the fuzz reaches the refusals of a short text, the end among them
    assert {"end", "token", "field", "operator", "value", "keyword", "character", "string_open"} <= seen


def test_which_reading_of_a_word_wins() -> None:
    """A handle, a date, a duration, a number, a key, a function, else a bare string - and a quoted text is a
    string whatever it looks like."""

    def value(text: str) -> Any:
        return taskquery.parse(f"a = {text}")["where"]["value"]

    assert value("#12") == {"handle": 12}
    assert value("2026-12-01") == {"date": "2026-12-01"}
    assert value("-7d") == {"duration": "-7d"}
    assert value("-7") == {"number": "-7"}
    assert value("ABC-12") == {"key": "ABC-12"}
    assert value("abc-12") == {"string": "abc-12"}
    assert value("now()") == {"fn": "now", "args": []}
    assert value("Now") == {"string": "Now"}
    for text in ("#12", "2026-12-01", "-7d", "-7", "ABC-12", "now()", "AND"):
        assert value(f'"{text}"') == {"string": text}


def test_the_bounds_of_a_query() -> None:
    longest = "a = " + "x" * (taskquery.MAX_TEXT - 4)
    assert taskquery.parse(longest)["where"]["value"] == {"string": "x" * (taskquery.MAX_TEXT - 4)}
    assert _refusal(longest + "x") == ("too_long", taskquery.MAX_TEXT)
    clauses = " AND ".join(["a = 1"] * taskquery.MAX_CLAUSES)
    assert len(taskquery.parse(clauses)["where"]["and"]) == taskquery.MAX_CLAUSES
    assert _refusal(clauses + " AND a = 1") == ("too_many", len(clauses) + 5)
    values = ", ".join(["1"] * taskquery.MAX_VALUES)
    assert len(taskquery.parse(f"a IN ({values})")["where"]["values"]) == taskquery.MAX_VALUES
    assert _refusal(f"a IN ({values}, 1)")[0] == "too_many"
    order = ", ".join("abc"[: taskquery.MAX_ORDER])
    assert len(taskquery.parse(f"ORDER BY {order}")["order"]) == taskquery.MAX_ORDER
    assert _refusal(f"ORDER BY {order}, d")[0] == "too_many"
    arguments = ", ".join(["1"] * taskquery.MAX_ARGS)
    assert len(taskquery.parse(f"a = f({arguments})")["where"]["value"]["args"]) == taskquery.MAX_ARGS
    assert _refusal(f"a = f({arguments}, 1)")[0] == "too_many"
    # functions inside one another: `MAX_CALLS` deep, and the next one is refused at its name
    nested = "f(" * taskquery.MAX_CALLS + ")" * taskquery.MAX_CALLS
    assert taskquery.parse(f"a = {nested}")["where"]["value"] == {"fn": "f", "args": [{"fn": "f", "args": []}]}
    assert taskquery.parse(f"a IN {nested}")["where"]["list"] == {"fn": "f", "args": [{"fn": "f", "args": []}]}
    assert _refusal(f"a = f({nested})") == ("too_deep", 4 + 2 * taskquery.MAX_CALLS)
    assert _refusal(f"a IN f({nested})") == ("too_deep", 5 + 2 * taskquery.MAX_CALLS)
    assert _refusal(f"a IN (f({nested}))") == ("too_deep", 6 + 2 * taskquery.MAX_CALLS)


@contextmanager
def _little_stack(room: int) -> Iterator[None]:
    """Only `room` frames above the caller's: a descent that a text drives deeper than that is a `RecursionError`."""
    kept, frame, depth = sys.getrecursionlimit(), inspect.currentframe(), 0
    while frame is not None:
        frame, depth = frame.f_back, depth + 1
    sys.setrecursionlimit(depth + room)
    try:
        yield
    finally:
        sys.setrecursionlimit(kept)


_M = taskquery.MAX_TEXT
DEEPEST: dict[str, tuple[str, tuple[str, int]]] = {
    # every production that leads back to itself, as often as the text bound allows, and what the parser answers
    "brackets": ("(" * _M, ("too_deep", taskquery.MAX_DEPTH)),
    "not": ("NOT " * (_M // 4), ("field", 4)),
    "not and brackets": ("NOT (" * (_M // 5), ("too_deep", 5 * taskquery.MAX_DEPTH + 4)),
    "functions": ("a = " + "f(" * ((_M - 4) // 2), ("too_deep", 8)),
    "functions, closed": ("status = " + "f(" * 400 + ")" * 400, ("too_deep", 13)),
    "a list function of functions": ("a IN " + "f(" * ((_M - 5) // 2), ("too_deep", 9)),
    "a list of functions": ("a IN (" + "f(" * ((_M - 6) // 2), ("too_deep", 10)),
    "lists": ("a IN " + "(" * (_M - 5), ("value", 6)),
    "custom fields": ("cf[" * (_M // 3), ("token", 5)),
    "arguments": ("a = f(" + "1," * ((_M - 6) // 2), ("too_many", 14)),
    "values": ("a IN (" + "1," * ((_M - 6) // 2), ("too_many", 6 + 2 * taskquery.MAX_VALUES)),
    "and": ("a = 1 AND " * (_M // 10), ("too_many", 10 * taskquery.MAX_CLAUSES)),
    "or not": ("a = 1 OR NOT " * (_M // 13), ("too_many", 13 * taskquery.MAX_CLAUSES)),
    "quotes": ('"' * _M, ("field", 0)),
    "order": ("ORDER BY " + "a," * ((_M - 9) // 2), ("too_many", 15)),
    "commas": ("," * _M, ("field", 0)),
    "handles": ("a = " + "#1 " * ((_M - 4) // 3), ("token", 7)),
}


@pytest.mark.parametrize("name", DEEPEST)
def test_no_text_drives_the_parser_deeper_than_its_bounds(name: str) -> None:
    """Each production of the grammar that leads back to itself - brackets, `NOT`, a function among the arguments of
    a function, a list - written as often as the bound of a text allows: the parser answers its own refusal at the
    place where the bound is passed, with a stack so small that a descent per repetition would overflow it (the
    tool would answer `internal`)."""
    text, refusal = DEEPEST[name]
    assert len(text) <= taskquery.MAX_TEXT
    with _little_stack(120):
        assert _answer(text) == (None, refusal)


def test_the_deepest_text_the_bounds_allow_needs_a_bounded_stack() -> None:
    """The deepest text the parser takes - `MAX_DEPTH` brackets around a tree as deep as it may be, with functions
    inside one another as deep as they may be - parses with the same small stack."""
    clause = "a IN (f(g(1, 2, 3, 4), h()), i(j()))"
    text = clause
    for level in range(taskquery.MAX_DEPTH - 1):
        text = f"NOT ({text})" if level % 2 else f"({text} OR {clause})"
    with _little_stack(120):
        tree = taskquery.parse(text)
    assert taskquery.depth(tree["where"]) == taskquery.MAX_DEPTH
    bracketed = "(" * taskquery.MAX_DEPTH + clause + ")" * taskquery.MAX_DEPTH
    with _little_stack(120):
        assert taskquery.parse(bracketed)["where"]["op"] == "in"


def test_the_parser_takes_every_text_of_the_grammar_inside_its_bounds() -> None:
    """A deterministic fuzz that writes texts production by production of the grammar (`query_grammar.Grammar`),
    brackets and functions also deeper than the bounds: a text inside the bounds is a tree - the grammar as merged
    is what the parser reads -, one outside is the parser's refusal of the bound it passes. Every alternative of
    every production was written."""
    random = Random(906)
    grammar = Grammar(random)
    inside = outside = 0
    for _round in range(6000):
        text, within = grammar.query()
        with _little_stack(160):
            tree, refusal = _answer(text)
        if within:
            # the depth of the finished tree is the one bound the generator does not follow (position 0)
            assert refusal in (None, ("too_deep", 0)), (text, refusal)
            inside += refusal is None
        else:
            assert tree is None, text
            assert refusal is not None, text
            assert refusal[0] in ("too_deep", "too_many", "too_long"), (text, refusal)
            outside += 1
    assert grammar.used == set(PRODUCTIONS), sorted(set(PRODUCTIONS) - grammar.used)
    assert inside > 3000, inside
    assert outside > 500, outside


MOVED = (
    "The Unicode data of this interpreter classes a swept code point otherwise than contracts/vectors/query/"
    "letters.json: a newer Unicode moved it into or out of the category L (or changed its normal form). Replace "
    "`swept`, `letters`, `identifiers`, `generated_with` and `dropped` of the file with what `generated_letters()` "
    "of this module answers - the swept set is what Unicode 3.2 and the generating runtime agree on, so the set "
    "left out grows by the moved code points - and correct the version and the numbers in ADR-906 section 6 and "
    "contracts/changes/WM-10.md."
)


def _points(ranges: list[list[int]]) -> set[int]:
    return {point for first, last in ranges for point in range(first, last + 1)}


def _ranges(points: set[int]) -> list[list[int]]:
    found: list[list[int]] = []
    for point in sorted(points):
        if found and found[-1][1] == point - 1:
            found[-1][1] = point
        else:
            found.append([point, point])
    return found


def generated_letters() -> dict[str, Any]:
    """What `letters.json` holds beside its description, generated with the running interpreter: the code points of
    the Basic Multilingual Plane that Unicode 3.2 assigned (no surrogate, no private use) and whose letter status
    is the same there and here, the letters among them, and those that alone are a field name."""
    old = unicodedata.ucd_3_2_0
    assigned = {point for point in range(0x10000) if old.category(chr(point)) not in ("Cn", "Cs", "Co")}
    swept = {point for point in assigned if old.category(chr(point)).startswith("L") == taskquery.letter(chr(point))}
    letters = {point for point in swept if taskquery.letter(chr(point))}
    return {
        "generated_with": unicodedata.unidata_version,
        "dropped": len(assigned - swept),
        "swept": _ranges(swept),
        "letters": _ranges(letters),
        "identifiers": _ranges({point for point in letters if _answer(f"{chr(point)} = 1")[1] is None}),
    }


def test_a_letter_is_a_character_of_the_category_l() -> None:
    """The sweep of `letters.json`, generated again with the running interpreter (`generated_letters`): over the
    code points of the Basic Multilingual Plane that Unicode 3.2 assigned and whose letter status is the same there
    and in the Unicode data of the runtime that wrote the file, `letter` answers what the file says, and a character
    alone is a field name exactly where the file says so (a letter whose normal form ends in a mark is none). The
    code points whose status changed between the two tables are left out of the file."""
    swept, letters, identifiers = (_points(LETTERS[key]) for key in ("swept", "letters", "identifiers"))
    generated = generated_letters()
    assert len(swept) > 50000
    assert identifiers <= letters <= swept
    assert LETTERS["dropped"] > 0
    if unicodedata.unidata_version == LETTERS["generated_with"]:
        assert {key: LETTERS[key] for key in generated} == generated, (
            "letters.json is not what generated_letters() gives"
        )
    assert _points(generated["letters"]) & swept == letters, MOVED
    assert {point for point in swept if taskquery.letter(chr(point))} == letters, MOVED
    assert {point for point in swept if _answer(f"{chr(point)} = 1")[1] is None} == identifiers, MOVED
    # digits of other scripts, letter numbers, marks, joiners and symbols are no letters; the digits are 0-9 only
    for char in "\u0663\uff12\u2177\u00b2\u0301\u0308\u200d\u20ac_":
        assert not taskquery.letter(char), ascii(char)


def test_a_text_is_read_in_its_normal_form() -> None:
    """NFC first: a composed and a decomposed writing are one text, positions count the normal form, and the bound
    of a text holds as written and in the normal form."""
    composed, decomposed = 'J\u00f6rg = "\u00e9"', 'Jo\u0308rg = "e\u0301"'
    assert taskquery.parse(decomposed) == taskquery.parse(composed)
    assert taskquery.parse(decomposed)["where"] == {
        "field": {"name": "j\u00f6rg"},
        "op": "=",
        "value": {"string": "\u00e9"},
    }
    assert _refusal("Jo\u0308rg = $") == ("character", 7)
    # names are compared in lower case, not folded: two spellings of a name stay two names
    assert taskquery.parse("STRASSE = 1")["where"]["field"] != taskquery.parse("stra\u00dfe = 1")["where"]["field"]
    assert taskquery.parse("Stra\u00dfe = 1")["where"]["field"] == {"name": "stra\u00dfe"}
    # shorter in the normal form: the bound is the bound of the text as written
    marks = "e\u0301" * (taskquery.MAX_TEXT // 2 - 2)
    assert taskquery.parse(f'a = "{marks[:-2]}"')["where"]["value"] == {
        "string": "\u00e9" * (taskquery.MAX_TEXT // 2 - 3)
    }
    assert _refusal(f'a = "{marks}"') == ("too_long", taskquery.MAX_TEXT)
    # longer in the normal form (U+0958 is two characters there): the bound holds there as well
    longer = "\u0958" * (taskquery.MAX_TEXT - 6)
    assert len(taskquery.normal(longer)) == 2 * len(longer)
    assert _refusal(f'a = "{longer}"') == ("too_long", taskquery.MAX_TEXT)
    assert taskquery.read("a = 1") == "a = 1"


def test_the_depth_of_a_tree() -> None:
    assert taskquery.depth(None) == 0
    assert taskquery.depth(taskquery.parse("a = 1")["where"]) == 1
    assert taskquery.depth(taskquery.parse("NOT (a = 1 AND (b = 2 OR c = 3))")["where"]) == 4
    # brackets alone make no tree deeper, but no more than the bound may nest
    assert taskquery.depth(taskquery.parse("(" * 8 + "a = 1" + ")" * 8)["where"]) == 1
    assert _refusal("(" * 9 + "a = 1" + ")" * 9) == ("too_deep", 8)
    chain = "a = 1"
    for _level in range(taskquery.MAX_DEPTH - 1):
        chain = f"NOT ({chain})"
    assert taskquery.depth(taskquery.parse(chain)["where"]) == taskquery.MAX_DEPTH
    assert _refusal(f"NOT ({chain})") == ("too_deep", 0)


def test_a_character_that_is_no_letter_is_refused_wherever_it_stands_outside_a_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two runtimes whose Unicode data class a character differently (ADR-906 section 6, the known limit): the one
    for which it is no letter refuses the text, wherever the character stands outside a quoted string - never a
    second reading of the text. Here a letter is made none, as an older or newer table would, and written at every
    place of every query of the vectors: the refusal is `character` at it (or at the sign or `#` before it, which
    it leaves alone), and inside a quoted string the text reads as before with the character in the string."""
    real = taskquery.letter
    odd = "\u0436"
    monkeypatch.setattr(taskquery, "letter", lambda char: char != odd and real(char))
    outside = inside = 0
    for case in CASES:
        text = taskquery.normal(case["text"])
        if "tree" not in case or odd in text:
            continue
        strings = [
            (position, taskquery._string(text, position)[1])
            for kind, _value, position in taskquery.tokens(text)
            if kind == taskquery.STRING
        ]
        for index in range(len(text) + 1):
            tree, refusal = _answer(text[:index] + odd + text[index:])
            if any(start < index < end for start, end in strings):
                if text[index - 1] == "\\" and refusal is not None:
                    # between a backslash and what it escapes: no escape for any runtime, letter or not
                    assert refusal[0] == "string_escape", (text, index)
                    continue
                assert refusal is None, (text, index)
                assert odd in json.dumps(tree, ensure_ascii=False)
                inside += 1
            else:
                assert refusal in (("character", index), ("character", index - 1)), (text, index, refusal)
                outside += 1
    assert outside > 2000
    assert inside > 50
