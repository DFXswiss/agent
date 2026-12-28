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
  - a GraphQL request (the path names `graphql`) whose body or query string - every decoded text of them: query,
    variables, every operation of a batch, and the texts of every text that is itself JSON (`graphql_texts`) - holds
    `mutation` and `label` or `template` anywhere, in any case (label IDs are opaque, and an issue template assigns
    its labels), or cannot be read to the end;
  - any other write whose path names `issues` or `labels` in any case and in any reading - the path as
    sent and every decoding of its percent escapes, until nothing changes; a path still escaped after `DECODE_ROUNDS`
    counts as naming them - and whose body, at any depth, sends labels that may name `ci` (`sends_ci` on every
    `labels` or `label` key: a list, a single string, any other shape counts; a body that is itself a list or a string
    is one) or names `ci` as `name` or `new_name` (a rename puts `ci` on every issue that carries the label; creating
    a label `ci` counts as well, fail closed) - the Issue Import API takes `{"issue": {"labels": [...]}}` -, or whose
    query string (split on `&` and `;`) has a value `ci` or sends a label by another field than its name, such as
    `labels[][id]` (`query_ci`).
  A body nested deeper than `MAX_DEPTH` counts on such a path (fail closed). Removing a label (`DELETE`) is none.
- `adds_ci_text(method, path, text)`: the same for a body given as text (`web.request`): JSON is judged as JSON; a
  body that is no JSON, or names a key of an object twice (which one a server keeps is unknown), counts as naming `ci`
  on every such path (fail closed).
- `names_person(labels)`, `person_text(method, path, text, query)`: the same two facts for a label `waits-for:<login>`
  (any case, with surrounding whitespace), which no operation sets (#3317). A write request on a route that writes
  labels (`_LABEL_ROUTE`, in any reading of the path) counts when it sends such a name as a label or as a label's name,
  in JSON, a form or the query string; a GraphQL request when it creates or renames a label with such a name. A comment
  or a search that mentions `waits-for:` does not count.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from urllib.parse import parse_qsl, unquote

CI = "ci"
PERSON_PREFIX = "waits-for:"
"""The start of a label that names who waits for whom: it stands only on agent.dfx.swiss (#3317)."""
WRITES = frozenset({"POST", "PUT", "PATCH"})
DECODE_ROUNDS = 8
"""Percent escapes are decoded at most this often; a path still escaped after that counts as a label path."""

_TARGETS = re.compile(r"issues|labels", re.IGNORECASE)
"""Every route that puts a label on an issue or pull request names one of them (under `/repos/{o}/{r}` and
`/repositories/{id}` alike)."""
_LABEL_ROUTE = re.compile(r"(?:import/)?issues|issues/[^/]+(?:/labels)?|labels(?:/.+)?", re.IGNORECASE)
"""The REST routes below a repository that write the labels of an issue or the name of a label: a new or an imported
issue, an issue itself, its labels, a new label and a label itself."""
GRAPHQL = re.compile(r"graphql", re.IGNORECASE)
"""A path that names GraphQL in any reading (`readings`): the GraphQL endpoint (also of `review_once.web_facts`)."""
_MUTATION = re.compile(r"mutation", re.IGNORECASE)
_LABEL = re.compile(r"label|template", re.IGNORECASE)
"""A label, or an issue template, which assigns its labels (`CreateIssueInput.issueTemplate`)."""
_LABEL_NAMED = re.compile(r"(?:create|update)label", re.IGNORECASE)
"""The GraphQL mutations that give a label its name (`createLabel`, `updateLabel`)."""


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


def names_person(labels: object) -> bool:
    """The label list names a person to wait for (`PERSON_PREFIX`, any case, with surrounding whitespace)."""
    return any(isinstance(name, str) and name.strip().casefold().startswith(PERSON_PREFIX) for name in names(labels))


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


_SEPARATORS = re.compile(r"[&;]")


def params(query: str) -> list[tuple[str, str]]:
    """The keys and values of a query string, split on `&` and on `;` (which some servers take as well)."""
    return [pair for part in _SEPARATORS.split(query) for pair in parse_qsl(part, keep_blank_values=True)]


_LABEL_KEY = re.compile(r"label", re.IGNORECASE)
_NAME_LIST = re.compile(r"labels?(\[\d*\])?", re.IGNORECASE)
"""A query key that sends label names (`labels`, `labels[]`, `labels[0]`, `label`); any other key that names `label` -
`labels[][id]`, `labels[0][node_id]` - sends labels by another field, which counts as `ci` (`_item_ci`)."""


def query_ci(query: str) -> bool:
    """A query string that may name `ci`: a parameter value (in any decoding, also one of a comma list) that is `ci`,
    or a key that names `label` but is no plain list of names (a label by its ID, fail closed)."""
    found, escaped = readings(query)
    if escaped:
        return True
    pairs = [pair for reading in found for pair in params(reading)]
    if any(_LABEL_KEY.search(key) and not _NAME_LIST.fullmatch(key.strip()) for key, _value in pairs):
        return True
    return any(is_ci(part) for _key, value in pairs for part in value.split(","))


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
    graphql = any(GRAPHQL.search(reading) for reading in found)
    labelled = escaped or any(_TARGETS.search(reading) for reading in found)
    if not (graphql or labelled):
        return False
    if too_deep(body):
        return True
    if graphql:
        # every decoded text of the body and the query string - query, variables (also as a JSON text), every operation
        # of a batch - since label IDs may come as variables and the keyword may follow a newline; no word boundary
        texts = graphql_texts(body, query)
        if texts is None:
            return True
        text = " ".join(texts)
        if _MUTATION.search(text) and _LABEL.search(text):
            return True
    return labelled and (_named(body) or query_ci(query))


JSON_ROUNDS = 4
"""A text holding JSON is read at most this often in a row (a JSON text inside a JSON text ...); deeper counts."""


class DuplicateKeyError(ValueError):
    """A JSON object names a key twice: which one a server keeps is unknown, so the text is unreadable."""


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _value in pairs]
    if len(set(keys)) != len(keys):
        raise DuplicateKeyError(keys)
    return dict(pairs)


