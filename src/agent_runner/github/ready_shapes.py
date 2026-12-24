"""The requests that take a pull request out of draft, and the permit that lets one through (ADR-1298): pure functions,
no GitHub.

The owner's order of 2026-12-15 after DFXswiss/agent#1290: "sicherstellen, dass sowas nie wieder passiert". No path of
a runner marks a pull request ready on its own: the hub decides Ready and writes it (WP-29b of ADR-1932), and only
outside the core repositories does it answer the session's device to write the Ready it decided ("The Ready of the
session's device"). Three places use this module:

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
- GraphQL create: a write whose `query` text contains `createPullRequest` or `revertPullRequest` (which opens a pull
  request reverting a merged one, as GitHub opens it, not as a draft) anywhere (`names_create`: the same substring
  test, so also in a comment, a string or the input type's name). The platform opens pull requests over REST only, so
  such a write is refused whether or not it asks for a draft, and never permitted, also not by the release permit.

**The allowlist of mutations** (`mutation_refusal`, `ALLOWED_MUTATIONS`): a deny list of names misses the next
mutation that opens or readies a pull request, so the client sends a GraphQL mutation only when every top-level field
of every mutation of its document is one the runner itself sends (`convertPullRequestToDraft`; and
`markPullRequestReadyForReview` only inside `device_ready`, below), read by a lexer and parser of the GraphQL
specification (`graphql_fields.mutation_fields`: comments and strings are no fields, an alias is read through). A
document it cannot classify (a fragment spread at the top of a mutation, a text that does not lex, anything out of form)
is refused. It judges only writes to a GraphQL endpoint (`graphql_path`: a path whose last segment in any decoded
reading is `graphql`, `/graphql` or `/api/graphql`, on any host; a body whose queries do not read is refused there),
which is where `graphql` and `graphql_read` post; a query of `graphql_read` only when its text contains the word
`mutation`. A REST body that merely contains the word goes out. A `web.request` to a GitHub GraphQL endpoint
(`github_graphql`: `api.github.com` with the path `/graphql`, or any host with the path `/api/graphql` of a GitHub
Enterprise server, in any decoded reading; a path still escaped after the decoding rounds counts, fail closed) is
refused when its texts or its body cannot be read to the end (escapes left, a key twice, JSON too deep or no JSON),
when any query text of its parsed body names a mutation off `WEB_MUTATIONS` or cannot be classified - every query
text is parsed, whatever its raw text names, so a keyword in JSON escapes is read too -, or when one of its texts
names the word `mutation` outside its body's query texts (`web_mutation`); the GraphQL API of another service
(Linear's `/graphql`) is no such endpoint, so its mutations go out. The three names of the shapes above are refused
in any text on any host and path either way, also in the decoded strings and keys of a parsed body (`web_body`, so
JSON escapes cannot hide them); on any GraphQL path of any host (`graphql_path`, such as `<api>/graphql` of a
configured API) a body that does not parse as strict JSON or whose texts do not read to the end is refused, and on any
path a body nested too deep (fail closed).
- REST create: any write to the list of pull requests (`/repos/{o}/{r}/pulls`, `/repositories/{id}/pulls`) whose
  body does not ask for `draft: true` (GitHub opens a pull request without `draft` as ready). A new pull request of a
  task is never permitted (its head carries no review comment yet); the id of `/repos/{o}/{r}/pulls` is `release_key`
  of its head and base, for the one exception below, and any other path is its own id, which no permit names.
- REST update: any write to one pull request (`/repos/{o}/{r}/pulls/{n}`, `/repositories/{id}/pulls/{n}`) whose body
  names `draft` with anything but `true`; the id of `/repos/{o}/{r}/pulls/{n}` is `<owner>/<name>#<n>` in lower case
  (`pull_key`), the form by the repository's ID is its own id, which no permit names.

**The paths** (`pull_routes`): every reading of the path - as sent and every decoding of its percent escapes, as
`label_names` reads a label path -, without its query and fragment, normalised (repeated slashes, dot segments, a
trailing slash), is matched as a whole against the routes of pull requests (`ROUTE_RE`): `/repos/{o}/{r}/pulls[/{n}]`
and `/repositories/{id}/pulls[/{n}]` (where GitHub also redirects a renamed repository), in any case, with the API
prefix `/api/v3` of a GitHub Enterprise server or none. Any other path - a branch, a file, a label or a subresource
that only ends in `pulls` - is no path of pull requests. A path still escaped after `label_names.DECODE_ROUNDS` counts
as a create (fail closed).

**The query string** (`query_refusal`): of every write, in every reading of its percent escapes and as its keys and
values (split on `&` and `;`, as `label_names` reads a query): a text that names either mutation refuses, and on a path
of pull requests so does a key `draft` with anything but `true`; a query still escaped after the decoding rounds refuses
(fail closed). The GitHub client judges the query of its path or URL and its `params`, `web.request` the query of its
URL, with this one function.

**The permit** (`PERMIT`): since WP-29b of ADR-1932 no runner writes Ready - the hub decides it and its own writer
marks a pull request ready (`agent_hub.operations.readying`, `agent_hub.prflow.ready`) -, so nothing sets a permit for a
GraphQL Ready or a REST update any more, and both are always refused: this module is only the backstop that no path of
a runner writes Ready. A GraphQL write would pass only when it names at least one id and every id it names is
permitted; a REST update only when its `pull_key` is permitted; a REST create only under the release permit below. The
one exception of a Ready follows.

**The Ready of the session's device** (`device_permit`, `device_ready`): outside the core repositories the hub keeps no
writer of the organization's App, so when it accepts a Ready there from its records it answers the session's device to
write it at exactly one head (`{accepted: true, writer: "device", head_sha}`, `ready_target.parse_device`,
docs/platform/pull-request-records.md). `device_permit` gives a sealed `DevicePermit` only from the operation's
`checked` that keeps that answer (`ready_target.carried_out`), for the pull request's node id; `device_ready` then
lets exactly `markPullRequestReadyForReview` of that node id through in its block (`DEVICE_MUTATIONS`, `PERMIT`), and
nothing else of the rules above. `pull_update.write_ready` is the one caller (a test keeps it so).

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
REVERT = "revertpullrequest"
"""The GraphQL mutation that opens a pull request reverting a merged one - as GitHub opens it, not as a draft -,
case-folded (`names_create`)."""
OPENING = (CREATE, REVERT)
ALLOWED_MUTATIONS = frozenset({"convertPullRequestToDraft"})
"""The GraphQL mutations the runner itself sends (module docstring, "The allowlist of mutations"): `TO_DRAFT`
(`pull_update.py`). `markPullRequestReadyForReview` is no longer one: since WP-29b of ADR-1932 only the hub writes
Ready (`agent_hub.prflow.ready`)."""
DEVICE_MUTATIONS = frozenset({"markPullRequestReadyForReview"})
"""The mutation the runner sends only inside `device_ready` (module docstring, "The Ready of the session's device"):
the one Ready the hub accepted for this device outside the core repositories (`pull_update.write_ready`)."""
WEB_MUTATIONS = ALLOWED_MUTATIONS
"""The mutations a `web.request` to a GitHub GraphQL endpoint (`github_graphql`) may name: never one that leaves
draft."""
GITHUB_GRAPHQL_HOST = "api.github.com"
"""The host of GitHub's own GraphQL endpoint `/graphql` (`github_graphql`)."""
GITHUB_GRAPHQL_PATHS = ("/graphql", "/api/graphql")
"""GitHub's GraphQL path on `GITHUB_GRAPHQL_HOST`, and a GitHub Enterprise server's on any host (`github_graphql`)."""
_MUTATION_WORD = "mutation"
WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ROUTE_RE = re.compile(
    r"(?:/api/v3)?/(?:repos/([^/]+)/([^/]+)|repositories/([0-9]+))/pulls(?:/([0-9]+))?", re.IGNORECASE
)
"""The routes of a repository's pull requests by its name or by its ID, matched as a whole normalised path (`fullmatch`,
`pull_routes`), with the API prefix of a GitHub Enterprise server (`/api/v3`) or none: the list (no number, a write
there opens one) or one pull request (`{n}`)."""
LITERAL_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
"""A string literal of a GraphQL query (a node id given inline instead of in `variables`)."""
_SPACE = re.compile(r"\s+")
PERMIT: ContextVar[frozenset[str]] = ContextVar("github_ready_permit", default=frozenset())
"""The pull requests the running block may take out of draft (module docstring, "The permit")."""
DEVICE_READY: ContextVar[bool] = ContextVar("github_device_ready", default=False)
"""The running block is `device_ready`: `mutation_refusal` lets `DEVICE_MUTATIONS` through, for the node id of its
permit only (`refusal`)."""
MESSAGE = (
    "ready_rule=ready_not_permitted: A runner never takes a pull request out of draft: the hub decides Ready from a"
    " valid Review 1 and a clean Review 2 comment of exactly its current head and marks it ready itself"
    " (github.update_pull_request with draft false asks it); this request was not sent (ADR-1298, ADR-1932)."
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
    """Whether `text` names a mutation that opens a pull request (`createPullRequest`, `revertPullRequest`) anywhere -
    in any case, with any whitespace inside, also in a comment, a string or a type name (`CreatePullRequestInput`):
    over-refusing is the point (module docstring, "The shapes")."""
    folded = _SPACE.sub("", text).casefold()
    return any(name in folded for name in OPENING)


def queries(body: object) -> list[str] | None:
    """The GraphQL query texts of a JSON body: its `query` (none without one), of each operation of a batch (a list);
    None for a body whose queries do not read (a `query` that is no text, a batch item that is no object, a body of
    another type)."""
    if body is None:
        return []
    if isinstance(body, list):
        found: list[str] = []
        for item in body:
            more = queries(item) if isinstance(item, Mapping) else None
            if more is None:
                return None
            found.extend(more)
        return found
    if not isinstance(body, Mapping):
        return None
    query = body.get("query")
    if query is None:
        return []
    return [query] if isinstance(query, str) else None


def graphql_path(path: str) -> bool:
    """Whether a path is a GraphQL endpoint: a reading of its percent escapes, without query and fragment and
    normalised as `pull_routes` normalises, whose last segment is `graphql` in any case (`/graphql`, `/api/graphql` of a
    GitHub Enterprise server, behind any prefix as `client.graphql_url` builds it); or a path still escaped after the
    decoding rounds (fail closed)."""
    from agent_runner.github.label_names import readings  # noqa: PLC0415 - the client imports this module early

    found, escaped = readings(path.partition("?")[0].partition("#")[0])
    ends = (posixpath.normpath("/" + reading).rsplit("/", 1)[-1].casefold() == "graphql" for reading in found)
    return escaped or any(ends)


def github_graphql(host: str, path: str) -> bool:
    """Whether a `web.request` goes to a GitHub GraphQL endpoint (module docstring, "The allowlist of mutations"):
    `GITHUB_GRAPHQL_HOST` with the path `/graphql`, or any host with the path `/api/graphql` (a GitHub Enterprise
    server), in any case and in any reading of its percent escapes, without query and fragment, normalised as
    `pull_routes` normalises; or a path still escaped after the decoding rounds (fail closed)."""
    from agent_runner.github.label_names import readings  # noqa: PLC0415 - the client imports this module early

    found, escaped = readings(path.partition("?")[0].partition("#")[0])
    normal = {("/" + posixpath.normpath(reading).lstrip("/")).casefold() for reading in found}
    github = host.casefold().rstrip(".") == GITHUB_GRAPHQL_HOST
    return escaped or GITHUB_GRAPHQL_PATHS[1] in normal or (github and GITHUB_GRAPHQL_PATHS[0] in normal)


def unallowed(text: str, allowed: frozenset[str]) -> bool:
    """Whether a GraphQL document names a mutation field off `allowed`, or cannot be classified
    (`graphql_fields.mutation_fields` None: fail closed)."""
    from agent_runner.github.graphql_fields import mutation_fields  # noqa: PLC0415 - kept lazy as `label_names`

    fields = mutation_fields(text)
    return fields is None or any(name not in allowed for name in fields)


def mutation_refusal(method: str, path: str, body: object, *, reads: bool = False) -> str | None:
    """`MESSAGE` for a GraphQL write that names a mutation off the allowlist (module docstring, "The allowlist of
    mutations"): a write to a GraphQL path - every query text of its body is classified, a body whose queries do not
    read is refused; a write to any other path is not judged here. A query of `graphql_read` (`reads`) is classified
    only when its text contains the word `mutation`."""
    if method.upper() not in WRITES or not graphql_path(path):
        return None
    found = queries(body)
    if found is None:
        return MESSAGE
    allowed = ALLOWED_MUTATIONS | DEVICE_MUTATIONS if DEVICE_READY.get() and not reads else ALLOWED_MUTATIONS
    for text in found:
        if (not reads or _MUTATION_WORD in text.casefold()) and unallowed(text, allowed):
            return MESSAGE
    return None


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


def pull_routes(path: str) -> tuple[list[re.Match[str]], bool]:
    """The readings of `path` that are a route of pull requests (module docstring, "The paths"): every reading of its
    percent escapes, without query and fragment, normalised (`posixpath.normpath`: repeated slashes, dot segments and
    a trailing slash removed), matched as a whole by `ROUTE_RE`; and whether escapes are left after
    `label_names.DECODE_ROUNDS` (such a path counts as a create, fail closed)."""
    from agent_runner.github.label_names import readings  # noqa: PLC0415 - the client imports this module early

    found, escaped = readings(path.partition("?")[0].partition("#")[0])
    normal = ("/" + posixpath.normpath(reading).lstrip("/") for reading in found)
    return [route for route in (ROUTE_RE.fullmatch(reading) for reading in normal) if route is not None], escaped


def _rest(method: str, path: str, body: object) -> Shape | None:
    """The REST shapes of a create and an update (module docstring, "The shapes" and "The paths")."""
    routes, escaped = pull_routes(path)
    if not routes and not escaped:
        return None
    fields = body if isinstance(body, Mapping) else {}
    if escaped or any(route.group(4) is None for route in routes):
        if fields.get("draft") is True:
            return None
        keys = {_create_key(route, fields) for route in routes if route.group(4) is None}
        return Shape("create", frozenset(keys | ({"create:escaped"} if escaped else set())))
    if "draft" not in fields or fields["draft"] is True:
        return None
    return Shape("update", frozenset(_update_key(route) for route in routes))


def _create_key(route: re.Match[str], fields: Mapping[str, Any]) -> str:
    """The id of a create by one reading of its path: `release_key` for `/repos/{o}/{r}/pulls` with a head and a base,
    else the reading itself, which no permit names (fail closed): only the plain path of a release rule's own create can
    pass, under its release permit."""
    head, base = fields.get("head"), fields.get("base")
    if route.group(1) and isinstance(head, str) and isinstance(base, str):
        return release_key(f"{route.group(1)}/{route.group(2)}", head, base)
    return f"create:{route.group(0)}"


def _update_key(route: re.Match[str]) -> str:
    """The id of an update by one reading of its path: `pull_key` for `/repos/{o}/{r}/pulls/{n}`, else the reading
    itself (the route by the repository's ID), which no permit names (fail closed)."""
    if route.group(1):
        return pull_key(f"{route.group(1)}/{route.group(2)}", int(route.group(4)))
    return f"update:{route.group(0)}"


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


_DEVICE_SEAL = object()


@dataclass(frozen=True)
class DevicePermit:
    """What `device_permit` returns for a Ready the hub accepted for this device (`device_ready`)."""

    node_id: str
    head_sha: str
    seal: object = field(default=None, repr=False, compare=False)


def device_permit(checked: Mapping[str, Any] | None, node_id: str) -> DevicePermit:
    """The permit of the one Ready the hub accepted for the session's device outside the core repositories (module
    docstring, "The Ready of the session's device"): only from the operation's `checked` that keeps the hub's answer
    with the writer `device` and the head (`ready_target.carried_out`), for the pull request's node id; `ValueError`
    for any other."""
    from agent_runner.github import ready_target  # noqa: PLC0415 - the client imports this module early

    head = ready_target.carried_out(checked)
    if head is None or not isinstance(node_id, str) or not node_id:
        raise ValueError("a device permit is only for a Ready the hub accepted for this device")
    return DevicePermit(node_id, head, _DEVICE_SEAL)


@contextmanager
def device_ready(found: DevicePermit) -> Iterator[None]:
    """Let the GitHub client send exactly `markPullRequestReadyForReview` of the node id of `found` in the block
    (module docstring, "The Ready of the session's device"); `ValueError` for a permit `device_permit` did not
    return."""
    if not isinstance(found, DevicePermit) or found.seal is not _DEVICE_SEAL:
        raise ValueError("a device permit comes only from ready_shapes.device_permit")
    token, allowed = PERMIT.set(frozenset({found.node_id})), DEVICE_READY.set(True)
    try:
        yield
    finally:
        DEVICE_READY.reset(allowed)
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
    routes, path_escaped = pull_routes(path)
    drafts = [value for key, value in pairs if key.strip().casefold() == "draft"]
    if (routes or path_escaped) and any(value.strip().casefold() != "true" for value in drafts):
        return MESSAGE
    return None


def web_mutation(body: str, texts: list[str] | None, every: list[str]) -> bool:
    """Whether a `web.request` to a GitHub GraphQL endpoint may send a mutation off `WEB_MUTATIONS` (module docstring,
    "The allowlist of mutations"), fail closed: its decoded texts do not read to the end (`texts` None:
    `review_once.web_texts`, escapes left, JSON too deep or with a key twice); its body does not parse as strict JSON
    (`label_names.load`: a key twice, no JSON) or nests deeper than `label_names.MAX_DEPTH`; its queries do not read
    (`queries`); any query text of the parsed body - whatever the raw text names, so a keyword in JSON escapes is read
    too - names a mutation field off the allowlist or cannot be classified (`graphql_fields.mutation_fields`); or one of
    its texts (`every`: the decoded ones, the query string's, the raw body and path) names the word `mutation` and is
    neither a query text of the body nor the body itself. A query text the parser reads as queries only passes."""
    from agent_runner.github.label_names import load, too_deep  # noqa: PLC0415 - the client imports this module early

    if texts is None:
        return True
    try:
        parsed: object = load(body) if body.strip() else {}
    except (ValueError, RecursionError):
        return True  # no JSON, a key twice, an integer too long or nested too deep to parse
    if too_deep(parsed):
        return True
    found = queries(parsed)
    if found is None or any(unallowed(text, WEB_MUTATIONS) for text in found):
        return True
    return any(_MUTATION_WORD in text.casefold() and text not in {*found, body} for text in every)


def body_strings(value: object) -> Iterator[str]:
    """Every key and every string of a parsed JSON body at any depth, decoded (walked without recursion)."""
    stack: list[object] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, Mapping):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list | tuple):
            stack.extend(item)


