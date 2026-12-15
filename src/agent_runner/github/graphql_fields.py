"""The top-level fields of the mutations of a GraphQL document (ADR-1298 decision 7): a lexer after the GraphQL
specification and a parser of only as much of a document as tells them; pure functions, no GitHub.

`mutation_fields(text)` returns the names of the top-level fields of every `mutation` operation of the document, in
their order (an alias is read through: `a: createPullRequest(...)` is `createPullRequest`), an empty list for a document
of queries only, and None for anything it cannot classify: a text that does not lex (an unknown character, an open
string or block string), a definition that is neither an operation (`query`, `mutation`, `subscription`, the shorthand
`{ ... }`) nor a fragment, a fragment spread or inline fragment at the top of a mutation (`...F`, `... on Mutation`:
its fields are not read here), an unbalanced selection set or argument list, or anything else out of form. Comments
(`#` to the end of the line), commas and the strings of arguments and default values are read as the specification
reads them, so a field name inside a comment or a string is no field. The caller refuses None (fail closed): an
allowlist is only as good as the reading of the names it judges.
"""

from __future__ import annotations

import re

_TOKEN = re.compile(
    r"""
    (?P<skip>[\s,]+|\#[^\n\r]*)
  | (?P<block>\"\"\"(?:\\\"\"\"|(?!\"\"\").)*\"\"\")
  | (?P<string>\"(?:[^\"\\\n\r]|\\.)*\")
  | (?P<name>[_A-Za-z][_0-9A-Za-z]*)
  | (?P<number>-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)
  | (?P<punct>\.\.\.|[!$&()\:=@\[\]{|}])
    """,
    re.VERBOSE | re.DOTALL,
)
"""One token of a GraphQL document (the specification's lexical grammar, section 2.1): ignored tokens (white space,
line terminators, commas and comments; a byte order mark does not lex, fail closed), block strings, strings, names,
numbers and punctuators."""
OPERATIONS = frozenset({"query", "mutation", "subscription"})
PAIRS = {"{": "}", "(": ")"}


def tokens(text: str) -> list[tuple[str, str]] | None:
    """The significant tokens of `text` as (kind, value): strings are kind `value`, names `name`, numbers `value`,
    punctuators `punct`; None when the text does not lex to its end."""
    found: list[tuple[str, str]] = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            return None
        position = match.end()
        kind = match.lastgroup
        if kind == "skip":
            continue
        found.append(("value" if kind in ("block", "string", "number") else str(kind), match.group()))
    return found


def _close(found: list[tuple[str, str]], start: int) -> int | None:
    """The index after the punctuator that closes the one at `start` (`{` or `(`), None when it is never closed."""
    opening = found[start][1]
    closing, depth = PAIRS[opening], 0
    for index in range(start, len(found)):
        kind, value = found[index]
        if kind != "punct":
            continue
        if value == opening:
            depth += 1
        elif value == closing:
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _skip_directives(found: list[tuple[str, str]], index: int) -> int | None:
    """The index after the directives (`@name` with optional arguments) from `index`."""
    while index < len(found) and found[index] == ("punct", "@"):
        if index + 1 >= len(found) or found[index + 1][0] != "name":
            return None
        index += 2
        if index < len(found) and found[index] == ("punct", "("):
            after = _close(found, index)
            if after is None:
                return None
            index = after
    return index


def _top_fields(found: list[tuple[str, str]], start: int, end: int) -> list[str] | None:
    """The field names of the selection set between `start` (after its `{`) and `end` (its `}`)."""
    names: list[str] = []
    index = start
    while index < end:
        kind, value = found[index]
        if kind != "name":
            return None  # a fragment spread, an inline fragment or anything out of form
        if index + 2 < end and found[index + 1] == ("punct", ":"):
            if found[index + 2][0] != "name":
                return None
            value, index = found[index + 2][1], index + 3
        else:
            index += 1
        names.append(value)
        if index < end and found[index] == ("punct", "("):
            after = _close(found, index)
            if after is None or after > end:
                return None
            index = after
        skipped = _skip_directives(found, index)
        if skipped is None or skipped > end:
            return None
        index = skipped
        if index < end and found[index] == ("punct", "{"):
            index = _close(found, index) or end  # braces are balanced inside the closed selection set
    return names


def _header(found: list[tuple[str, str]], index: int) -> int | None:
    """The index of the `{` that opens the selection set of the operation or fragment whose keyword is at `index`
    (`query`, `mutation` or `subscription` with an optional name, variable definitions and directives; `fragment Name
    on Type` with directives), None when it is out of form."""
    kind, value = found[index]
    if kind != "name" or value not in OPERATIONS | {"fragment"}:
        return None
    index += 1
    if value == "fragment":  # fragment Name on Type
        head = found[index : index + 3]
        if len(head) < 3 or head[0][0] != "name" or head[1] != ("name", "on") or head[2][0] != "name":
            return None
        index += 3
    else:
        if index < len(found) and found[index][0] == "name":
            index += 1  # the operation's name
        if index < len(found) and found[index] == ("punct", "("):
            after = _close(found, index)  # the variable definitions
            if after is None:
                return None
            index = after
    skipped = _skip_directives(found, index)
    if skipped is None or skipped >= len(found) or found[skipped] != ("punct", "{"):
        return None
    return skipped


def mutation_fields(text: str) -> list[str] | None:
    """The top-level fields of every mutation of the document `text` (module docstring), None when it cannot be
    classified."""
    found = tokens(text)
    if found is None:
        return None
    names: list[str] = []
    index = 0
    while index < len(found):
        shorthand = found[index] == ("punct", "{")  # the shorthand of a query
        selection = index if shorthand else _header(found, index)
        end = None if selection is None else _close(found, selection)
        if selection is None or end is None:
            return None
        if found[index] == ("name", "mutation"):
            fields = _top_fields(found, selection + 1, end - 1)
            if fields is None:
                return None
            names.extend(fields)
        index = end
    return names
