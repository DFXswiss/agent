"""The requests that take a pull request out of draft, and the permit that lets one through (ADR-1298): pure functions,
no GitHub.

The owner's order of 2026-12-15 after DFXswiss/agent#1290: "sicherstellen, dass sowas nie wieder passiert". No path of
the platform marks a pull request ready unless the Ready rule (`ready_rule`) passed for exactly that pull request at its
current head. Three places use this module:

- the GitHub client (`client.GitHubClient.request`), for every write request (`refusal`): the backstop of every path
  of the runner, also those without a pre-check (a background job, a future executor). It raises
  `client.ReadyRefused` before anything is sent unless a permit of the Ready rule names the pull request;
- the formal check of `web.request` (`vaultuse.web.check`, `web_refusal`): a request with a vault item never carries
  such a write;
- the hub's read-only reader of the core pull requests (`agent_hub.pulls.github_app`) keeps its own copy of
  `names_ready`, since the hub imports nothing of the runner.

**The shapes** (`shape`):

- GraphQL: a write whose JSON body has a `query` text that names the mutation `markPullRequestReadyForReview`
  (`names_ready`: in any case and with any whitespace inside, also under an alias or beside other mutations). Its
  `ids` are every text of its `variables` (at any depth) and every string literal of the query: the pull requests it
  may name. A body that is a list (a batch of operations) counts when one of its operations does.
- REST create: `POST /repos/{o}/{r}/pulls` whose body does not ask for `draft: true` (GitHub opens a pull request
  without `draft` as ready). A new pull request of a task is never permitted (its head carries no review comment
  yet); its id is `release_key` of its head and base, for the one exception below.
- REST update: a write to `/repos/{o}/{r}/pulls/{n}` whose body names `draft` with anything but `true`; its id is
  `<owner>/<name>#<n>` in lower case (`pull_key`).

The path is matched at its end, so an API URL with a prefix (`/api/v3` of a GitHub Enterprise server) is matched too.

**The permit** (`PERMIT`, set only by `ready_rule.permit` after the Ready rule passed): the node id and the
`pull_key` of exactly one pull request. A GraphQL write passes only when it names at least one id and every id it names
is permitted; a REST update only when its `pull_key` is permitted; a REST create only under the release permit below.

**The release pull requests** (`release_create`): the CI controller opens the release pull requests of a repository's
release rule (`develop` -> `staging`, `staging` -> `main`, 16-ci-runners.md section 18.2) as GitHub opens them, not as
drafts: they get no review comments by the repositories' rules and keep their own rules (ADR-1153), their checks are
the push runs of their head, and a person merges them. `AppGitHub.open_release` is the one caller: its permit names
exactly the repository, head and base of that one request (`release_key`), for the block only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

READY = "markpullrequestreadyforreview"
"""The GraphQL mutation that marks a pull request ready, case-folded (`names_ready`)."""
WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
PULLS_RE = re.compile(r"/repos/([^/?#]+)/([^/?#]+)/pulls(?:/([0-9]+))?/*$", re.IGNORECASE)
"""The REST routes that create (`/pulls`) or update (`/pulls/{n}`) a pull request, at the end of a path."""
LITERAL_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
"""A string literal of a GraphQL query (a node id given inline instead of in `variables`)."""
_SPACE = re.compile(r"\s+")
PERMIT: ContextVar[frozenset[str]] = ContextVar("github_ready_permit", default=frozenset())
"""The pull requests the running block may take out of draft (module docstring, "The permit")."""
MESSAGE = (
    "ready_rule=ready_not_permitted: The platform takes a pull request out of draft only through the Ready rule, which"
    " needs a valid Review 1 and a clean Review 2 comment of exactly its current head; this request did not pass it and"
    " was not sent (ADR-1298)."
)
"""The sentence of a refused request (`client.ReadyRefused`, `web_refusal`)."""


@dataclass(frozen=True)
class Shape:
    """A request that takes a pull request out of draft: `kind` (`graphql`, `create`, `update`) and the `ids` of the
    pull requests it names (module docstring)."""

    kind: str
    ids: frozenset[str]


def names_ready(text: str) -> bool:
    """Whether `text` names the mutation `markPullRequestReadyForReview`, in any case and with any whitespace inside."""
    return READY in _SPACE.sub("", text).casefold()


def pull_key(repo: str, number: int) -> str:
    """The id of a REST update of pull request `number` of `repo` (`owner/name`)."""
    return f"{repo.lower()}#{number}"


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def shape(method: str, path: str, body: object) -> Shape | None:
    """The shape of a request (module docstring, "The shapes"), None for any other request. `path` is the path of its
    URL without the query; `body` its JSON body."""
    if method.upper() not in WRITES:
        return None
    return _graphql(body) or _rest(method.upper(), path, body)


def _graphql(body: object) -> Shape | None:
    """The GraphQL shape (module docstring); a list is a batch of operations."""
    if isinstance(body, list):
        found = [item for item in (_graphql(part) for part in body) if item is not None]
        return Shape("graphql", frozenset[str]().union(*(item.ids for item in found))) if found else None
    query = body.get("query") if isinstance(body, Mapping) else None
    if not isinstance(body, Mapping) or not isinstance(query, str) or not names_ready(query):
        return None
    return Shape("graphql", frozenset({*_strings(body.get("variables")), *LITERAL_RE.findall(query)}))


def _rest(method: str, path: str, body: object) -> Shape | None:
    """The REST shapes of a create and an update (module docstring)."""
    route = PULLS_RE.search(path)
    fields = body if isinstance(body, Mapping) else {}
    if route is None:
        return None
    if route.group(3) is None:
        if method != "POST" or fields.get("draft") is True:
            return None
        head, base = fields.get("head"), fields.get("base")
        named = isinstance(head, str) and isinstance(base, str)
        key = release_key(f"{route.group(1)}/{route.group(2)}", str(head), str(base)) if named else None
        return Shape("create", frozenset({key} if key else ()))
    if "draft" not in fields or fields["draft"] is True:
        return None
    return Shape("update", frozenset({pull_key(f"{route.group(1)}/{route.group(2)}", int(route.group(3)))}))


def release_key(repo: str, head: str, base: str) -> str:
    """The id of a REST create of the release pull request `head` -> `base` of `repo` (module docstring, "The release
    pull requests")."""
    return f"create:{repo.lower()}:{head}->{base}"


@contextmanager
def release_create(repo: str, head: str, base: str) -> Iterator[None]:
    """Let the GitHub client open exactly the release pull request `head` -> `base` of `repo` as it is, in the block
    (module docstring, "The release pull requests"); only the CI controller's release rule uses it."""
    token = PERMIT.set(frozenset({release_key(repo, head, base)}))
    try:
        yield
    finally:
        PERMIT.reset(token)


def permitted(found: Shape, permit: frozenset[str]) -> bool:
    """Whether the permit lets the request of `found` through (module docstring, "The permit")."""
    return bool(found.ids) and found.ids <= permit


def refusal(method: str, path: str, body: object) -> str | None:
    """`MESSAGE` for a request of a shape the running block's permit does not let through, else None."""
    found = shape(method, path, body)
    if found is None or permitted(found, PERMIT.get()):
        return None
    return MESSAGE


def web_refusal(method: str, path: str, body: str, texts: list[str] | None) -> str | None:
    """`MESSAGE` for a `web.request` of a shape (never permitted: a request with a vault item does not pass the Ready
    rule): `path` the decoded path of its URL, `body` its text, `texts` every decoded text of its body and query
    (`review_once.web_texts`; None when they do not decode to the end, then the raw body is judged)."""
    if method.upper() not in WRITES:
        return None
    if any(names_ready(text) for text in (texts if texts is not None else [body, path])):
        return MESSAGE
    try:
        parsed: Any = json.loads(body) if body.strip() else {}
    except ValueError:
        parsed = None
    if PULLS_RE.search(path) is not None and not isinstance(parsed, Mapping):
        return MESSAGE  # a pull request route with a body that is no JSON object: fail closed
    return MESSAGE if shape(method, path, parsed) is not None else None