def web_body(path: str, body: str, texts: list[str] | None) -> tuple[bool, object]:
    """(refused, the parsed body or None) of the body of a `web.request` (module docstring, "The allowlist of
    mutations"), fail closed: refused when it nests too deep to parse or deeper than `label_names.MAX_DEPTH`; on any
    GraphQL path (`graphql_path`, any host) when it does not parse as strict JSON (`label_names.load`: no JSON, a key
    twice, an integer too long) or its decoded texts do not read to the end (`texts` None); and on any path when a
    decoded string or key of the parsed body names a mutation of the shapes (`names_ready`, `names_create`), so JSON
    escapes cannot hide one. A body of another path that does not parse is None and judged as before."""
    from agent_runner.github.label_names import load, too_deep  # noqa: PLC0415 - the client imports this module early

    try:
        parsed: object = load(body) if body.strip() else {}
    except RecursionError:
        return True, None  # nested too deep to parse
    except ValueError:
        parsed = None
    if parsed is not None and too_deep(parsed):
        return True, parsed
    if graphql_path(path) and (parsed is None or texts is None):
        return True, parsed
    named = parsed is not None and any(names_ready(text) or names_create(text) for text in body_strings(parsed))
    return named, parsed


def web_refusal(
    method: str, path: str, body: str, texts: list[str] | None, query: str = "", *, host: str = ""
) -> str | None:
    """`MESSAGE` for a `web.request` of a shape (never permitted: a request with a vault item does not pass the Ready
    rule): `path` the decoded path of its URL, `body` its text, `texts` every decoded text of its body and query
    (`review_once.web_texts`; None when they do not decode to the end, then the raw body is judged), `host` the host of
    its URL. A body that cannot be read to the end is refused on any GraphQL path, a too deep one and one whose decoded
    strings name a mutation of the shapes on any path (`web_body`); on a GitHub GraphQL endpoint (`github_graphql`) a
    mutation off `WEB_MUTATIONS` is refused too (`web_mutation`); on any other host and path only the names of the
    shapes are."""
    if method.upper() not in WRITES:
        return None
    every = [*(texts or []), body, path]  # the raw texts too, also when the decoded ones read
    if any(names_ready(text) or names_create(text) for text in every) or query_refusal(method, path, query):
        return MESSAGE
    refused, parsed = web_body(path, body, texts)
    if refused or (github_graphql(host, path) and web_mutation(body, texts, every)):
        return MESSAGE
    routes, escaped = pull_routes(path)
    if (routes or escaped) and not isinstance(parsed, Mapping):
        return MESSAGE  # a path of pull requests with a body that is no JSON object: fail closed
    return MESSAGE if shape(method, path, parsed) is not None else None
