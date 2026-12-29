"""Generated cases for `scripts/subscription_kinds.py`: heads of loops, slashes and names bound again (ADR-3383).

`test_subscription_kinds.py` generates some from a fixed seed. `kind_generated.json` holds others together with what the
scripts of two earlier commits found in them, so a repair that takes a finding away is seen."""

from __future__ import annotations

from random import Random

NAMES = """OWN = "claude_subscription"
OTHER = "openai_subscription"
FAMILY = "claude"
ENDING = "_subscription"
HEAD = "_sub"
TAIL = "scription"
EMPTY = ""
KEY = FAMILY + ENDING
FULL = f"{FAMILY}{HEAD}{TAIL}"
BOTH = (OWN, OTHER)
TABLE = {"claude": OWN, "openai": OTHER}
"""
WORDS = ("OWN", "OTHER", "FAMILY", "ENDING", "HEAD", "TAIL", "EMPTY", "KEY", "FULL")
TEXTS = (
    "''",
    "'x'",
    "'claude'",
    "'openai'",
    "'_subscription'",
    "'_sub'",
    "'scription'",
    "'claude_subscription'",
    "z",
    "NAME + '_sub'",
    "NAME + WORD",
    "WORD + 'scription'",
    "f'{WORD}{NAME}'",
)
REBIND = (
    "NAME = TEXT",
    "print(NAME := TEXT)",
    "print([w for w in rows if (NAME := TEXT)])",
    "print([lambda a=(NAME := TEXT): a for w in rows])",
    "print([lambda *, a=(NAME := TEXT): a for w in rows])",
    "print(lambda a=(NAME := TEXT): a)",
    "def other(a=(NAME := TEXT)): pass",
    "def other(*, a: (NAME := TEXT) = 1): pass",
    "@wrap(NAME := TEXT)\ndef other(): pass",
    "class Other(wrap(NAME := TEXT)): pass",
    "for NAME in (TEXT, 'y'): pass",
    "if rows:\n    NAME = TEXT",
    "NAME += TEXT",
    "def put():\n    global NAME\n    NAME = TEXT",
)
FORMS = (
    "NAME",
    "x == NAME",
    "x + NAME",
    "f'{x}{NAME}'",
    "f'{NAME}_subscription'",
    "NAME + ENDING",
    "FAMILY + NAME",
    "x + HEAD + TAIL",
    "x + NAME + TAIL",
    "x + HEAD + NAME",
    "FAMILY + EMPTY == x",
    "row.get('family', NAME)",
    "TABLE[NAME]",
    "TABLE[NAME + EMPTY]",
    "(OTHER, NAME)",
    "[*BOTH, NAME]",
    "KEY",
    "{NAME: 1}",
)
PLACES = (
    "y = @",
    "def use(x, row):\n    return @",
    "class Rule:\n    y = @",
    "y = [@ for x in rows]",
    "y = lambda x: @",
)


def python_case(random: Random) -> tuple[str, list[str]]:
    """A place that reads names, and the statements that bind them again; every one is a whole source."""
    name = random.choice(WORDS)
    place = random.choice(PLACES).replace("@", random.choice(FORMS).replace("NAME", name))
    again = [
        random.choice(REBIND)
        .replace("TEXT", random.choice(TEXTS))
        .replace("NAME", random.choice((name, name, random.choice(WORDS))))
        .replace("WORD", random.choice(WORDS))
        for _ in range(random.randint(1, 3))
    ]
    return place, again


