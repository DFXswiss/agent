"""The grammar of the query language (ADR-906 section 6) as a generator of query texts, for the seeded fuzzes of
the parser, the resolver and the stages behind them (work package WM-10).

`Grammar` has one method per production of the grammar and writes a text by walking them; every alternative it takes
is recorded in `used` under the name of `PRODUCTIONS`. A fuzz that generates with it asserts that every alternative
was taken, so "the fuzz generates this production" is a tested statement and a production added to the grammar
without its generator fails the fuzz. The generator nests brackets and functions deeper than the bounds of the
parser on purpose (`brackets`, `calls`) and says of each text whether it stayed inside them (`inside`): a text of
the grammar inside the bounds is one the parser must take.
"""

from __future__ import annotations

from collections.abc import Sequence
from random import Random

from agent_platform import taskquery

PRODUCTIONS = (
    *("query:empty", "query:where", "query:order", "query:where_order"),
    *("or_expr:one", "or_expr:many", "and_expr:one", "and_expr:many", "not_expr:plain", "not_expr:not"),
    *("primary:brackets", "primary:clause"),
    *("clause:compare", "clause:in_list", "clause:not_in_list", "clause:in_function", "clause:not_in_function"),
    *("clause:is_empty", "clause:is_not_empty", "clause:like", "clause:unlike"),
    *(f"compare:{sign}" for sign in ("=", "!=", "<", "<=", ">", ">=")),
    *("order_by:one", "order_by:many", "order_by:asc", "order_by:desc", "order_by:plain"),
    *("field:identifier", "field:cf_quoted", "field:cf_bare"),
    *("value:string", "value:number", "value:date", "value:duration", "value:key", "value:function"),
    *("function:no_arguments", "function:arguments", "function:in_function"),
    *("list_function:no_arguments", "list_function:arguments", "list_function:function_argument"),
    *("identifier:letters", "identifier:digits_underscore", "identifier:other_script"),
    *("key:project", "key:handle"),
    *("string:quoted", "string:bare", "string:escaped_quote", "string:escaped_backslash", "string:empty"),
    *("bare:plain", "bare:dot_hyphen", "bare:leading_digit", "bare:leading_underscore"),
    *("number:integer", "number:negative", "number:decimal"),
    "date",
    *("duration:plain", "duration:minus", "duration:plus"),
    *(f"duration:{unit}" for unit in "dwhm"),
    *("keyword:upper", "keyword:lower", "keyword:mixed"),
    *("separator:space", "separator:tab", "separator:line", "separator:none"),
)
"""Every alternative of every production of the grammar (and of its lexical rules) that `Grammar` writes."""
LETTERS = "abcxyz" + "ÄäßéΩжש中"
QUOTED = ("x y", "AND", "#12", "-7d", "a,b", "(", ")", "ü", "", "\U0001f600")


