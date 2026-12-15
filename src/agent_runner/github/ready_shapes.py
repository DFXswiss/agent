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
- GraphQL create: a write whose `query` names the mutation `createPullRequest` (any case, whitespace, alias, batch)
  and does not ask for a draft for every one of them (`drafted`: `draft: true` inline, as a scalar variable that is
  `true`, or inside an input object of `variables`; any other `draft` refuses). It opens a ready pull request like a
  REST create without `draft: true` and is never permitted (the release permit covers only its REST create).
- REST create: `POST /repos/{o}/{r}/pulls` whose body does not ask for `draft: true` (GitHub opens a pull request
  without `draft` as ready). A new pull request of a task is never permitted (its head carries no review comment
  yet); its id is `release_key` of its head and base, for the one exception below.
- REST update: a write to `/repos/{o}/{r}/pulls/{n}` whose body names `draft` with anything but `true`; its id is
  `<owner>/<name>#<n>` in lower case (`pull_key`).

The path is matched at its end, so an API URL with a prefix (`/api/v3` of a GitHub Enterprise server) is matched too.

**The permit** (`PERMIT`, set only by `ready_rule.permit` after the Ready rule passed): the node id and the
`pull_key` of exactly one pull request. A GraphQL write passes only when it names at least one id and every id it names
is permitted; a REST update only when its `pull_key` is permitted; a REST create only under the release permit below.

**The release pull requests** (`release_permit`, `release_create`): the CI controller opens the release pull requests
of a repository's release rules (its configured `releases`, e.g. `develop` -> `staging`, `staging` -> `main`;
16-ci-runners.md section 18.2) as GitHub opens them, not as drafts: they get no review comments by the repositories'
rules and keep their own rules (ADR-1153), their checks are the push runs of their head, and a person merges them.
`release_permit` gives a sealed `ReleasePermit` only for a pair the repository's release rules name, from a branch of
the repository itself (`ci.repos.Repository.release`, the pairs `Controller._releases` opens), and `release_create`
takes only such a permit; it names exactly the repository, head and base of that one REST create (`release_key`), for
the block only. `AppGitHub.open_release` is the one caller (a test keeps it so).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

READY = "markpullrequestreadyforreview"
"""The GraphQL mutation that marks a pull request ready, case-folded (`names_ready`)."""
CREATE = "createpullrequest"
"""The GraphQL mutation that opens a pull request, case-folded (`names_create`)."""
CREATE_CALL_RE = re.compile(r"(?<![\w$])createpullrequest\(")
"""A call of the mutation in a query without literals and whitespace, case-folded (not its input type's name)."""
DRAFT_FIELD_RE = re.compile(r"(?<![\w$])draft:")
"""The field `draft` of an input in a query without whitespace, case-folded (not a variable `$draft:` or `isdraft:`)."""
DRAFT_TRUE_RE = re.compile(r"(?<![\w$])draft:true(?![\w])")
DRAFT_VAR_RE = re.compile(r"(?<![\w$])draft:\$([a-z_][a-z0-9_]*)")
"""`draft` given as a scalar variable, in a query without whitespace and case-folded (`drafted`)."""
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


def names_create(text: str) -> bool:
    """Whether `text` names the mutation `createPullRequest`, in any case and with any whitespace inside."""
    return CREATE in _SPACE.sub("", text).casefold()


def _bare(query: str) -> str:
    """A GraphQL query without its string literals and whitespace, case-folded: its names and fields only."""
    return _SPACE.sub("", LITERAL_RE.sub('""', query)).casefold()


