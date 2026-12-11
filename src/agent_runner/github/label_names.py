"""Whether a request names the label `ci` or may put it on an issue or pull request (ADR-983): facts for the hub.

The owner's decision of 2026-12-11: the label `ci` (any case, with surrounding whitespace: `is_ci`) is added to a pull
request only once a defect-free Review 1 comment names its current head, and never to an issue by the platform. The
hub decides (`agent_hub.operations.labels`); the runner refuses nothing by a rule of its own (KONZEPT E-76, E-78). This
module only tells what a request is, so the runner can name it to the hub (`label_ci.web_facts`):

- `is_ci(name)`, `has_ci(labels)`: a label name, a label list (plain names or label objects) that names `ci`;
  `sends_ci(labels)`: the labels a request sends may name `ci` - also a single string, and a label object given by its
  ID or without a name, which counts as `ci` (fail closed).
- `adds_ci(method, path, body)`: a write request (`POST`, `PUT`, `PATCH`) that may put `ci` on an issue or pull
  request. It does not follow GitHub's routes, which accept more spellings than any list keeps up with (`POST` as well
  as `PATCH`, `/repositories/{id}`, issue numbers like `5abc` or `+5`, escaped slashes, dot segments, API prefixes); it
  fails closed instead:
  - a GraphQL request (the path names `graphql`) whose body - every decoded text of it: query, variables, every
    operation of a batch - holds `mutation` and `label` anywhere, in any case (label IDs are opaque);
  - any other write whose path names `issues` or `labels` in any case and in any reading - the path as
    sent and every decoding of its percent escapes, until nothing changes; a path still escaped after `DECODE_ROUNDS`
    counts as naming them - and whose body, at any depth, sends labels that may name `ci` (`sends_ci` on every
    `labels` or `label` key: a list, a single string, any other shape counts; a body that is itself a list or a string
    is one) or names `ci` as `name` or `new_name` (a rename puts `ci` on every issue that carries the label; creating
    a label `ci` counts as well, fail closed) - the Issue Import API takes `{"issue": {"labels": [...]}}` -, or whose
    query string has a value `ci` (`query_ci`).
  A body nested deeper than `MAX_DEPTH` counts on such a path (fail closed). Removing a label (`DELETE`) is none.
- `adds_ci_text(method, path, text)`: the same for a body given as text (`web.request`): JSON is judged as JSON; a
  body that is no JSON counts as naming `ci` on every such path (fail closed).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from urllib.parse import parse_qsl, unquote

CI = "ci"
WRITES = frozenset({"POST", "PUT", "PATCH"})
DECODE_ROUNDS = 8
"""Percent escapes are decoded at most this often; a path still escaped after that counts as a label path."""

_TARGETS = re.compile(r"issues|labels", re.IGNORECASE)
"""Every route that puts a label on an issue or pull request names one of them (under `/repos/{o}/{r}` and
`/repositories/{id}` alike)."""
_GRAPHQL = re.compile(r"graphql", re.IGNORECASE)
_MUTATION = re.compile(r"mutation", re.IGNORECASE)
_LABEL = re.compile(r"label", re.IGNORECASE)


def is_ci(name: object) -> bool:
    """The label `ci` in any case, with surrounding whitespace."""
    return isinstance(name, str) and name.strip().casefold() == CI


def names(labels: object) -> list[object]:
    """The names of a label list: plain names or label objects (`{"name": ...}`); anything else as it is."""
    if not isinstance(labels, list | tuple):
        return []
    return [item.get("name") if isinstance(item, Mapping) else item for item in labels]


def has_ci(labels: object) -> bool:
    """The label list names `ci` (`is_ci`)."""
    return any(is_ci(name) for name in names(labels))


def _item_ci(item: object) -> bool:
    """One label a request sends may name `ci`: a name that is `ci`; a label object given by its `id` or `node_id`, or
    without a name as a string (GitHub resolves a label by its ID, which tells nothing of its name), or named `ci`; and
    anything that is neither a name nor a label object (a nested list, a number) - fail closed."""
    if isinstance(item, str):
        return is_ci(item)
    if isinstance(item, Mapping):
        named = item.get("name")
        return "id" in item or "node_id" in item or not isinstance(named, str) or is_ci(named)
    return True


def sends_ci(labels: object) -> bool:
    """Whether the labels a request sends may name `ci` (`_item_ci` for each): a list, a single string, and - fail
    closed - any other value but `None` (an object, a number). Labels as GitHub answers them carry IDs and names:
    `has_ci`."""
    if labels is None:
        return False
    items = [labels] if isinstance(labels, str) else labels
    if not isinstance(items, list | tuple):
        return True
    return any(_item_ci(item) for item in items)


def _strings(value: object) -> list[str]:
    """Every text of a JSON value - keys and strings at any depth - as decoded text (no JSON escapes)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for key, item in value.items() for text in (str(key), *_strings(item))]
    if isinstance(value, list | tuple):
        return [text for item in value for text in _strings(item)]
    return []


