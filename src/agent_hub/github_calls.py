"""Every request the hub sends to GitHub, per exit, caller, resource, endpoint class and outcome (ADR-2032 package S0).

The plan of ADR-2032 (`docs/platform/github-request-inventory.md` section 1, `github-request-inventory/hub.md` section
1) names the functions through which every request of the hub leaves; before this module the hub counted none of
them. Each of those clients is an `httpx` client that `counted` attaches to right after it is built: it wraps the
client's own `send`, through which `request`, `get`, `post` and `stream` of a client go, so a request is counted where
it leaves, answered or not, whatever function of the client sent it. Nothing else of the client changes: httpx builds
its transport, the mounts of the environment's proxy settings (`HTTPS_PROXY`, `NO_PROXY`, `trust_env`), the limits,
timeouts and HTTP versions exactly as before, so the measurement never changes the route a request takes
(`tests/platform/hub/test_github_calls.py`). Every client of the hub sends with `follow_redirects=False`, so one `send`
is one request. Each answered request is also handed to the echo of package S1b (`agent_hub.github_echo`), which
keeps only writes and never touches the request; while its switch is off it takes no time and keeps nothing.

| `exit` | Exit of the plan | Client |
|---|---|---|
| `reader` | E1 | `pulls.github_app.GitHubApp._send`: the reader App's GraphQL, conditional REST and token exchange |
| `dfx_app` | E2 | `dfx_app.provider.DfxAppProvider._exchange`: every request of the App "DFX Agent" |
| `installation` | E3 | `github_access._AppHttp`: the token mint and the installed repositories of the reader App |
|  |  | and, since ADR-2032 S1a, the list of the reader App's webhook's deliveries (`AppHookDeliveries`) |
| `merge_writer` | E4 | `merging.github_writer.AppWriter`: the merge executor's reads and writes |
| `release_facts` | E5 | `release.facts.Reader._post`: the GraphQL reads of the release facts and the canary branch |

E6 (`prflow.live.GitHubWriter._call`) has no client of its own: its injected call can only be built on one of these
clients, so its requests count under the exit of the client it is built on: E2 (the shared provider's role
`coordinator`) for every binding - `prflow.full_writer` while the switch `hub_pr_live` is on, `prflow.ready_writer` for
Ready alone, `prflow.dispatch` for the workflow dispatch alone while the switch `records_decide` is on, and
`records.outside_light` for that of a pull request outside the core repositories. The ledger
of ADR-2032 S1 (`agent_hub.deliveryledger`) has no client of its own either: it lists and, since S1c, asks the
redeliveries through E2 and E3, with the caller `job deliveryledger.compare` (endpoints `GET /app/hook/deliveries`,
`POST /app/hook/deliveries/*/attempts`, `GET /app/hook/deliveries/*` and `GET /app/hook/config`). E7 to E9 (the legacy
hub's person token, the platform CLI and `pr who`) run in other processes, spend no budget of the platform (plan section
6.1) and are not counted here. `tests/platform/hub/test_github_calls_exits.py` fails on any `httpx` client of
`src/agent_hub` that is not built inside `counted` and is not one of the named clients of other services, and on any
other way to send with httpx.

The labels:

- `exit`: the table above.
- `identity`: the credential whose bucket the request spends, in the form of the executors' budget reports
  (`installation:<id>` or `app:<id>`, ADR-1914 section 2a), as the client names it on the request (the extension
  `IDENTITY`, `identified`); `none` where the client names none. This counter is the one count of the hub's GitHub
  requests: the hub's capacity view takes its counted requests per credential from it (`counted_by_budget`, job
  `github_budgets.hub_meter`) and counts none of its own (one counter per fact, owner's rule of 2026-12-22).
- `caller`: the work the request belongs to, from the statement owner of `agent_hub.http.timing` (`CURRENT`):
  `<kind> <name>` for work of the process of every kind of `timing.OWNER_KINDS` - `job <name>` for a periodic job
  (`job pulls.read`, `job merging.execute`, `job release.facts`, `job glance.stages`, ...), `signal <area>`, `thread
  <name>` and `task <name>` -, `request <METHOD> <template>` for a request of the Agent API - which never sends to
  GitHub (ADR-1191), so such a line is a defect to look at - and `none` without an owner. Work that counts its own
  requests (`SHARE`) adds its name after a dot: `job pulls.ready.changed` is a build of the facts of a merge for a pull
  request that changed (`agent_hub.automerge.buildhours`, six triggers in two jobs), `job pulls.read` every other
  request of that job.
- `resource`: the limit GitHub counts the request against (`resource_of`): `app` for a request with the App's own
  JWT (the token exchange `POST /app/installations/*/access_tokens`, `GET /app`, `GET /app/installations...`, `GET
  /repos/{r}/installation`) and for every path below `/app`, which spend the App's own limit; else `graphql` for `POST
  /graphql` and `core` for every other request with an installation token.
- `endpoint`: the method and the path with every name, number and SHA replaced (`endpoint_of`, the rule of the
  runner's `agent_runner.github.quota.endpoint_of`): a small, fixed set that never carries a name.
- `outcome`: whether GitHub counted the request against the quota, in the words of the runner's
  `agent_runner_github_requests_total` where they apply: `counted` (every answer GitHub gave but the two below, a `404`
  and any other refusal included), `not_modified` (a `304` to a conditional request, which GitHub does not count),
  `refused` (an answer of GitHub's rate limit - status `rate_limited` -, which GitHub does not deduct) and `no_answer`
  (a timeout, a cancellation, a connection that failed or any other error before an answer: whether GitHub counted it
  is not known, so it is kept apart from the others). So `outcome="counted"` alone is what the hub spent of a limit.
- `status`: the answer itself: `ok` (any `2xx` or `3xx` but `304`), `not_modified` (`304`), `unauthorized` (`401`),
  `not_found` (`404`), `rate_limited` (a `403` or `429` naming GitHub's rate limit), `refused` (any other `4xx`),
  `server_error` (`5xx`), and without an answer `timeout` (httpx's timeout, or a cancellation of the waiting call such
  as the caller's `asyncio.timeout`), `unreachable` (any other error of httpx's transport) or `failed` (any other
  exception, a `KeyboardInterrupt` or `SystemExit` included); the exception itself always goes on unchanged.

The counts live in the hub process, like `agent_hub.pulls.metrics`: cumulative since the start, no database statement,
nothing in any request path. The job `github_budgets.hub_meter` also takes them per caller, endpoint and outcome
(`told_by_caller`) and adds what came since its last pass to the hours of `hub.github_call_hour`, beside the
executors' (ADR-1914 addendum), so they outlive the process. The job `storage.textfile` writes them every minute as
`agent_hub_github_requests_total{exit,identity,caller,resource,endpoint,outcome,status}` (`lines`). A failure of the
counting never reaches the request: it is counted itself (`failures`) and the request goes on. At most `MAX_KEYS` label
sets are kept, the overflow line included: once `MAX_KEYS - 1` label sets exist, every new one counts under the one
label set whose labels are all `OVERFLOW`. The labels are bounded by themselves except `caller`, `identity` and
`endpoint`: 5 exits, 3 resources, 4 outcomes and 10 statuses, the jobs of the hub as callers, the hub's few
credentials and the endpoints of `WORDS`; `MAX_KEYS` bounds the product in any case.

GraphQL points are not counted: GitHub names a query's cost only in its body when the query asks `rateLimit { cost }`,
which the reader's queries do not ask yet; the count of `POST /graphql` per caller is the measured figure until package
S7 changes those queries (ADR-2032 plan, section 11, F4).
"""