def _drafts(value: object) -> Iterator[object]:
    """The value of every key `draft` (any case) inside the objects of a variable's value, at any depth."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).casefold() == "draft":
                yield item
            yield from _drafts(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _drafts(item)


def drafted(query: str, variables: object) -> bool:
    """Whether every `createPullRequest` of a GraphQL query asks for a draft (module docstring, "The shapes"): no
    `draft` other than `true`, and at least as many `draft: true` as the query names the mutation - inline (string
    literals left out), as a scalar variable `draft: $name` whose value is `true`, or as a key `draft` inside an input
    object given in `variables`. Anything else is no draft (fail closed)."""
    bare = _bare(query)
    wanted = len(CREATE_CALL_RE.findall(bare))
    top = {str(key).casefold(): item for key, item in variables.items()} if isinstance(variables, Mapping) else {}
    names = DRAFT_VAR_RE.findall(bare)
    inline = len(DRAFT_TRUE_RE.findall(bare))
    if len(DRAFT_FIELD_RE.findall(bare)) != inline + len(names) or any(top.get(name) is not True for name in names):
        return False
    nested = [item for value in top.values() for item in _drafts(value)]
    if any(item is not True for item in nested):
        return False
    return inline + len(names) + len(nested) >= wanted


def _graphql(body: object) -> Shape | None:
    """The GraphQL shapes (module docstring); a list is a batch of operations, and a batch that holds a create of a
    pull request that is no draft is such a create."""
    if isinstance(body, list):
        found = [item for item in (_graphql(part) for part in body) if item is not None]
        if any(item.kind == "create" for item in found):
            return Shape("create", frozenset())
        return Shape("graphql", frozenset[str]().union(*(item.ids for item in found))) if found else None
    query = body.get("query") if isinstance(body, Mapping) else None
    if not isinstance(body, Mapping) or not isinstance(query, str):
        return None
    if CREATE_CALL_RE.search(_bare(query)) and not drafted(query, body.get("variables")):
        return Shape("create", frozenset())  # never permitted: the release permit covers only its REST create
    if not names_ready(query):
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


_RELEASE_SEAL = object()


@dataclass(frozen=True)
class ReleasePermit:
    """What `release_permit` returns for a release rule of the repository (`release_create`)."""

    repo: str
    head: str
    base: str
    seal: object = field(default=None, repr=False, compare=False)


def release_permit(repository: Any, head: str, base: str) -> ReleasePermit:
    """The permit of the release pull request `head` -> `base` of the CI controller's configured repository
    (`ci.repos.Repository`; module docstring, "The release pull requests"): only for a pair its release rules name
    (`Repository.release`, the pairs `Controller._releases` opens), with `head` a branch of the repository itself (no
    `owner:branch` of a fork); `ValueError` for any other."""
    own = isinstance(head, str) and isinstance(base, str) and ":" not in head
    if not own or not repository.release(head, base, True):
        raise ValueError("a release permit is only for a release rule of the repository's own branches")
    return ReleasePermit(str(repository.repo), head, base, _RELEASE_SEAL)


@contextmanager
def release_create(found: ReleasePermit) -> Iterator[None]:
    """Let the GitHub client open exactly the release pull request of `found` as GitHub opens it, in the block (module
    docstring, "The release pull requests"); `ValueError` for a permit `release_permit` did not return."""
    if not isinstance(found, ReleasePermit) or found.seal is not _RELEASE_SEAL:
        raise ValueError("a release permit comes only from ready_shapes.release_permit")
    token = PERMIT.set(frozenset({release_key(found.repo, found.head, found.base)}))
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
    named = any(names_create(text) for text in (texts if texts is not None else [body, path]))
    if named and not _creates_in(parsed):
        return MESSAGE  # `createPullRequest` outside the body's own queries (the URL, a nested text): fail closed
    return MESSAGE if shape(method, path, parsed) is not None else None


def _creates_in(parsed: object) -> bool:
    """Whether the JSON body's own GraphQL queries (`query`, also of a batch) name `createPullRequest`, where `drafted`
    judges them."""
    parts = parsed if isinstance(parsed, list) else [parsed]
    return any(isinstance(part, Mapping) and names_create(str(part.get("query", ""))) for part in parts)