IMPORTS = {
    "a name": ("from agent_hub.SOURCE import VALUE as NAME", "NAME"),
    "a module": ("import agent_hub.SOURCE as NAME", "NAME.VALUE"),
    "a module of the package": ("from agent_hub import SOURCE as NAME", "NAME.VALUE"),
}
"""Every form of an import that binds one name, and how that name is read."""
LATER = (
    "from agent_hub.other import VALUE as NAME",
    "import agent_hub.other as NAME",
    "from agent_hub.source import VALUE as NAME",
    "NAME = z",
    "NAME = 'y'",
    "for NAME in z: pass",
)
"""What binds the name of an import once more."""
SITES = {
    "between them": "FIRST\ny = @\nLAST",
    "behind them": "FIRST\nLAST\ny = @",
    "behind them, turned": "LAST\nFIRST\ny = @",
    "in two branches": "if z:\n    FIRST\nelse:\n    LAST\ny = @",
    "behind a failed import": "try:\n    FIRST\nexcept ImportError:\n    LAST\ny = @",
    "beside a function that binds it": "FIRST\ndef put():\n    global NAME\n    LAST\ny = @",
    "in a function": "def use(x):\n    FIRST\n    y = @\n    LAST",
    "in a function beside a constant": "NAME = 'w'\ndef use(x):\n    FIRST\n    y = @\n    LAST",
    "in a function beside a constant, turned": "NAME = 'w'\ndef use(x):\n    LAST\n    FIRST\n    y = @",
    "in a function in it": "NAME = 'w'\ndef use(x):\n    FIRST\n    def deeper():\n        return @\n    LAST",
    "in the default of a function in it": (
        "NAME = 'w'\ndef use(x):\n    FIRST\n    def deeper(x, NAME=NAME):\n        return @"
    ),
    "in a class": "NAME = 'w'\nclass Rule:\n    FIRST\n    y = @\n    LAST",
}
"""Where a name is read that an import (`FIRST`) and another statement (`LAST`) bind."""
SOURCES = {
    "once": "VALUE = TEXT",
    "first": "VALUE = TEXT\nVALUE = OTHER",
    "last": "VALUE = OTHER\nVALUE = TEXT",
    "by a function": "VALUE = OTHER\ndef put():\n    global VALUE\n    VALUE = TEXT",
    "through another name": "PART = TEXT\nPART = OTHER\nVALUE = PART",
}
"""How the imported module binds the name to `TEXT`."""


def import_case(form: str, site: str, last: str, source: str, use: str) -> tuple[str, str]:
    """A source that reads an imported name in the expression `use` (its `NAME`), and the module it comes from."""
    first, read = IMPORTS[form]
    text = SITES[site].replace("@", use.replace("NAME", read)).replace("FIRST", first).replace("LAST", last)
    return f"{text}\n".replace("SOURCE", "source"), f"{SOURCES[source]}\n"


BOUND = (
    "const x",
    "let of",
    "const using",
    "var let",
    "const [a]",
    "const { a = b / 2 }",
    "a",
    "a.let",
    "(a)",
    "a!",
    "a as Id<b>",
    "a as Map<b, Id<c>>",
    "a satisfies Id<{ b: c; d: e }>",
    "a[b > c ? 1 : 2]",
    "using",
)
REGEXES = ("/x/", "/'/", "/`/g", '/["]/', "/[)]/", "/\\)/", "/(a|b)/", "/\\/\\/ '/", "/a{2}/", "/[/]/")
VALUES = ("of", "a", "(a)", "a[0]", "1", "f(a)", "of.a", "(of as Id<number>)", "a!", "a.of", "({ a: 1 }).a", "a++")


def slash(random: Random) -> str:
    """An expression with slashes that divide or begin a regular expression."""
    value, other = random.choice(VALUES), random.choice(VALUES)
    return random.choice(
        (
            f"{value} / 2",
            f"{value} / 2 / 3",
            f"{value} / {other} / 2",
            f"({value} as Id<number> / 2) / 3",
            f"a[{value} as Id<number> / 2] / 3",
            f"({value} / 2) / ({other} / 3)",
            f"{random.choice(REGEXES)}.test(a)",
            f"!{random.choice(REGEXES)}.test(a)",
            f"[{random.choice(REGEXES)}, {value} / 2]",
            f"`a${{{value} / 2}}/${{{random.choice(REGEXES)}.exec(a)}}`",
            f"{value} / 2 + 'a/b'.length / 3",
            f"({{ a: {value} / 2, b: {random.choice(REGEXES)} }}.b)",
        )
    )


def script_case(random: Random) -> str:
    """Valid statements with loops and slashes; the last one names a kind."""
    found = []
    for _ in range(random.randint(1, 8)):
        kind = random.randint(0, 5)
        if kind == 0:
            found.append(f"for ({random.choice(BOUND)} of {random.choice(REGEXES)}.exec(a) ?? []) {{ f(a); }}")
        elif kind == 1:
            found.append(f"for ({random.choice(BOUND)} of {slash(random)}) f(a);")
        elif kind == 2:
            found.append(f"for (let i = {slash(random)}; i < of / 2 || i > of / 3; i++) f(i);")
        elif kind == 3:
            found.append(f"if ({slash(random)}) {{ {random.choice(REGEXES)}.test(a); }}")
        elif kind == 4:
            found.append(f"{{ a; }}\n{random.choice(REGEXES)}.test(a);")
        else:
            found.append(f"f({slash(random)});")
    return "\n".join((*found, "f(a === 'claude_subscription', `${a}_subscription`);"))