from __future__ import annotations

import asyncio
import functools
import re
import threading
from collections.abc import Awaitable, Mapping
from contextvars import ContextVar
from typing import Any

import httpx

from agent_hub import github_echo
from agent_hub.http import timing

NAME = "agent_hub_github_requests_total"
FAILURES_NAME = "agent_hub_github_request_count_failures_total"
READER, DFX_APP, INSTALLATION, MERGE_WRITER, RELEASE_FACTS = (
    "reader",
    "dfx_app",
    "installation",
    "merge_writer",
    "release_facts",
)
EXITS = (READER, DFX_APP, INSTALLATION, MERGE_WRITER, RELEASE_FACTS)
"""The counted exits of the hub (module docstring)."""
CORE, GRAPHQL, APP = "core", "graphql", "app"
RESOURCES = (CORE, GRAPHQL, APP)
"""The limit a request is counted against (module docstring, `resource`)."""
COUNTED, NOT_MODIFIED, REFUSED, NO_ANSWER = "counted", "not_modified", "refused", "no_answer"
OUTCOMES = (COUNTED, NOT_MODIFIED, REFUSED, NO_ANSWER)
"""Whether GitHub counted a request against the quota (module docstring)."""
NO_ANSWER_STATUSES = ("timeout", "unreachable", "failed")
STATUSES = (
    "ok",
    "not_modified",
    "unauthorized",
    "not_found",
    "rate_limited",
    "refused",
    "server_error",
    *NO_ANSWER_STATUSES,
)
MAX_KEYS = 5000
"""Label sets kept at most, the overflow line included (module docstring)."""
OVERFLOW = "(overflow)"
OVERFLOW_KEY = (OVERFLOW,) * 7
"""The one label set every new label set counts under once `MAX_KEYS - 1` exist."""
NO_CALLER = "none"
NO_IDENTITY = "none"
IDENTITY = "agent_hub.github_identity"
"""The request extension in which a client names the credential a request spends (`identified`, module docstring)."""
_IDENTITY_RE = re.compile(r"^(?:installation|app):[1-9][0-9]{0,19}$")
WORDS = frozenset(
    {
        "access_tokens",
        "actions",
        "activity",
        "annotations",
        "app",
        "approve",
        "attempts",
        "blobs",
        "branches",
        "cancel",
        "check-runs",
        "check-suites",
        "collaborators",
        "comments",
        "commits",
        "compare",
        "config",
        "contents",
        "deliveries",
        "dispatches",
        "events",
        "files",
        "git",
        "graphql",
        "heads",
        "hook",
        "installation",
        "installations",
        "issues",
        "jobs",
        "labels",
        "merge",
        "merges",
        "permission",
        "permissions",
        "protection",
        "pulls",
        "ref",
        "refs",
        "repos",
        "repositories",
        "rerun",
        "rerun-failed-jobs",
        "reviews",
        "rules",
        "rulesets",
        "runs",
        "status",
        "statuses",
        "tarball",
        "timeline",
        "trees",
        "update-branch",
        "user",
        "workflows",
    }
)
"""Path segments the endpoint keeps; every other segment is a name, number or SHA (`*`)."""
_REPO_RE = re.compile(r"^/repos/[^/]+/[^/]+")
_ENTERPRISE_PREFIX = "/api/v3"
_JWT_PREFIX = "eyJ"
"""How the App's JWT begins (the base64url of `{"`); an installation token begins `ghs_`."""
_LABEL_ESCAPES = str.maketrans({"\\": "\\\\", '"': '\\"', "\n": "\\n"})
Key = tuple[str, str, str, str, str, str, str]