def load(text: str) -> object:
    """`json.loads` that refuses an object with a key twice (`DuplicateKeyError`, a `ValueError`)."""
    return json.loads(text, object_pairs_hook=_pairs)


def graphql_texts(body: object, query: str) -> list[str] | None:
    """Every text a GraphQL request may carry its operation in: the texts of the body (`_strings`), the keys and
    values of every reading of the query string, and the texts of every one of them that is itself JSON, for
    `JSON_ROUNDS` rounds. None when it cannot be read to the end (fail closed): escapes left in the query string, JSON
    nested deeper than `MAX_DEPTH` or `JSON_ROUNDS`, or with a key twice."""
    found, escaped = readings(query)
    if escaped:
        return None
    texts: list[str] = []
    pending = [*_strings(body), *(text for reading in found for pair in params(reading) for text in pair)]
    for _ in range(JSON_ROUNDS):
        texts.extend(pending)
        inner: list[str] = []
        for text in pending:
            try:
                value = load(text)
            except json.JSONDecodeError:
                continue  # no JSON: searched as the text it is
            except (ValueError, RecursionError):
                return None  # JSON that does not read to the end: a key twice, nested or an integer too long
            if too_deep(value):
                return None
            inner.extend(_strings(value))
        if not inner:
            return texts
        pending = inner
    return None


UNREADABLE: dict[str, object] = {"labels": [CI], "new_name": CI, "query": "mutation { label }"}
"""What a body that is no JSON counts as: every label write of `adds_ci` (fail closed)."""


def adds_ci_text(method: str, path: str, text: str, query: str = "") -> bool:
    """`adds_ci` for a body given as text (module docstring); a body that is no JSON, nested too deep to parse, or with
    a key twice in an object (`load`), is `UNREADABLE`."""
    try:
        body: object = load(text) if text else None
    except (ValueError, RecursionError):
        body = UNREADABLE
    return adds_ci(method, path, body, query)