class Grammar:
    """A writer of query texts by the grammar. `fields`, `functions` and `words` are the names it draws from (with
    identifiers and bare words of its own between them), so a resolver behind the parser meets names it knows."""

    def __init__(
        self,
        random: Random,
        *,
        fields: Sequence[str] = (),
        functions: Sequence[str] = (),
        words: Sequence[str] = (),
        brackets: int = 10,
        calls: int = 4,
    ) -> None:
        self.random = random
        self.fields, self.functions, self.words = tuple(fields), tuple(functions), tuple(words)
        self.most_brackets, self.most_calls = brackets, calls
        self.used: set[str] = set()
        self.inside, self.clauses, self.in_list_function = True, 0, False

    def take(self, name: str) -> None:
        assert name in PRODUCTIONS, name
        self.used.add(name)

    def chance(self, share: float) -> bool:
        return self.random.random() < share

    # --- lexical ---

    def gap(self, *, needed: bool = True) -> str:
        """What separates two tokens; `needed` between two words, which would be one word without it."""
        kind = self.random.choice(("space", "space", "space", "tab", "line", "none"))
        if kind == "none" and needed:
            kind = "space"
        self.take(f"separator:{kind}")
        return {"space": " ", "tab": "\t", "line": self.random.choice(("\n", "\r\n")), "none": ""}[kind]

    def keyword(self, word: str) -> str:
        kind = self.random.choice(("upper", "upper", "lower", "mixed"))
        self.take(f"keyword:{kind}")
        return {"upper": word.upper(), "lower": word.lower(), "mixed": word.capitalize()}[kind]

    def identifier(self) -> str:
        if self.fields and self.chance(0.7):
            self.take("identifier:letters")
            return self.random.choice(self.fields)
        kind = self.random.choice(("letters", "digits_underscore", "other_script"))
        self.take(f"identifier:{kind}")
        pool = LETTERS[:6] if kind != "other_script" else LETTERS[6:]
        text = "".join(self.random.choice(pool) for _char in range(self.random.randint(1, 5)))
        if kind == "digits_underscore":
            text += self.random.choice(("_1", "2", "_", "_x9"))
        return text + "q" if text.lower() in taskquery.KEYWORDS else text

    def bare(self) -> str:
        if self.words and self.chance(0.6):
            self.take("bare:plain")
            return self.random.choice(self.words)
        kind = self.random.choice(("plain", "dot_hyphen", "leading_digit", "leading_underscore"))
        self.take(f"bare:{kind}")
        return {
            "plain": self.random.choice(("todo", "Ada", "x", "Straße")),
            "dot_hyphen": self.random.choice(("x.y", "a-b", "v1.2-rc.3", "x-")),
            "leading_digit": self.random.choice(("7x", "1a.b", "9_")),
            "leading_underscore": self.random.choice(("_x", "_", "_1-a")),
        }[kind]

    def string(self) -> str:
        if self.chance(0.5):
            self.take("string:bare")
            return self.bare()
        self.take("string:quoted")
        text = self.random.choice(QUOTED)
        if not text:
            self.take("string:empty")
        if self.chance(0.2):
            self.take("string:escaped_quote")
            text += '\\"'
        if self.chance(0.2):
            self.take("string:escaped_backslash")
            text += "\\\\"
        return f'"{text}"'

    def number(self) -> str:
        kind = self.random.choice(("integer", "negative", "decimal"))
        self.take(f"number:{kind}")
        digits = str(self.random.choice((0, 5, 12, 2**31, 2**53)))
        return {"integer": digits, "negative": f"-{digits}", "decimal": f"{digits}.{self.random.randint(0, 99)}"}[kind]

    def date(self) -> str:
        self.take("date")
        return self.random.choice(("2026-12-11", "1900-01-01", "2999-12-31", "2024-02-29"))

    def duration(self) -> str:
        sign = self.random.choice(("plain", "minus", "plus"))
        unit = self.random.choice("dwhm")
        self.take(f"duration:{sign}")
        self.take(f"duration:{unit}")
        return {"plain": "", "minus": "-", "plus": "+"}[sign] + str(self.random.choice((0, 1, 7, 99999))) + unit

    def key(self) -> str:
        if self.chance(0.5):
            self.take("key:handle")
            return f"#{self.random.choice((1, 12, 2**53 - 1))}"
        self.take("key:project")
        return self.random.choice(("ABC-12", "X1-0", "Q-9007199254740991"))

    # --- values and functions ---

    def arguments(self, most: int, calls: int) -> str:
        count = self.random.choice((1, 1, 2, 3, most, most + 1))
        if count > most:
            self.inside = False
        return ("," + self.gap(needed=False)).join(self.value(calls) for _value in range(count))

    def call(self, production: str, calls: int) -> str:
        """`identifier "(" [ value { "," value } ] ")"`; it is the `calls`-th function from the outside."""
        if calls > taskquery.MAX_CALLS:
            self.inside = False
        if calls > 1:
            # a function among the arguments of a function, or of a list function (which itself stands only after IN)
            self.take("list_function:function_argument" if self.in_list_function else "function:in_function")
        name = self.random.choice(self.functions) if self.functions and self.chance(0.8) else self.identifier()
        if self.chance(0.4):
            self.take(f"{production}:no_arguments")
            return f"{name}()"
        self.take(f"{production}:arguments")
        return f"{name}({self.arguments(taskquery.MAX_ARGS, calls)})"

    def value(self, calls: int = 0) -> str:
        kinds = ["string", "number", "date", "duration", "key"]
        if calls < self.most_calls:
            kinds += ["function", "function"]
        kind = self.random.choice(kinds)
        self.take(f"value:{kind}")
        if kind == "function":
            return self.call("function", calls + 1)
        found: str = getattr(self, kind)()
        return found

    def field(self) -> str:
        kind = self.random.choice(("identifier", "identifier", "identifier", "cf_quoted", "cf_bare"))
        self.take(f"field:{kind}")
        if kind == "identifier":
            return self.identifier()
        cf = self.random.choice(("cf", "CF", "Cf"))
        if kind == "cf_bare":
            return f"{cf}[{self.gap(needed=False)}{self.bare()}]"
        return f'{cf}["{self.random.choice(("Phase", "my field", "Score", "a]b"))}"]'

    # --- clauses and expressions ---

    def clause(self) -> str:
        kind = self.random.choice(
            (
                *("compare", "compare", "compare", "in_list", "not_in_list", "in_function", "not_in_function"),
                *("is_empty", "is_not_empty", "like", "unlike"),
            )
        )
        self.take(f"clause:{kind}")
        self.clauses += 1
        if self.clauses > taskquery.MAX_CLAUSES:
            self.inside = False
        field = self.field()
        if kind == "compare":
            sign = self.random.choice(("=", "!=", "<", "<=", ">", ">="))
            self.take(f"compare:{sign}")
            return f"{field}{self.gap(needed=False)}{sign}{self.gap(needed=False)}{self.value()}"
        if kind in ("like", "unlike"):
            return f"{field} {'~' if kind == 'like' else '!~'}{self.gap(needed=False)}{self.string()}"
        if kind in ("is_empty", "is_not_empty"):
            negation = f" {self.keyword('not')}" if kind == "is_not_empty" else ""
            return f"{field} {self.keyword('is')}{negation} {self.keyword('empty')}"
        negation = f"{self.keyword('not')} " if kind.startswith("not_") else ""
        head = f"{field} {negation}{self.keyword('in')}"
        if kind.endswith("_function"):
            self.in_list_function = True
            written = self.call("list_function", 1)
            self.in_list_function = False
            return f"{head} {written}"
        return f"{head}{self.gap(needed=False)}({self.arguments(taskquery.MAX_VALUES, 0)})"

    def primary(self, depth: int) -> str:
        if depth < self.most_brackets and self.chance(0.3 if depth < 3 else 0.75):
            self.take("primary:brackets")
            if depth >= taskquery.MAX_DEPTH:
                self.inside = False
            return f"({self.gap(needed=False)}{self.or_expr(depth + 1)}{self.gap(needed=False)})"
        self.take("primary:clause")
        return self.clause()

    def not_expr(self, depth: int) -> str:
        if self.chance(0.2):
            self.take("not_expr:not")
            return f"{self.keyword('not')}{self.gap()}{self.primary(depth)}"
        self.take("not_expr:plain")
        return self.primary(depth)

    def and_expr(self, depth: int) -> str:
        count = self.random.choice((1, 1, 1, 2, 3))
        self.take("and_expr:one" if count == 1 else "and_expr:many")
        return f"{self.gap()}{self.keyword('and')}{self.gap()}".join(self.not_expr(depth) for _part in range(count))

    def or_expr(self, depth: int = 0) -> str:
        count = self.random.choice((1, 1, 1, 2))
        self.take("or_expr:one" if count == 1 else "or_expr:many")
        return f"{self.gap()}{self.keyword('or')}{self.gap()}".join(self.and_expr(depth) for _part in range(count))

    def order_by(self) -> str:
        count = self.random.choice((1, 1, 2, taskquery.MAX_ORDER, taskquery.MAX_ORDER + 1))
        self.take("order_by:one" if count == 1 else "order_by:many")
        if count > taskquery.MAX_ORDER:
            self.inside = False
        parts = []
        for _field in range(count):
            direction = self.random.choice(("asc", "desc", "plain"))
            self.take(f"order_by:{direction}")
            parts.append(self.field() + ("" if direction == "plain" else f" {self.keyword(direction)}"))
        return f"{self.keyword('order')}{self.gap()}{self.keyword('by')} " + f",{self.gap(needed=False)}".join(parts)

    def query(self) -> tuple[str, bool]:
        """A text of the grammar and whether it stayed inside the bounds of the parser (brackets, functions inside
        one another, the values of a list, the arguments of a function, the order fields, the clauses, the text)."""
        self.inside, self.clauses = True, 0
        kind = self.random.choice(("empty", "where", "where", "where", "where", "order", "where_order", "where_order"))
        self.take(f"query:{kind}")
        where = self.or_expr() if "where" in kind else ""
        order = self.order_by() if "order" in kind else ""
        text = f"{where}{self.gap() if where and order else ''}{order}"
        return text, self.inside and len(taskquery.normal(text)) <= taskquery.MAX_TEXT