def _path(path: str) -> str:
    """`path` without an Enterprise Server's `/api/v3` prefix."""
    return path[len(_ENTERPRISE_PREFIX) :] if path.startswith(_ENTERPRISE_PREFIX + "/") else path


def endpoint_of(method: str, path: str) -> str:
    """`METHOD /repos/{r}/pulls/*`: the path with the repository and every segment outside `WORDS` replaced (module
    docstring); an Enterprise Server's `/api/v3` prefix is left out."""
    path = _path(path)
    rest = _REPO_RE.sub("", path, count=1)
    prefix = "/repos/{r}" if rest != path else ""
    tail = "/".join(part if part in WORDS else "*" for part in rest.split("/") if part)
    if prefix and not tail:
        return f"{method.upper()} {prefix}"
    return f"{method.upper()} {prefix}/{tail}"


def resource_of(method: str, path: str, authorization: str | None) -> str:
    """The `resource` label of a request (module docstring): `app` for the App's JWT or a path below `/app`, else
    `graphql` for `POST /graphql`, else `core`."""
    path = _path(path)
    token = (authorization or "").partition(" ")[2].strip()
    if token.startswith(_JWT_PREFIX) or path == "/app" or path.startswith("/app/"):
        return APP
    return GRAPHQL if method.upper() == "POST" and path == "/graphql" else CORE


def status_of(status: int, headers: Mapping[str, str]) -> str:
    """The `status` label of an answer with HTTP `status` and its `headers` (module docstring)."""
    if status == 304:
        return "not_modified"
    if status < 400:
        return "ok"
    if status in (403, 429) and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers):
        return "rate_limited"
    return {401: "unauthorized", 404: "not_found"}.get(status, "server_error" if status >= 500 else "refused")


def failure_of(error: BaseException) -> str:
    """The `status` label of a request that got no answer: `timeout` (httpx's timeout, or `asyncio.CancelledError`:
    the caller's `asyncio.timeout` or another cancellation ended the wait), `unreachable` (another error of httpx's
    transport) or `failed` (anything else, a `KeyboardInterrupt` or `SystemExit` included)."""
    if isinstance(error, httpx.TimeoutException | asyncio.CancelledError):
        return "timeout"
    return "unreachable" if isinstance(error, httpx.TransportError) else "failed"


def outcome_of(status: str) -> str:
    """Whether GitHub counted a request with the `status` label `status` (module docstring, `outcome`)."""
    if status == "not_modified":
        return NOT_MODIFIED
    if status == "rate_limited":
        return REFUSED
    return NO_ANSWER if status in NO_ANSWER_STATUSES else COUNTED


