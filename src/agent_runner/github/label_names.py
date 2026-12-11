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
  - a GraphQL request (the path names `graphql`) whose body - query, variables, every operation of a batch - holds a
    mutation that names a label (label IDs are opaque);
  - any other write whose path names `issues` or `labels` in any case and in any reading - the path as
    sent and every decoding of its percent escapes, until nothing changes; a path still escaped after `DECODE_ROUNDS`
    counts as naming them - and whose body sends labels that may name `ci` (`sends_ci`: `{"labels": ...}`, a plain list
    or a single string) or names `ci` as `name` or `new_name` (a rename puts `ci` on every issue that carries the
    label; creating a label `ci` counts as well, fail closed).
  Removing a label (`DELETE`) is none.
- `adds_ci_text(method, path, text)`: the same for a body given as text (`web.request`): JSON is judged as JSON; a
  body that is no JSON counts as naming `ci` on every such path (fail closed).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from urllib.parse import unquote

CI = "ci"
WRITES = frozenset({"POST", "PUT", "PATCH"})
DECODE_ROUNDS = 8
"""Percent escapes are decoded at most this often; a path still escaped after that counts as a label path."""

_TARGETS = re.compile(r"issues|labels", re.IGNORECASE)
"""Every route that puts a label on an issue or pull request names one of them (under `/repos/{o}/{r}` and
`/repositories/{id}` alike)."""
_GRAPHQL = re.compile(r"graphql", re.IGNORECASE)
_MUTATION = re.compile(r"\bmutation\b")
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


def sends_ci(labels: object) -> bool:
    """Whether the labels a request sends may name `ci`: a name that is `ci` (`is_ci`, also a single string), or a label
    object that names a label by its `id` or has no name as a string - GitHub resolves a label by its ID, which tells
    nothing of its name, so such an object counts as `ci` (fail closed). Labels as GitHub answers them carry IDs and
    names: `has_ci`."""
    items = [labels] if isinstance(labels, str) else labels
    if not isinstance(items, list | tuple):
        return False
    return any(
        is_ci(item)
        or (isinstance(item, Mapping) and ("id" in item or "node_id" in item or not isinstance(item.get("name"), str)))
        or (isinstance(item, Mapping) and is_ci(item.get("name")))
        for item in items
    )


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


def _named(body: object) -> bool:
    """The body sends labels that may name `ci`, or names `ci` as a label's name or new name (module docstring)."""
    if isinstance(body, Mapping):
        return sends_ci(body.get("labels")) or is_ci(body.get("new_name")) or is_ci(body.get("name"))
    return sends_ci(body)


def adds_ci(method: str, path: str, body: object) -> bool:
    """Whether a write request may put `ci` on an issue or pull request (module docstring); `path` is below the API
    host, without a query."""
    if method.upper() not in WRITES:
        return False
    found, escaped = readings(path)
    if any(_GRAPHQL.search(reading) for reading in found):
        # the whole body - query, variables and every operation of a batch - since label IDs may come as variables
        text = json.dumps(body, default=str, ensure_ascii=False)
        if _MUTATION.search(text) and _LABEL.search(text):
            return True
    return (escaped or any(_TARGETS.search(reading) for reading in found)) and _named(body)


UNREADABLE: dict[str, object] = {"labels": [CI], "new_name": CI, "query": "mutation { label }"}
"""What a body that is no JSON counts as: every label write of `adds_ci` (fail closed)."""


def adds_ci_text(method: str, path: str, text: str) -> bool:
    """`adds_ci` for a body given as text (module docstring)."""
    try:
        body: object = json.loads(text) if text else None
    except ValueError:
        body = UNREADABLE
    return adds_ci(method, path, body)
