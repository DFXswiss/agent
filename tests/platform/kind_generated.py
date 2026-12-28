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


def dividing(random: Random) -> str:
    """The head of a loop that compares, where `of` is a name, so every `/` divides."""
    parts = ("2", "b", "(a ? 1 : 2)", "f(a)", "of", "a[0]", "f('claude_subscription')")
    before = random.choice(("i < b, a > of", "i = 0, a < b, a > of", "a < b, c, d > of", "i < (b), a[1] > of"))
    one, two, three = (random.choice(parts) for _ in range(3))
    test = random.choice(("", "i < of / 2", f"a > of / {three} / 2", "of / 2 / 3"))
    return f"for ({before} / {one} / {two}; {test}; {random.choice(('', 'i++', 'i += of / 2 / 3'))}) f(a);"


def script_case(random: Random) -> str:
    """Valid statements with loops and slashes; the last one names a kind."""
    found = []
    for _ in range(random.randint(1, 8)):
        kind = random.randint(0, 6)
        if kind == 0:
            found.append(f"for ({random.choice(BOUND)} of {random.choice(REGEXES)}.exec(a) ?? []) {{ f(a); }}")
        elif kind == 1:
            found.append(f"for ({random.choice(BOUND)} of {slash(random)}) f(a);")
        elif kind == 2:
            found.append(f"for (let i = {slash(random)}; i < of / 2 || i > of / 3; i++) f(i);")
        elif kind == 3:
            found.append(f"if ({slash(random)}) {{ {random.choice(REGEXES)}.test(a); }}")
        elif kind == 4:
            found.append(dividing(random))
        elif kind == 5:
            found.append(f"{{ a; }}\n{random.choice(REGEXES)}.test(a);")
        else:
            found.append(f"f({slash(random)});")
    return "\n".join((*found, "f(a === 'claude_subscription', `${a}_subscription`);"))