def identified(identity: str | None) -> dict[str, str]:
    """The request extensions that name `identity` as the credential a request spends (`IDENTITY`); none for None, so
    the request counts under `none`."""
    return {} if identity is None else {IDENTITY: identity}


def identity_of(request: httpx.Request) -> str:
    """The `identity` label of `request` (module docstring): the credential its client named, `none` for none or one
    out of form."""
    named = request.extensions.get(IDENTITY)
    return named if isinstance(named, str) and _IDENTITY_RE.fullmatch(named) else NO_IDENTITY


_KIND_CHARS = re.compile(r"[^a-z0-9_.]")
KIND_LENGTH = 64
ENDPOINT_LENGTH = 200


def kind_of(caller_name: str) -> str:
    """A `caller` label as the type of work of `hub.github_call_hour.kind` (ADR-1914 addendum): `hub.` and the name of
    a job (`hub.pulls.read`), the kind before the name for every other work (`hub.signal.<area>`), `hub.request` for a
    request of the Agent API and `hub.none` without an owner; so a type of the hub never equals one of an executor."""
    kind, _, name = caller_name.partition(" ")
    if kind == "job":
        found = name
    elif kind == "request" or not name:
        found = kind
    else:
        found = f"{kind}.{name}"
    return _KIND_CHARS.sub("_", f"hub.{found.lower()}")[:KIND_LENGTH]


def caller() -> str:
    """The work of the running context (module docstring, `caller`)."""
    owner = timing.CURRENT.get()
    if owner is None:
        return NO_CALLER
    if owner.method:
        return f"request {owner.method} {owner.route}"
    share = SHARE.get()
    return f"{owner.kind} {owner.route}" + ("" if share is None else f".{share.name}")


class Share:
    """The requests of one piece of work of a job, beside the counter of the process (`Calls.count`): `name` stands in
    their `caller`. Requests with the App's own JWT spend the App's own limit and are left out. Safe for the threads a
    request runs on."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._lock = threading.Lock()
        self._by_outcome = dict.fromkeys(OUTCOMES, 0)

    def add(self, resource: str, outcome: str) -> None:
        if resource != APP:
            with self._lock:
                self._by_outcome[outcome] += 1

    def counts(self) -> tuple[int, int, int]:
        """All requests, the ones GitHub counted and the free ones (`304`)."""
        with self._lock:
            found = self._by_outcome
            return sum(found.values()), found[COUNTED], found[NOT_MODIFIED]


SHARE: ContextVar[Share | None] = ContextVar("agent_hub_github_share", default=None)
"""The piece of work whose requests this context sends, None for the job as a whole."""


class Calls:
    """The counter of the hub process (module docstring); safe for the hub's threads and its event loop."""

    def __init__(self, max_keys: int = MAX_KEYS) -> None:
        if max_keys < 2:
            raise ValueError("the bound holds one label set and the overflow line at least")
        self._lock = threading.Lock()
        self._counts: dict[Key, int] = {}
        self._max_keys = max_keys
        self.failures = 0
        """Counts the counting itself could not take (an exception inside it); the request went on."""

    def count(self, exit_name: str, request: httpx.Request, status: str) -> None:
        """One request of `exit_name` that ended with the `status` label `status`, under the outcome that status means
        (`outcome_of`); never raises."""
        try:
            method, path = request.method, request.url.path
            resource, outcome = resource_of(method, path, request.headers.get("authorization")), outcome_of(status)
            share = SHARE.get()
            if share is not None:
                share.add(resource, outcome)
            key = (
                exit_name,
                identity_of(request),
                caller(),
                resource,
                endpoint_of(method, path),
                outcome,
                status,
            )
            with self._lock:
                if key not in self._counts and len(self._counts) >= self._max_keys - 1:
                    key = OVERFLOW_KEY
                self._counts[key] = self._counts.get(key, 0) + 1
        except Exception:
            with self._lock:
                self.failures += 1

    def snapshot(self) -> dict[Key, int]:
        """A copy of the counts by `(exit, identity, caller, resource, endpoint, outcome, status)`."""
        with self._lock:
            return dict(self._counts)

    def counted_by_budget(self) -> dict[tuple[str, str, str], int]:
        """The requests GitHub counted (`outcome` `counted`) since the start, by `(identity, resource, exit)`, for every
        named identity: the counts the hub's capacity view takes (module docstring, `identity`)."""
        found: dict[tuple[str, str, str], int] = {}
        with self._lock:
            items = list(self._counts.items())
        for (exit_name, identity, _caller, resource, _endpoint, outcome, _status), count in items:
            if outcome == COUNTED and identity not in (NO_IDENTITY, OVERFLOW):
                key = (identity, resource, exit_name)
                found[key] = found.get(key, 0) + count
        return found

    def told_by_caller(self) -> dict[tuple[str, str, str, str, str], int]:
        """The answered requests since the start by `(identity, resource, kind, endpoint, outcome)`, `kind_of` the
        caller and `outcome` `counted` or `not_modified`, for every named identity: what the breakdown of the capacity
        view keeps per hour (`hub.github_call_hour`, ADR-1914 addendum)."""
        found: dict[tuple[str, str, str, str, str], int] = {}
        with self._lock:
            items = list(self._counts.items())
        for (_exit, identity, caller_name, resource, endpoint, outcome, _status), count in items:
            if outcome in (COUNTED, NOT_MODIFIED) and identity not in (NO_IDENTITY, OVERFLOW):
                key = (identity, resource, kind_of(caller_name), endpoint[:ENDPOINT_LENGTH], outcome)
                found[key] = found.get(key, 0) + count
        return found

    def lines(self) -> list[str]:
        """The counter in the Prometheus text format, and the count of failures of the counting."""
        with self._lock:
            counts = sorted(self._counts.items())
            failures = self.failures
        rows = [
            f'{NAME}{{exit="{_label(e)}",identity="{_label(i)}",caller="{_label(c)}",resource="{_label(r)}",'
            f'endpoint="{_label(p)}",outcome="{_label(o)}",status="{_label(s)}"}} {n}'
            for (e, i, c, r, p, o, s), n in counts
        ]
        return [
            f"# HELP {NAME} Requests the hub sent to GitHub, by exit, identity, caller, resource, endpoint, outcome"
            " (counted, not_modified, refused, no_answer) and status (ADR-2032 S0, ADR-1914).",
            f"# TYPE {NAME} counter",
            *rows,
            f"# HELP {FAILURES_NAME} Requests to GitHub the hub's counter could not count (the request went on).",
            f"# TYPE {FAILURES_NAME} counter",
            f"{FAILURES_NAME} {failures}",
        ]