def query_ci(query: str) -> bool:
    """A query string that may name `ci`: a parameter value (in any decoding, also one of a comma list) that is `ci`."""
    found, escaped = readings(query)
    if escaped:
        return True
    values = (value for reading in found for _key, value in parse_qsl(reading, keep_blank_values=True))
    return any(is_ci(part) for value in values for part in value.split(","))


def readings(path: str) -> tuple[list[str], bool]:
    """The path as sent and every decoding of its percent escapes until nothing changes, and whether escapes are left
    after `DECODE_ROUNDS`."""
    found = [path]
    for _ in range(DECODE_ROUNDS):
        decoded = unquote(found[-1])
        if decoded == found[-1]:
            return found, False
        found.append(decoded)
    return found, unquote(found[-1]) != found[-1]


LABEL_KEYS = frozenset({"labels", "label"})
NAME_KEYS = frozenset({"name", "new_name"})


def _nested(value: object) -> bool:
    """Some object at any depth of `value` sends labels that may name `ci` (a key of `LABEL_KEYS`, any case) or names
    `ci` under a key of `NAME_KEYS` - as the Issue Import API takes `{"issue": {"labels": [...]}}`."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            folded = str(key).casefold()
            if (folded in LABEL_KEYS and sends_ci(item)) or (folded in NAME_KEYS and is_ci(item)) or _nested(item):
                return True
        return False
    if isinstance(value, list | tuple):
        return any(_nested(item) for item in value)
    return False


def _named(body: object) -> bool:
    """The body sends labels that may name `ci`, or names `ci` as a label's name or new name, at any depth (module
    docstring); a body that is itself a list or a string is a list of labels."""
    return _nested(body) or (not isinstance(body, Mapping) and sends_ci(body))


MAX_DEPTH = 64
"""A body nested deeper than this is not walked: it counts as naming `ci` on a label or GraphQL path (fail closed), so
no walk ever ends in a `RecursionError` that would leave the operation unanswered."""


def too_deep(value: object) -> bool:
    """`value` nests lists or objects deeper than `MAX_DEPTH` (walked without recursion)."""
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, Mapping | list | tuple):
            if depth >= MAX_DEPTH:
                return True
            children = item.values() if isinstance(item, Mapping) else item
            stack.extend((child, depth + 1) for child in children)
    return False


def adds_ci(method: str, path: str, body: object, query: str = "") -> bool:
    """Whether a write request may put `ci` on an issue or pull request (module docstring); `path` is below the API
    host, `query` its query string. A body nested deeper than `MAX_DEPTH` counts on such a path (fail closed)."""
    if method.upper() not in WRITES:
        return False
    found, escaped = readings(path)
    graphql = any(_GRAPHQL.search(reading) for reading in found)
    labelled = escaped or any(_TARGETS.search(reading) for reading in found)
    if not (graphql or labelled):
        return False
    if too_deep(body):
        return True
    if graphql:
        # every decoded text of the body - query, variables, every operation of a batch - since label IDs may come as
        # variables and the keyword may follow a newline; no word boundary (fail closed)
        text = " ".join(_strings(body))
        if _MUTATION.search(text) and _LABEL.search(text):
            return True
    return labelled and (_named(body) or query_ci(query))


UNREADABLE: dict[str, object] = {"labels": [CI], "new_name": CI, "query": "mutation { label }"}
"""What a body that is no JSON counts as: every label write of `adds_ci` (fail closed)."""


def adds_ci_text(method: str, path: str, text: str, query: str = "") -> bool:
    """`adds_ci` for a body given as text (module docstring); a body that is no JSON, or nested too deep to parse, is
    `UNREADABLE`."""
    try:
        body: object = json.loads(text) if text else None
    except (ValueError, RecursionError):
        body = UNREADABLE
    return adds_ci(method, path, body, query)
