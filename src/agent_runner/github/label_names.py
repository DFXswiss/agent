"""Whether a request names the label `ci` or would put it on an issue or pull request (ADR-983): facts for the hub.

The owner's decision of 2026-12-11: the label `ci` (any case, with surrounding whitespace: `is_ci`) is added to a pull
request only once a defect-free Review 1 comment names its current head, and never to an issue by the platform. The
hub decides (`agent_hub.operations.labels`); the runner refuses nothing by a rule of its own (KONZEPT E-76, E-78). This
module only tells what a request is, so the runner can name it to the hub (`label_ci.web_facts`):

- `is_ci(name)`, `has_ci(labels)`: a label name, a label list (plain names or label objects) that names `ci`;
  `sends_ci(labels)`: the labels a request sends may name `ci` - also a single string, and a label object given by its
  ID or without a name, which counts as `ci` (fail closed);
- `adds_ci(method, path, body)`: a write request that would put `ci` on an issue or pull request - `POST
  /repos/{r}/issues`, or `PATCH` or `POST /repos/{r}/issues/{n}` (GitHub routes both), with `labels` naming `ci`,
  `POST`/`PUT /repos/{r}/issues/{n}/labels` naming `ci`, `PATCH` or `POST /repos/{r}/labels/{name}` with `new_name`
  `ci` (a rename puts `ci` on every issue that carries the label), and every GraphQL mutation whose body - query or
  variables - names a label (label IDs are opaque). A repository may be named `/repos/{owner}/{repo}` or
  `/repositories/{id}` (GitHub serves both); an issue number is any segment (GitHub also resolves `5abc`, `5.json` or
  `+5` to issue 5); the paths may carry the prefix of a GitHub Enterprise or Gitea API (`/api/v3`, `/api/v1`), and they
  are compared without case, with percent escapes decoded, runs of slashes as one and dot segments removed, as the
  request reaches the server (`normal_path`). Removing a label is none.
- `adds_ci_text(method, path, text)`: the same for a body given as text (`web.request`): JSON is judged as JSON; a
  body that is no JSON counts as naming `ci` on every label-write path (fail closed).
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Mapping
from urllib.parse import unquote

CI = "ci"

_PREFIX = r"(?:/api/v[0-9]+)?"
_REPO = _PREFIX + r"(?:/repos/[^/]+/[^/]+|/repositories/[^/]+)"
_CREATE = re.compile(_REPO + r"/issues/?", re.IGNORECASE)
_EDIT = re.compile(_REPO + r"/issues/[^/]+/?", re.IGNORECASE)
_ADD = re.compile(_REPO + r"/issues/[^/]+/labels/?", re.IGNORECASE)
_RENAME = re.compile(_REPO + r"/labels/[^/]+/?", re.IGNORECASE)
_GRAPHQL = re.compile(r"(?:/api)?(?:/v[0-9]+)?/graphql/?", re.IGNORECASE)
_SLASHES = re.compile(r"/{2,}")


def normal_path(path: str) -> str:
    """The path as it reaches the server: percent escapes decoded (repeatedly, so a double escape does not hide a
    name), runs of slashes as one and the dot segments `.` and `..` removed."""
    for _ in range(3):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    merged = _SLASHES.sub("/", path)
    # the dot segments, removed as the HTTP client removes them before it sends the request (RFC 3986 5.2.4)
    return posixpath.normpath(merged) if merged else merged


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


def _sent(labels: object) -> object:
    """The labels a request sends: a single label given as a string (GitHub takes it) as a list of one."""
    return [labels] if isinstance(labels, str) else labels


def sends_ci(labels: object) -> bool:
    """Whether the labels a request sends may name `ci`: a name that is `ci` (`is_ci`), or a label object that names a
    label by its `id` or has no name as a string - GitHub resolves a label by its ID, which tells nothing of its name,
    so such an object counts as `ci` (fail closed). Labels as GitHub answers them carry IDs and names: `has_ci`."""
    items = _sent(labels)
    if not isinstance(items, list | tuple):
        return False
    return any(
        is_ci(item)
        or (isinstance(item, Mapping) and ("id" in item or "node_id" in item or not isinstance(item.get("name"), str)))
        or (isinstance(item, Mapping) and is_ci(item.get("name")))
        for item in items
    )


def _labels_of(body: object) -> object:
    """The labels of an add or replace request: `{"labels": [...]}`, or the plain list or the single string GitHub also
    takes."""
    return body.get("labels") if isinstance(body, Mapping) else body


def adds_ci(method: str, path: str, body: object) -> bool:
    """Whether a write request would put `ci` on an issue or pull request (module docstring); `path` is below the API
    host, without a query; it is read as a server reads it (`normal_path`)."""
    verb, path = method.upper(), normal_path(path)
    if verb == "POST" and _GRAPHQL.fullmatch(path):
        # the whole body - query, variables and every operation of a batch - since label IDs may come as variables
        text = json.dumps(body, default=str, ensure_ascii=False)
        return bool(_MUTATION.search(text) and _LABEL.search(text))
    edits = verb in ("PATCH", "POST")
    if (verb == "POST" and _CREATE.fullmatch(path)) or (edits and _EDIT.fullmatch(path)):
        return isinstance(body, Mapping) and sends_ci(body.get("labels"))
    if verb in ("POST", "PUT") and _ADD.fullmatch(path):
        return sends_ci(_labels_of(body))
    renamed = isinstance(body, Mapping) and is_ci(body.get("new_name"))
    return edits and bool(_RENAME.fullmatch(path)) and renamed


UNREADABLE: dict[str, object] = {"labels": [CI], "new_name": CI, "query": "mutation { label }"}
"""What a body that is no JSON counts as: every label write of `adds_ci` (fail closed)."""


def adds_ci_text(method: str, path: str, text: str) -> bool:
    """`adds_ci` for a body given as text (module docstring)."""
    try:
        body: object = json.loads(text) if text else None
    except ValueError:
        body = UNREADABLE
    return adds_ci(method, path, body)