def _label(value: str) -> str:
    return value.translate(_LABEL_ESCAPES)


CALLS = Calls()
"""The counter of the hub process (`Calls`)."""


def counted[ClientT: (httpx.Client, httpx.AsyncClient)](
    client: ClientT, exit_name: str, *, calls: Calls | None = None
) -> ClientT:
    """`client`, the moment it is built, with every request it sends counted under `exit_name` in `calls` (default
    `CALLS`; module docstring): its own `send` is wrapped and nothing else of it changes."""
    if exit_name not in EXITS:
        raise ValueError(f"unknown exit {exit_name!r}")
    into = CALLS if calls is None else calls
    if isinstance(client, httpx.AsyncClient):
        original_async = client.send

        @functools.wraps(original_async)
        async def send_async(request: httpx.Request, *args: Any, **kwargs: Any) -> httpx.Response:
            return await _measured(into, exit_name, request, original_async(request, *args, **kwargs))

        setattr(client, "send", send_async)  # noqa: B010 - an instance attribute in place of the bound method
        return client
    original = client.send

    @functools.wraps(original)
    def send(request: httpx.Request, *args: Any, **kwargs: Any) -> httpx.Response:
        started = github_echo.ECHO.started()
        try:
            response = original(request, *args, **kwargs)
        except BaseException as error:  # counted, then the very same exception goes on: nothing is swallowed
            into.count(exit_name, request, failure_of(error))
            raise
        into.count(exit_name, request, status_of(response.status_code, response.headers))
        github_echo.ECHO.sent(exit_name, request, response, started)
        return response

    setattr(client, "send", send)  # noqa: B010 - an instance attribute in place of the bound method
    return client


async def _measured(
    into: Calls, exit_name: str, request: httpx.Request, sending: Awaitable[httpx.Response]
) -> httpx.Response:
    """Await the asynchronous `send` of `request` and count it (`counted`); a cancellation - the caller's
    `asyncio.timeout` firing while `send` waits - counts as `no_answer` and goes on unchanged. An answered write goes to
    the echo of ADR-2032 S1b as well (`github_echo.ECHO`)."""
    started = github_echo.ECHO.started()
    try:
        response = await sending
    except BaseException as error:  # counted, then the very same exception goes on: nothing is swallowed
        into.count(exit_name, request, failure_of(error))
        raise
    into.count(exit_name, request, status_of(response.status_code, response.headers))
    github_echo.ECHO.sent(exit_name, request, response, started)
    return response