def _person_label(item: object) -> bool:
    """A label a request sends names a person to wait for: a name, a label object by its `name`, or a list of them. A
    name is read as a whole, since a label's name may hold a comma."""
    if isinstance(item, Mapping):
        item = item.get("name")
    if isinstance(item, list | tuple):
        return any(_person_label(entry) for entry in item)
    return isinstance(item, str) and item.strip().casefold().startswith(PERSON_PREFIX)


def _person_nested(value: object) -> bool:
    """Some object at any depth of `value` sends such a label under a key of `LABEL_KEYS` or `NAME_KEYS`."""
    if isinstance(value, Mapping):
        return any(
            (str(key).casefold() in LABEL_KEYS | NAME_KEYS and _person_label(item)) or _person_nested(item)
            for key, item in value.items()
        )
    return isinstance(value, list | tuple) and any(_person_nested(item) for item in value)


def _person_pairs(text: str) -> bool:
    """A query string or a form sends such a label: a key that names `label`, whose value may list names split by
    commas, or `name` or `new_name`."""
    return any(
        (key.strip().casefold() in NAME_KEYS and _person_label(value))
        or (_LABEL_KEY.search(key) and _person_label(value.split(",")))
        for reading in readings(text)[0]
        for key, value in params(reading)
    )


def _person_graphql(text: str, query: str) -> bool:
    """A GraphQL request names such a label: a mutation that creates or renames a label (`_LABEL_NAMED`; every other one
    takes labels by their opaque ID) with `waits-for:` in one of its texts, or in the text as sent when it does not read
    to the end."""
    try:
        texts = graphql_texts(load(text) if text else None, query)
    except (ValueError, RecursionError):
        texts = None
    found = " ".join([text, *readings(query)[0]] if texts is None else texts)
    return bool(_MUTATION.search(found) and _LABEL_NAMED.search(found)) and PERSON_PREFIX in found.casefold()


def _person_body(text: str) -> bool:
    """The body of a request on a label path, JSON or a form, sends such a label; JSON that does not read to the end
    counts when `waits-for:` stands anywhere in it."""
    try:
        body = load(text) if text else None
    except json.JSONDecodeError:
        return _person_pairs(text)
    except (ValueError, RecursionError):
        return PERSON_PREFIX in text.casefold()
    if too_deep(body):
        return PERSON_PREFIX in text.casefold()
    return _person_nested(body) or (not isinstance(body, Mapping) and _person_label(body))


def _route(path: str) -> str:
    """What a REST path names below its repository (`/repos/{o}/{r}` or `/repositories/{id}`), without empty and dot
    segments; empty for any other path. So no name of an owner, a repository or a file counts as a route."""
    parts: list[str] = []
    for part in re.split(r"[?#]", path, maxsplit=1)[0].split("/"):
        if part == "..":
            del parts[-1:]
        elif part not in ("", "."):
            parts.append(part)
    for index, part in enumerate(parts):
        taken = {"repos": 3, "repositories": 2}.get(part.casefold())
        if taken is not None:
            return "/".join(parts[index + taken :])
    return ""


def person_text(method: str, path: str, text: str, query: str = "") -> bool:
    """Whether a write request sends a label `waits-for:<login>` (module docstring). Only what the request sends as a
    label or as a label's name counts, so a comment, a text or a search that mentions `waits-for:` is none."""
    if method.upper() not in WRITES:
        return False
    paths = readings(path)[0]
    # a REST path may name GraphQL as well, in the name of its owner or repository: then both readings count
    if any(GRAPHQL.search(reading) for reading in paths) and _person_graphql(text, query):
        return True
    labelled = any(_LABEL_ROUTE.fullmatch(_route(reading)) for reading in paths)
    return labelled and (_person_pairs(query) or _person_body(text))
