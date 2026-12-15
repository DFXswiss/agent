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
  (`names_ready`: a substring of the raw query with its comments and strings, in any case and with any whitespace
  inside, also under an alias or beside other mutations). Its `ids` are every text of its `variables` (at any depth)
  and every string literal of the query: the pull requests it may name; text a comment adds only adds ids, which the
  permit then does not cover. A body that is a list (a batch of operations) counts when one of its operations does.
- GraphQL create: a write whose `query` text contains `createPullRequest` anywhere (`names_create`: the same
  substring test, so also in a comment, a string or the input type's name). The platform opens pull requests over REST
  only, so such a write is refused whether or not it asks for a draft, and never permitted, also not by the release
  permit: a GraphQL query's comments and strings defeat any reading of its `draft` fields short of a parser.
- REST create: any write to the list of pull requests (`/repos/{o}/{r}/pulls`, `/repositories/{id}/pulls`) whose
  body does not ask for `draft: true` (GitHub opens a pull request without `draft` as ready). A new pull request of a
  task is never permitted (its head carries no review comment yet); the id of `/repos/{o}/{r}/pulls` is `release_key`
  of its head and base, for the one exception below, and any other path is its own id, which no permit names.
- REST update: any other write to a path of pull requests whose body names `draft` with anything but `true`; the id
  of `/repos/{o}/{r}/pulls/{n}` is `<owner>/<name>#<n>` in lower case (`pull_key`), any other path is its own id (the
  form by the repository's ID, a subresource), which no permit names.

**The paths** (`pull_paths`), as `label_names` reads a label path, since GitHub accepts more spellings than a list of
routes keeps up with (`/repositories/{id}` - also where it redirects a renamed repository -, API prefixes, escaped
slashes, dot segments): a path of pull requests is one that names `pulls` in any case in any reading - the path as sent
and every decoding of its percent escapes - without its query and fragment, each reading normalised (repeated slashes,
dot segments, a trailing slash). A path still escaped after `label_names.DECODE_ROUNDS` counts as a create (fail
closed). The routes (`ROUTE_RE`) are matched at the end of a reading, so an API prefix (`/api/v3` of a GitHub
Enterprise server) is matched too.

**The query string** (`query_refusal`): of every write, in every reading of its percent escapes and as its keys and
values (split on `&` and `;`, as `label_names` reads a query): a text that names either mutation refuses, and on a path
of pull requests so does a key `draft` with anything but `true`; a query still escaped after the decoding rounds refuses
(fail closed). The GitHub client judges the query of its path or URL and its `params`, `web.request` the query of its
URL, with this one function.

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
import posixpath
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
WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
PULLS_WORD_RE = re.compile(r"pulls", re.IGNORECASE)
"""A path that names `pulls` in any case, in any reading (`pull_paths`): a path of pull requests."""
COLLECTION_RE = re.compile(r"/pulls$", re.IGNORECASE)
"""A normalised path of the list of pull requests (a write there opens one): `/repos/{o}/{r}/pulls`,
`/repositories/{id}/pulls`, with any prefix."""
ROUTE_RE = re.compile(r"/(?:repos/([^/]+)/([^/]+)|repositories/([0-9]+))/pulls(?:/([0-9]+))?$", re.IGNORECASE)
"""The routes of a repository's pull requests by its name or by its ID, at the end of a normalised path: the list
(no number) or one pull request (`{n}`)."""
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
    """Whether `text` names `createPullRequest` anywhere - in any case, with any whitespace inside, also in a comment, a
    string or a type name (`CreatePullRequestInput`): over-refusing is the point (module docstring, "The shapes")."""
    return CREATE in _SPACE.sub("", text).casefold()


def _graphql(body: object) -> Shape | None:
    """The GraphQL shapes (module docstring), judged on the raw query text with its comments and strings; a list is a
    batch of operations, and a batch that holds a create is a create."""
    if isinstance(body, list):
        found = [item for item in (_graphql(part) for part in body) if item is not None]
        if any(item.kind == "create" for item in found):
            return Shape("create", frozenset())
        return Shape("graphql", frozenset[str]().union(*(item.ids for item in found))) if found else None
    query = body.get("query") if isinstance(body, Mapping) else None
    if not isinstance(body, Mapping) or not isinstance(query, str):
        return None
    if names_create(query):
        return Shape("create", frozenset())  # never permitted: the platform opens pull requests over REST only
    if not names_ready(query):
        return None
    return Shape("graphql", frozenset({*_strings(body.get("variables")), *LITERAL_RE.findall(query)}))


def pull_paths(path: str) -> tuple[list[str], bool]:
    """Every reading of `path` that names `pulls` (module docstring, "The paths"), each normalised
    (`posixpath.normpath`: repeated slashes, dot segments and a trailing slash removed), and whether escapes are left
    after `label_names.DECODE_ROUNDS` (such a path counts as a create, fail closed)."""
    from agent_runner.github.label_names import readings  # noqa: PLC0415 - the client imports this module early

    found, escaped = readings(path.partition("?")[0].partition("#")[0])
    named = [posixpath.normpath(reading) for reading in found if PULLS_WORD_RE.search(reading)]
    return named, escaped


def _rest(method: str, path: str, body: object) -> Shape | None:
    """The REST shapes of a create and an update (module docstring, "The shapes" and "The paths")."""
    named, escaped = pull_paths(path)
    if not named and not escaped:
        return None
    fields = body if isinstance(body, Mapping) else {}
    routes = [ROUTE_RE.search(reading) for reading in named]
    if escaped or any(COLLECTION_RE.search(reading) for reading in named):
        if fields.get("draft") is True:
            return None
        keys = {_create_key(reading, route, fields) for reading, route in zip(named, routes, strict=True)}
        return Shape("create", frozenset(keys | ({"create:escaped"} if escaped else set())))
    if "draft" not in fields or fields["draft"] is True:
        return None
    ids = {_update_key(reading, route) for reading, route in zip(named, routes, strict=True)}
    return Shape("update", frozenset(ids))


def _create_key(reading: str, route: re.Match[str] | None, fields: Mapping[str, Any]) -> str:
    """The id of a create by one reading of its path: `release_key` for `/repos/{o}/{r}/pulls` with a head and a base,
    else the reading itself, which no permit names (fail closed): only the plain path of a release rule's own create can
    pass, under its release permit."""
    head, base = fields.get("head"), fields.get("base")
    named = route is not None and bool(route.group(1)) and route.group(4) is None
    if route is not None and named and isinstance(head, str) and isinstance(base, str):
        return release_key(f"{route.group(1)}/{route.group(2)}", head, base)
    return f"create:{reading}"


def _update_key(reading: str, route: re.Match[str] | None) -> str:
    """The id of an update by one reading of its path: `pull_key` for `/repos/{o}/{r}/pulls/{n}`, else the reading
    itself, which no permit names (fail closed)."""
    if route is not None and route.group(1) and route.group(4) is not None:
        return pull_key(f"{route.group(1)}/{route.group(2)}", int(route.group(4)))
    return f"update:{reading}"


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


def query_refusal(method: str, path: str, query: str) -> str | None:
    """`MESSAGE` for a write whose query string (module docstring, "The query string") names either mutation, or, on a
    path of pull requests, sends `draft` with anything but `true`; also for a query still escaped after
    `label_names.DECODE_ROUNDS` (fail closed). The one check of the GitHub client (`client.outgoing`: the query of its
    path or URL and its `params`) and of `web.request` (`web_refusal`), so the two cannot drift."""
    from agent_runner.github.label_names import params, readings  # noqa: PLC0415 - the client imports this module early

    if method.upper() not in WRITES or not query:
        return None
    found, escaped = readings(query)
    if escaped:
        return MESSAGE
    pairs = [pair for reading in found for pair in params(reading)]
    texts = [*found, *(text for pair in pairs for text in pair)]
    if any(names_ready(text) or names_create(text) for text in texts):
        return MESSAGE
    named, path_escaped = pull_paths(path)
    drafts = [value for key, value in pairs if key.strip().casefold() == "draft"]
    if (named or path_escaped) and any(value.strip().casefold() != "true" for value in drafts):
        return MESSAGE
    return None


def web_refusal(method: str, path: str, body: str, texts: list[str] | None, query: str = "") -> str | None:
    """`MESSAGE` for a `web.request` of a shape (never permitted: a request with a vault item does not pass the Ready
    rule): `path` the decoded path of its URL, `body` its text, `texts` every decoded text of its body and query
    (`review_once.web_texts`; None when they do not decode to the end, then the raw body is judged)."""
    if method.upper() not in WRITES:
        return None
    every = [*(texts or []), body, path]  # the raw texts too, also when the decoded ones read
    if any(names_ready(text) or names_create(text) for text in every):
        return MESSAGE
    if query_refusal(method, path, query) is not None:
        return MESSAGE
    try:
        parsed: Any = json.loads(body) if body.strip() else {}
    except ValueError:
        parsed = None
    named, escaped = pull_paths(path)
    if (named or escaped) and not isinstance(parsed, Mapping):
        return MESSAGE  # a path of pull requests with a body that is no JSON object: fail closed
    return MESSAGE if shape(method, path, parsed) is not None else None
