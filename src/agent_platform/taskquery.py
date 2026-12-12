"""The parser of the query language (ADR-906 section 6; work package WM-10): the text of a query -> its tree.

The grammar is the one of ADR-906 section 6. This module only reads the text: it knows no field, no function and no
name. `agent_platform.queryplan` resolves the tree against the field lists and the sealed names and splits it into
the hub's part and the client's rest. Both are tested against the shared vectors `contracts/vectors/query/`
(`parse.json` for this module), which the web client's parser (WM-11) reads; the vectors fix which reading wins where
a text fits several productions.

The tree (`parse`):

    {"where": <node> | None, "order": [{"field": <field>, "dir": "asc" | "desc"}, …]}

    <node>  = {"and": [<node>, …]} | {"or": [<node>, …]} | {"not": <node>}
            | {"field": <field>, "op": "=" | "!=" | "<" | "<=" | ">" | ">=" | "~" | "!~", "value": <value>}
            | {"field": <field>, "op": "in" | "not_in", "values": [<value>, …]}
            | {"field": <field>, "op": "in" | "not_in", "list": {"fn": <name>, "args": [<value>, …]}}
            | {"field": <field>, "op": "empty" | "not_empty"}
    <field> = {"name": <identifier in lower case>} | {"cf": <the custom field's name as written>}
    <value> = {"string": <text>} | {"number": <text>} | {"date": "YYYY-MM-DD"} | {"duration": "-7d"}
            | {"key": "ABC-12"} | {"handle": 12} | {"fn": <name in lower case>, "args": [<value>, …]}

Reading a word (a run of letters, digits, `_`, `.` and `-`, with an optional sign before a digit) where a value
stands, the first that fits: a handle `#12`; a date `2026-12-01` (a text of that form that is no calendar day of
the years 1900 to 2999 is refused); a duration `-7d`, `+2w`, `3h`, `30m`; a number `12`, `-3`, `1.5`; a key
`ABC-12` (upper-case letters and digits, a hyphen, digits); a function when `(` follows; else a bare string (a
word with a sign that is none of these is refused). A keyword (`KEYWORDS`: `AND`, `OR`, `NOT`, ..., in any case) is
no value: a text of that spelling is written in quotes. A quoted string is always a string; inside it `\\"` is a
quote and `\\\\` a backslash, and no other escape exists. Where the grammar asks for a `string` and nothing else -
the name of a custom field in `cf[...]` and the text after `~` and `!~` - a word is the bare string it spells,
whatever else it looks like (`cf[2026-12-01]`, `title ~ 12`); a signed word, a handle and a function are none.

The characters (ADR-906 section 6, "The characters of a query"): the text is brought into the normal form NFC
before anything of it is read, so a composed and a decomposed writing of a letter are one text; a letter is a
character of the Unicode category L (`str.isalpha`), a digit one of `0`-`9`, `upper` one of `A`-`Z`; a mark that
does not compose with its letter is no character of a word. Keywords, field names and function names are read
without case: they are compared in the lower case of `str.lower` (the Unicode default mapping without a language),
not in a case folding - `straße` and `STRASSE` are two names.

Bounds: `MAX_TEXT` characters (as written and in the normal form), `MAX_DEPTH` nested brackets and a tree
`MAX_DEPTH` nodes deep, `MAX_CLAUSES` clauses, `MAX_VALUES` values of a list, `MAX_ARGS` arguments of a function,
`MAX_CALLS` functions inside one another, `MAX_ORDER` order fields. No text makes the parser descend deeper than its
bounds: every descent that a text drives - brackets and functions - is counted before it is taken. A refusal is
`QueryError` with a code of `CODES` and the position of the offending character, counted in code points of the
normal form from 0.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from agent_platform import querydays

MAX_TEXT = 4000
MAX_DEPTH = 8
MAX_CLAUSES = 50
MAX_VALUES = 100
MAX_ARGS = 4
MAX_CALLS = 2
"""How deep functions stand inside one another: a function as the argument of a function (a person given as
`currentUser()`), and no function among the arguments of that inner one. The grammar would nest without end; no
function of the language takes more, and the resolver takes the inner one only without arguments."""
MAX_ORDER = 3
KEYWORDS = frozenset({"and", "or", "not", "in", "is", "empty", "order", "by", "asc", "desc"})
COMPARE = ("=", "!=", "<=", ">=", "<", ">", "~", "!~")
CODES = (
    "too_long",
    "too_deep",
    "too_many",
    "character",
    "string_open",
    "string_escape",
    "end",
    "token",
    "field",
    "operator",
    "value",
    "keyword",
    "date",
)
"""The parser's refusals: the text is too long; nested too deep; too many clauses, values, arguments or order fields;
a character that starts nothing; a string without its closing quote; an escape that does not exist; the text ends
where more must follow; a token that cannot stand there; a field name expected; an operator expected; a value
expected; a keyword where a value or a bare string stands; a date that is no calendar day."""
_DATE = querydays.DAY_RE
_DURATION = re.compile(r"[+-]?[0-9]+[dwhm]")
_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_KEY = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")
_SYMBOLS = ("!=", "!~", "<=", ">=", "=", "<", ">", "~", "(", ")", ",", "[", "]")
SEPARATORS = " \t\r\n"
"""The characters that separate the tokens of a query: space, tab, carriage return and line feed - nothing else.
Every other character a language calls white space (a no-break space, a line separator, a form feed, a byte order
mark) is no character of the grammar outside a string and is refused as `character`, so that every parser reads the
same tokens whatever its language's own notion of white space."""
WORD, STRING, SYMBOL, HANDLE, END = "word", "string", "symbol", "handle", "end"
Token = tuple[str, str, int]
"""`(kind, text, position)`."""


