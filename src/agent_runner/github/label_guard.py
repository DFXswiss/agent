"""The guard of every write request that could put the label `ci` on an issue or pull request (ADR-983).

The owner's decision of 2026-12-11: no agent, task, subagent or bot of the platform adds the label `ci` (any case,
with surrounding whitespace: `is_ci`) to a pull request or an issue, unless a defect-free Review 1 comment names the
pull request's current head (`label_ci`, which reads those facts). This module is the last line: the runner's GitHub
client (`client.GitHubClient.request`) and `web.request` (`vaultuse.web`) refuse every such request before it is sent,
unless the executor allowed exactly that issue or pull request (`allowed`) after it found the rule kept on fresh facts.

`outgoing(method, path, body)` judges:

- `POST /repos/{r}/issues` with `labels` naming `ci` (a new issue never carries it; nothing allows it);
- `PATCH /repos/{r}/issues/{n}` with `labels` naming `ci` (the list replaces every label);
- `POST` and `PUT /repos/{r}/issues/{n}/labels` naming `ci` (`{"labels": [...]}` or a plain list);
- `PATCH /repos/{r}/labels/{name}` with `new_name` `ci`: renaming a label to `ci` puts `ci` on every issue and pull
  request that carries that label, so nothing allows it;
- every GraphQL mutation that names a label (`addLabelsToLabelable`, the `labelIds` of `createIssue`, `updateIssue`,
  `createPullRequest`, `updatePullRequest`, `createLabel`, `updateLabel`, ...): label IDs are opaque, so such a
  mutation is refused whatever it names - no code of the platform sends one.

The paths may carry the prefix of a GitHub Enterprise or Gitea API (`/api/v3`, `/api/v1`). Removing a label
(`DELETE /repos/{r}/issues/{n}/labels/{name}`) is never refused.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

CI = "ci"
SENT = (
    "label_forbidden=ci: The request would put the label ci on an issue or pull request without the platform's check"
    " of a defect-free Review 1 of the current head; nothing was sent (ADR-983)."
)

_ALLOWED: ContextVar[frozenset[tuple[str, int]]] = ContextVar("label_ci_allowed", default=frozenset())
_PREFIX = r"(?:/api/v[0-9]+)?"
_REPO = _PREFIX + r"/repos/([^/]+/[^/]+)"
_CREATE = re.compile(_REPO + r"/issues/?")
_EDIT = re.compile(_REPO + r"/issues/([0-9]+)/?")
_ADD = re.compile(_REPO + r"/issues/([0-9]+)/labels/?")
_RENAME = re.compile(_REPO + r"/labels/[^/]+/?")
_GRAPHQL = re.compile(r"(?:/api)?(?:/v[0-9]+)?/graphql/?")
_MUTATION = re.compile(r"\bmutation\b")
_LABEL = re.compile(r"label", re.IGNORECASE)
_WORD = re.compile(r"(?<![A-Za-z0-9])ci(?![A-Za-z0-9])", re.IGNORECASE)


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


@contextmanager
def allowed(repo: str, number: int) -> Iterator[None]:
    """Let the guard pass the label write of exactly this issue or pull request in this context (module docstring)."""
    token = _ALLOWED.set(_ALLOWED.get() | {(repo.lower(), number)})
    try:
        yield
    finally:
        _ALLOWED.reset(token)


def _is_allowed(repo: str, number: str) -> bool:
    return (repo.lower(), int(number)) in _ALLOWED.get()


def _labels_of(body: object) -> object:
    """The labels of an add or replace request: `{"labels": [...]}`, or the plain list GitHub also takes."""
    return body.get("labels") if isinstance(body, Mapping) else body


def outgoing(method: str, path: str, body: object) -> str | None:
    """The refusal of a write request that would put `ci` on an issue or pull request (module docstring), None for
    every other request; `path` is below the API host, without a query."""
    verb = method.upper()
    if verb == "POST" and _GRAPHQL.fullmatch(path):
        query = body.get("query") if isinstance(body, Mapping) else None
        text = query if isinstance(query, str) else json.dumps(body, default=str)
        return SENT if _MUTATION.search(text) and _LABEL.search(text) else None
    if verb == "POST" and _CREATE.fullmatch(path):
        return SENT if isinstance(body, Mapping) and has_ci(body.get("labels")) else None
    found = _EDIT.fullmatch(path)
    if verb == "PATCH" and found:
        labels = body.get("labels") if isinstance(body, Mapping) else None
        return SENT if has_ci(labels) and not _is_allowed(found.group(1), found.group(2)) else None
    found = _ADD.fullmatch(path)
    if verb in ("POST", "PUT") and found:
        return SENT if has_ci(_labels_of(body)) and not _is_allowed(found.group(1), found.group(2)) else None
    if verb == "PATCH" and _RENAME.fullmatch(path):
        return SENT if isinstance(body, Mapping) and is_ci(body.get("new_name")) else None
    return None


def outgoing_text(method: str, path: str, text: str) -> str | None:
    """`outgoing` for a body given as text (`web.request`): JSON is judged as JSON; a body that is no JSON counts as
    naming `ci` wherever the word `ci` stands in it (fail closed), and as a GraphQL query by its text."""
    try:
        body: object = json.loads(text) if text else None
    except ValueError:
        body = {"labels": [CI], "new_name": CI, "query": text} if _WORD.search(text) else {"query": text}
    return outgoing(method, path, body)