class QueryError(ValueError):
    """A text that is no query: a code of `CODES` and the position of the offending character."""

    def __init__(self, code: str, position: int) -> None:
        super().__init__(code)
        self.code = code
        self.position = position


def letter(char: str) -> bool:
    """A letter of the grammar: a character of the Unicode category L (Lu, Ll, Lt, Lm, Lo) - what `str.isalpha`
    answers for one character and `\\p{L}` matches in a browser (the web client's parser, WM-11)."""
    return char.isalpha()


def normal(text: str) -> str:
    """The text in the normal form NFC, in which it is read (module docstring)."""
    return unicodedata.normalize("NFC", text)


def _word_char(char: str) -> bool:
    return letter(char) or char in "0123456789_"


def _string(text: str, start: int) -> tuple[str, int]:
    """The quoted string that opens at `start`: its text and the position after its closing quote."""
    found: list[str] = []
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == '"':
            return "".join(found), index + 1
        if char == "\\":
            if text[index + 1 : index + 2] not in ('"', "\\"):
                raise QueryError("string_escape", index)
            found.append(text[index + 1])
            index += 2
            continue
        found.append(char)
        index += 1
    raise QueryError("string_open", start)


def read(text: str) -> str:
    """The text of a query in the form it is read in: within the bound as written, of characters only, in the normal
    form and within the bound there as well (a few characters are longer in the normal form)."""
    if len(text) > MAX_TEXT:
        raise QueryError("too_long", MAX_TEXT)
    lone = next((index for index, char in enumerate(text) if "\ud800" <= char <= "\udfff"), None)
    if lone is not None:
        # half of a surrogate pair is no character of a text: nothing could store, seal or send it (also in a string)
        raise QueryError("character", lone)
    text = normal(text)
    if len(text) > MAX_TEXT:
        raise QueryError("too_long", MAX_TEXT)
    return text


def tokens(text: str) -> list[Token]:
    """The tokens of a query text in its normal form, ending with the end token."""
    text = read(text)
    found: list[Token] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char in SEPARATORS:
            index += 1
        elif char == '"':
            value, after = _string(text, index)
            found.append((STRING, value, index))
            index = after
        elif char == "#" and text[index + 1 : index + 2] in tuple("0123456789"):
            after = index + 1
            while after < len(text) and text[after] in "0123456789":
                after += 1
            if after < len(text) and (_word_char(text[after]) or text[after] in ".-"):
                raise QueryError("character", after)
            found.append((HANDLE, text[index + 1 : after], index))
            index = after
        elif _word_char(char) or (char in "+-" and text[index + 1 : index + 2] in tuple("0123456789")):
            after = index + 1
            while after < len(text) and (_word_char(text[after]) or text[after] in ".-"):
                after += 1
            found.append((WORD, text[index:after], index))
            index = after
        else:
            symbol = next((item for item in _SYMBOLS if text.startswith(item, index)), None)
            if symbol is None:
                raise QueryError("character", index)
            found.append((SYMBOL, symbol, index))
            index += len(symbol)
    found.append((END, "", len(text)))
    return found


class _Parser:
    """A recursive descent over the tokens (one method per production of the grammar)."""

    def __init__(self, text: str) -> None:
        self.tokens = tokens(text)
        self.at = 0
        self.clauses = 0

    @property
    def token(self) -> Token:
        return self.tokens[self.at]

    def keyword(self, word: str) -> bool:
        """Whether the current token is the keyword `word` (any case)."""
        kind, text, _position = self.token
        return kind == WORD and text.lower() == word

    def symbol(self, text: str) -> bool:
        return self.token[0] == SYMBOL and self.token[1] == text

    def take(self) -> Token:
        token = self.token
        self.at += 1
        return token

    def fail(self, code: str) -> QueryError:
        """The refusal at the current token; the end of the text is its own code."""
        return QueryError("end" if self.token[0] == END else code, self.token[2])

    def expect_symbol(self, text: str) -> None:
        if not self.symbol(text):
            raise self.fail("token")
        self.at += 1

    def expect_keyword(self, word: str) -> None:
        if not self.keyword(word):
            raise self.fail("token")
        self.at += 1

    def query(self) -> dict[str, Any]:
        where = None if self.token[0] == END or self.keyword("order") else self.or_expr(1)
        order: list[dict[str, Any]] = []
        if self.keyword("order"):
            self.at += 1
            self.expect_keyword("by")
            order.append(self.order_field())
            while self.symbol(","):
                self.at += 1
                if len(order) == MAX_ORDER:
                    raise self.fail("too_many")
                order.append(self.order_field())
        if self.token[0] != END:
            raise self.fail("token")
        return {"where": where, "order": order}

    def order_field(self) -> dict[str, Any]:
        field = self.field()
        direction = "asc"
        if self.keyword("asc") or self.keyword("desc"):
            direction = self.take()[1].lower()
        return {"field": field, "dir": direction}

    def or_expr(self, depth: int) -> dict[str, Any]:
        found = [self.and_expr(depth)]
        while self.keyword("or"):
            self.at += 1
            found.append(self.and_expr(depth))
        return found[0] if len(found) == 1 else {"or": found}

    def and_expr(self, depth: int) -> dict[str, Any]:
        found = [self.not_expr(depth)]
        while self.keyword("and"):
            self.at += 1
            found.append(self.not_expr(depth))
        return found[0] if len(found) == 1 else {"and": found}

    def not_expr(self, depth: int) -> dict[str, Any]:
        if self.keyword("not"):
            self.at += 1
            return {"not": self.primary(depth)}
        return self.primary(depth)

    def primary(self, depth: int) -> dict[str, Any]:
        if self.symbol("("):
            if depth > MAX_DEPTH:
                raise self.fail("too_deep")
            self.at += 1
            found = self.or_expr(depth + 1)
            self.expect_symbol(")")
            return found
        return self.clause()

    def field(self) -> dict[str, Any]:
        kind, text, _position = self.token
        if kind != WORD or text.lower() in KEYWORDS or not letter(text[0]) or not all(map(_word_char, text)):
            raise self.fail("field")
        self.at += 1
        if text.lower() == "cf" and self.symbol("["):
            self.at += 1
            name = self.string()
            self.expect_symbol("]")
            return {"cf": name}
        return {"name": text.lower()}

    def string(self) -> str:
        """The production `string`, where the grammar takes nothing else: a quoted string, or a bare word - a word
        without a sign, whatever else it could be read as. A keyword is no bare string anywhere."""
        kind, text, position = self.token
        if kind == STRING:
            self.at += 1
            return text
        if kind != WORD or text[0] in "+-":
            raise self.fail("value")
        if text.lower() in KEYWORDS:
            raise QueryError("keyword", position)
        self.at += 1
        return text

    def clause(self) -> dict[str, Any]:
        self.clauses += 1
        if self.clauses > MAX_CLAUSES:
            raise self.fail("too_many")
        field = self.field()
        if self.token[0] == SYMBOL and self.token[1] in ("~", "!~"):
            return {"field": field, "op": self.take()[1], "value": {"string": self.string()}}
        if self.token[0] == SYMBOL and self.token[1] in COMPARE:
            return {"field": field, "op": self.take()[1], "value": self.value(0)}
        negated = False
        if self.keyword("is"):
            self.at += 1
            if self.keyword("not"):
                self.at += 1
                negated = True
            self.expect_keyword("empty")
            return {"field": field, "op": "not_empty" if negated else "empty"}
        if self.keyword("not"):
            self.at += 1
            negated = True
        if not self.keyword("in"):
            raise self.fail("operator")
        self.at += 1
        op = "not_in" if negated else "in"
        if self.symbol("("):
            self.at += 1
            return {"field": field, "op": op, "values": self.values(MAX_VALUES, 0)}
        kind, text, _position = self.token
        # a word has a token after it (at least the end token); the end token and every other token have no function
        if kind != WORD or not self.called():
            raise self.fail("value")
        return {"field": field, "op": op, "list": self.function(text, 1)}

    def called(self) -> bool:
        """Whether the token after the current one opens the arguments of a function. Asked only at a word: the end
        token is the last one, so nothing is read after it."""
        following = self.tokens[self.at + 1]
        return following[0] == SYMBOL and following[1] == "("

    def values(self, most: int, calls: int) -> list[dict[str, Any]]:
        """The values of a bracketed list after its opening bracket, through the closing one; `calls` functions
        stand around it."""
        found = [self.value(calls)]
        while self.symbol(","):
            self.at += 1
            if len(found) == most:
                raise self.fail("too_many")
            found.append(self.value(calls))
        self.expect_symbol(")")
        return found

    def function(self, name: str, calls: int) -> dict[str, Any]:
        """The function whose name is the current token and whose `(` follows it; it is the `calls`-th function
        from the outside, which the caller counted against `MAX_CALLS` before it came here."""
        if not letter(name[0]) or not all(map(_word_char, name)):
            raise self.fail("value")
        self.at += 2
        if self.symbol(")"):
            self.at += 1
            return {"fn": name.lower(), "args": []}
        return {"fn": name.lower(), "args": self.values(MAX_ARGS, calls)}

    def value(self, calls: int) -> dict[str, Any]:
        kind, text, position = self.token
        if kind == STRING:
            self.at += 1
            return {"string": text}
        if kind == HANDLE:
            self.at += 1
            return {"handle": int(text)}
        if kind != WORD:
            raise self.fail("value")
        return self.word(text, position, calls)

    def word(self, text: str, position: int, calls: int) -> dict[str, Any]:
        """A word where a value stands, in the order of the module docstring."""
        if _DATE.fullmatch(text):
            if querydays.parse_day(text) is None:
                raise QueryError("date", position)
            self.at += 1
            return {"date": text}
        for form, key in ((_DURATION, "duration"), (_NUMBER, "number"), (_KEY, "key")):
            if form.fullmatch(text):
                self.at += 1
                return {key: text}
        if text[0] in "+-":
            raise QueryError("value", position)
        if text.lower() in KEYWORDS:
            raise QueryError("keyword", position)
        if self.called():
            if calls == MAX_CALLS:
                # the one descent of a value that a text drives: counted here, before it is taken
                raise QueryError("too_deep", position)
            return self.function(text, calls + 1)
        self.at += 1
        return {"string": text}


def depth(node: dict[str, Any] | None) -> int:
    """How many nodes deep a tree is: a clause is 1, `and`, `or` and `not` one more than their deepest child."""
    if node is None:
        return 0
    children = node.get("and") or node.get("or") or ([node["not"]] if "not" in node else [])
    return 1 + max((depth(child) for child in children), default=0)


def parse(text: str) -> dict[str, Any]:
    """The tree of a query text (module docstring); `QueryError` for a text that is no query. The tree is at most
    `MAX_DEPTH` nodes deep (the bound of the hub's part, `agent_hub.tasks.query`), whatever the brackets."""
    found = _Parser(text).query()
    if depth(found["where"]) > MAX_DEPTH:
        raise QueryError("too_deep", 0)
    return found
