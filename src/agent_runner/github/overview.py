"""The reads of the central repository overview on the central executor (ADR-1035 sections 2-6; hub side
`agent_hub.repos`).

The hub decides who reads which watched repository and when: `GET /v1/device/repo-overview` answers this device the
entries it reads (only a valid central executor that announced `central.repo_overview` gets any, rule E-62) with the
open pull requests the hub holds and the timing (`refresh_s`, `live_refresh_s`, `min_interval_s`, `unknown_retry_s`).
This module carries it out and reports what it read with `POST /v1/device/repo-overview/{watch}`; it decides nothing of
its own.

**Entries** (`assignment`): read on the hint `repo_overview` (the list changed, and on every connection of this
device) and at least every `refresh_s`. An answer without the hub's timing is refused (`decision_missing`, logged and
reported as the error of every entry of the answer, so the page and the CLI show it): the device then reads nothing
and never takes a time of its own (rule E-76); before the first valid assignment it waits only for the hub's hint. A
read of the assignment that fails is asked again on the sync protocol's backoff (03-api.md section 6.2) or after the
hub's `Retry-After`. Each entry's name is opened with the workgroup key of its epoch (`crypto.repos.open_watch`); an
entry this device cannot open is reported with the error `keys_missing`, so the page and the CLI show why it is not
read.

**Reads** (`read_full`, `read_pulls`, `read_facts`), each one GraphQL query of the identity the entry's workgroup uses
for the admin who added it (`identity.resolve` with the stand-ins of `github.pull_status`, a token scoped to the
repository with the read permissions of `ops.READ_OVERVIEW`):

- a **full read** of every open pull request (100 per page, every page GitHub lists), the count of open issues and
  the CI state of the heads of `develop`, `staging` and `main`, every `refresh_s` (`live_refresh_s` while the webhooks
  of the repository's owner are live, `events`); it also reads the end (`merged`, `closed`) of every pull request the
  hub still holds open but GitHub no longer lists;
- a read of **single pull requests** named by webhook events (`wake`: a pull request's number, or a head commit the
  last read knows), each at most once per `min_interval_s`;
- a read of the **facts** (issues and branch states) on a `push`, an `issues` event or a check of a branch head;
- a **re-read of an unknown merge state**: GitHub computes `mergeable` lazily (after its base moved it answers
  UNKNOWN for a while), so every open pull request a read found UNKNOWN is read again alone after the hub's delays
  `unknown_retry_s` (attempt n after the n-th delay, counted from the read before it) until GitHub knows the state or
  the delays are used up; the next full read then starts them again.

**What is reported** (`pull_item`): per pull request its class and states (`classify`: the hub's rule of ADR-1035
section 6, applied to GitHub's facts) in the clear, its number, title, author, branches and time sealed under the
workgroup key (`crypto.repos.seal_pull`), and its link tags under every epoch of the workgroup this device holds
(`crypto.context.pr_link_tag`), so the hub finds its task. A read that fails is reported with its error code
(`github_not_connected`, `repo_unreadable`); a failure of the hub ends the round, the next one goes on.

Nothing is logged with a repository, branch, number or title.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from agent_runner.crypto import context as link_crypto
from agent_runner.crypto import repos as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import client as github_client
from agent_runner.github import events, identity, ops, quota
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.pull_status import NIL, Reader, Scope
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/repo-overview"
ATTRIBUTE = "github_repo_overview"
FEATURE = "central.repo_overview"
KIND = "overview"
"""The type of work of the overview's reads (`quota.CALLER`): background work, `quota.BACKGROUND_KINDS` (ADR-1051)."""
PAGE = 100
BATCH = 50
REPORT_MAX = 500
"""Pull requests in one report at most (the hub's bound, `agent_hub.repos.routes.MAX_PULLS`)."""
SHORT = 50
"""Characters a title or branch name keeps when the whole body does not fit the sealed form (`pull_item`)."""
TIMING = ("refresh_s", "live_refresh_s", "min_interval_s")
"""The hub's timing in every assignment; one missing or out of form refuses the assignment (`decision_missing`)."""
UNKNOWN_FIELD = "unknown_retry_s"
"""The hub's delays of the re-reads of an unknown merge state in every assignment (a non-empty list of positive whole
seconds); missing or out of form, it refuses the assignment like `TIMING` (`decision_missing`)."""
RELEASE_HEADS = frozenset({"develop", "staging"})
BRANCHES = ("develop", "staging", "main")
ROLLUP = {"SUCCESS": "success", "FAILURE": "failure", "ERROR": "failure", "PENDING": "pending", "EXPECTED": "pending"}
MERGEABLE = {"MERGEABLE": "clean", "CONFLICTING": "conflict"}
REVIEW = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested", "REVIEW_REQUIRED": "review_required"}
STATE = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}
PULL_FIELDS = (
    "number title isDraft state author { login } headRefName baseRefName headRefOid mergeable reviewDecision updatedAt"
    " mergedAt closedAt labels(first: 20) { nodes { name } }"
    " commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }"
)
_BRANCH = "{ target { ... on Commit { statusCheckRollup { state } } } }"
FACTS = "isPrivate defaultBranchRef { name } issues(states: OPEN) { totalCount }" + "".join(
    f' {name}: ref(qualifiedName: "refs/heads/{name}") {_BRANCH}' for name in BRANCHES
)
FULL = (
    "query RepoOverview($owner: String!, $name: String!, $after: String) {"
    f" repository(owner: $owner, name: $name) {{ {FACTS}"
    " pullRequests(states: OPEN, first: 100, after: $after, orderBy: {field: UPDATED_AT, direction: DESC}) {"
    f" pageInfo {{ hasNextPage endCursor }} nodes {{ {PULL_FIELDS} }} }} }} }}"
)
FACTS_QUERY = (
    f"query RepoFacts($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ {FACTS} }} }}"
)


def pulls_query(count: int) -> str:
    """The query of `count` pull requests named by number (`$n0` ... `$n<count-1>`) with the repository's facts."""
    numbers = "".join(f", $n{index}: Int!" for index in range(count))
    found = " ".join(f"p{index}: pullRequest(number: $n{index}) {{ {PULL_FIELDS} }}" for index in range(count))
    return (
        f"query RepoPulls($owner: String!, $name: String!{numbers}) {{ repository(owner: $owner, name: $name) {{"
        f" {FACTS} {found} }} }}"
    )


# -- the hub's rule of ADR-1035 section 6 applied to GitHub's facts ------------------------------------------------


@dataclass(frozen=True)
class Facts:
    """The repository's facts of a read: its default branch, whether `develop` exists, and the snapshot of section 4."""

    private: bool
    default: str
    open_issues: int
    branches: dict[str, str | None]

    @property
    def has_develop(self) -> bool:
        return self.branches.get("develop") is not None

    def snapshot(self) -> dict[str, Any]:
        return {"private": self.private, "open_issues": self.open_issues, "branches": dict(self.branches)}


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rollup(commit: object) -> str:
    state = _obj(_obj(commit).get("statusCheckRollup")).get("state")
    return ROLLUP.get(state, "none") if isinstance(state, str) else "none"


def facts_of(repository: Mapping[str, Any]) -> Facts:
    """The facts of a `repository` object of the queries (`GitHubError("invalid_response")` outside the form)."""
    issues = _obj(repository.get("issues")).get("totalCount")
    default = _obj(repository.get("defaultBranchRef")).get("name")
    if not isinstance(issues, int) or isinstance(issues, bool) or issues < 0:
        raise GitHubError("invalid_response")
    branches: dict[str, str | None] = {}
    for name in BRANCHES:
        ref = repository.get(name)
        branches[name] = None if ref is None else _rollup(_obj(ref).get("target"))
    return Facts(repository.get("isPrivate") is True, default if isinstance(default, str) else "", issues, branches)


def classify(node: Mapping[str, Any], facts: Facts) -> dict[str, Any]:
    """The clear fields of a pull request (ADR-1035 sections 4 and 6)."""
    head, base = str(node.get("headRefName") or ""), str(node.get("baseRefName") or "")
    title = str(node.get("title") or "")
    labels = [str(_obj(item).get("name") or "") for item in _obj(node.get("labels")).get("nodes") or []]
    commits = _obj(node.get("commits")).get("nodes") or []
    ci = _rollup(_obj(commits[-1]).get("commit")) if commits else "none"
    mergeable = MERGEABLE.get(str(node.get("mergeable")), "unknown")
    review = REVIEW.get(str(node.get("reviewDecision")), "none")
    release = head in RELEASE_HEADS
    draft = node.get("isDraft") is True
    superseded = any("supersed" in text.lower() for text in (title, *labels))
    if release:
        found = "release"
    elif superseded:
        found = "superseded"
    elif draft:
        found = "draft"
    elif mergeable == "conflict":
        found = "conflict"
    elif ci == "failure":
        found = "red"
    elif ci in ("success", "none") and mergeable == "clean" and review != "changes_requested":
        found = "ready"
    else:
        found = "waiting"
    target = "develop" if facts.has_develop else facts.default
    return {
        "state": STATE.get(str(node.get("state")), "open"),
        "class": found,
        "draft": draft,
        "release": release,
        "counted": not release and base == target,
        "ci": ci,
        "mergeable": mergeable,
        "review": review,
    }


def ended_of(node: Mapping[str, Any]) -> dict[str, str]:
    """GitHub's end time of an ended pull request (`mergedAt` of a merged one, `closedAt` of a closed one) as
    `{"ended_at": <time>}` in the protocol's form, for the hub's rule on the first sighting of an ended pull request
    (ADR-1035 section 4); nothing for an open one or a time GitHub does not give in form."""
    found = {"MERGED": node.get("mergedAt"), "CLOSED": node.get("closedAt")}.get(str(node.get("state")))
    if not isinstance(found, str):
        return {}
    try:
        at = datetime.fromisoformat(found.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return {}
    return {"ended_at": at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"}


def body_of(node: Mapping[str, Any], repo: str) -> dict[str, Any]:
    """The sealed body of a pull request (`crypto.repos.PULL_KEYS`)."""
    return {
        "author": str(_obj(node.get("author")).get("login") or "")[: crypto._LOGIN_MAX],
        "base": str(node.get("baseRefName") or ""),
        "head": str(node.get("headRefName") or ""),
        "number": node["number"],
        "repo": repo,
        "title": str(node.get("title") or ""),
        "updated_at": str(node.get("updatedAt") or ""),
    }


# -- the daemon's state --------------------------------------------------------------------------------------------


@dataclass
class Entry:
    """One assigned entry, opened."""

    watch_id: str
    org_id: str
    wg_id: str
    epoch: int
    added_by: str
    repo: str
    open: list[dict[str, Any]]


@dataclass
class State:
    """What the daemon keeps between rounds."""

    entries: dict[str, Entry] = field(default_factory=dict)
    refresh_s: float | None = None
    """The hub's timing of the newest valid assignment; None before the first one (the daemon then waits for the
    hub's hint and reads nothing)."""
    live_refresh_s: float | None = None
    min_interval_s: float | None = None
    unknown_retry_s: tuple[float, ...] | None = None
    """The hub's delays of the re-reads of an unknown merge state (`UNKNOWN_FIELD`), set with the other timing."""
    retry_s: float | None = None
    """When the last read of the assignment failed: the delay before it is asked again (the protocol's backoff or the
    hub's `Retry-After`); None after an answer."""
    backoff: Backoff = field(default_factory=Backoff)
    assigned_at: float | None = None
    full_at: dict[str, float] = field(default_factory=dict)
    facts: dict[str, Facts] = field(default_factory=dict)
    heads: dict[str, dict[str, int]] = field(default_factory=dict)
    """Watch -> head commit -> number of the open pull requests of the last read (events that name only a commit)."""
    pulls_due: dict[str, dict[int, float]] = field(default_factory=dict)
    """Watch -> number -> the time a single read of that pull request is due: 0 for one an event asked for, the time
    of its next re-read for an unknown merge state (`unknown_retry_s`); either waits for `min_interval_s` after the
    pull request's last single read (`_due_at`)."""
    read_at: dict[tuple[str, int], float] = field(default_factory=dict)
    unknown_reads: dict[tuple[str, int], int] = field(default_factory=dict)
    """(Watch, number) -> the re-reads of an unknown merge state scheduled since the last full read of the entry."""
    facts_due: set[str] = field(default_factory=set)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    hinted: bool = True


def state_for(context: Any) -> State:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, State):
        return found
    made = State()
    setattr(context, ATTRIBUTE, made)
    return made


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.github_overview {text}\n")
    context.log.flush()


def wake(context: Any, item: Mapping[str, Any]) -> None:
    """An opened webhook event (`events.route`): schedule the reads it asks for (module docstring)."""
    state = state_for(context)
    repo, event = item.get("repo"), item.get("event")
    if not isinstance(repo, str) or not isinstance(event, str):
        return
    number, sha = item.get("number"), item.get("head_sha")
    for entry in state.entries.values():
        if entry.repo.lower() != repo.lower():
            continue
        if event in ("push", "issues"):
            state.facts_due.add(entry.watch_id)
        elif isinstance(number, int) and not isinstance(number, bool):
            state.pulls_due.setdefault(entry.watch_id, {})[number] = 0.0
        elif isinstance(sha, str) and sha.lower() in state.heads.get(entry.watch_id, {}):
            state.pulls_due.setdefault(entry.watch_id, {})[state.heads[entry.watch_id][sha.lower()]] = 0.0
        elif isinstance(sha, str):
            state.facts_due.add(entry.watch_id)  # a check of a branch head, or of a head the last read did not know
        else:
            continue
        state.wake.set()


async def hint(context: Any, _hint: Mapping[str, object]) -> None:
    """The hint `repo_overview`: the watched list changed; the next round reads the assignment again."""
    state = state_for(context)
    state.hinted = True
    state.wake.set()


# -- keys and the assignment ---------------------------------------------------------------------------------------


async def _key(context: Any, storage_key: bytes, wg_id: str, epoch: int) -> bytes | None:
    try:
        async with session(context.pool) as conn:
            return await load_scope_key(conn, storage_key, "wg", wg_id, epoch)
    except CryptoError:
        return None


async def _epochs(context: Any, wg_id: str) -> list[int]:
    async with session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT epoch FROM runner.scope_key WHERE scope = 'wg' AND scope_id = %s ORDER BY epoch", (wg_id,)
        )
        return [int(row[0]) for row in await cur.fetchall()]


async def _open(context: Any, storage_key: bytes, item: Mapping[str, Any]) -> Entry | None:
    try:
        watch_id, org_id, wg_id = str(item["watch_id"]), str(item["org_id"]), str(item["wg_id"])
        epoch, added_by, sealed = int(item["epoch"]), str(item["added_by"]), item["sealed"]
        key = await _key(context, storage_key, wg_id, epoch)
        if key is None:
            return None
        repo = crypto.open_watch(
            crypto.keys(key)["watch"], org=org_id, wg=wg_id, epoch=epoch, watch_id=watch_id, sealed=sealed
        )
    except (CryptoError, KeyError, TypeError, ValueError):
        return None
    opened = item.get("open")
    return Entry(watch_id, org_id, wg_id, epoch, added_by, repo, list(opened) if isinstance(opened, list) else [])


def _seconds(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _hub_timing(context: Any, answer: Mapping[str, Any]) -> tuple[dict[str, float], tuple[float, ...]] | None:
    """The hub's timing of an assignment (`TIMING` and `UNKNOWN_FIELD`), or None - logged `decision_missing` with the
    first field missing or out of form: the device then carries out nothing and never takes a time of its own
    (E-76)."""
    for name in TIMING:
        if not _seconds(answer.get(name)):
            _line(context, f"decision_missing field={name}")
            return None
    delays = answer.get(UNKNOWN_FIELD)
    if not isinstance(delays, list) or not delays or not all(_seconds(value) for value in delays):
        _line(context, f"decision_missing field={UNKNOWN_FIELD}")
        return None
    return {name: float(answer[name]) for name in TIMING}, tuple(float(value) for value in delays)


async def assignment(context: Any, storage_key: bytes, state: State, now: float) -> bool:
    """Read the entries this device reads (module docstring); False while the hub cannot be asked."""
    sync = runtime(context)
    if sync is None:
        return False
    try:
        answer = await sync.client.request("GET", TARGET)
    except (HubRefusal, HubTransportError) as failed:
        _line(context, f"assignment_failed error={type(failed).__name__}")
        # a transient failure (the hub unreachable, `429`, `5xx`) is asked again on the sync protocol's backoff
        # (03-api.md section 6.2, as a push) or after the hub's `Retry-After`; a refusal (`403` of a device of an
        # organization) is the hub's answer and waits for its next hint
        if isinstance(failed, HubRefusal) and failed.status != 429 and failed.status < 500:
            state.retry_s = None
            return False
        retry = failed.retry_after if isinstance(failed, HubRefusal) else None
        state.retry_s = state.backoff.next() if retry is None else float(retry)
        return False
    state.retry_s = None
    state.backoff.reset()
    items = answer.get("entries") if isinstance(answer, dict) else None
    if not isinstance(items, list):
        _line(context, "assignment_invalid")
        return False
    timing = _hub_timing(context, answer)
    if timing is None:
        # the page and the CLI show why no entry is read (ADR-820 sections 4 and 5), as for `keys_missing`
        for item in items:
            watch = item.get("watch_id") if isinstance(item, dict) else None
            if isinstance(watch, str):
                await report(context, watch, {"error": "decision_missing"})
        return False
    for name in TIMING:
        setattr(state, name, timing[0][name])
    state.unknown_retry_s = timing[1]
    entries: dict[str, Entry] = {}
    for item in items:
        entry = await _open(context, storage_key, item) if isinstance(item, dict) else None
        if entry is None:
            _line(context, "entry_unopened")
            # the page and the CLI show why the entry is not read (ADR-1035 section 2)
            watch = item.get("watch_id") if isinstance(item, dict) else None
            if isinstance(watch, str):
                await report(context, watch, {"error": "keys_missing"})
            continue
        entries[entry.watch_id] = entry
    state.entries = entries
    state.assigned_at, state.hinted = now, False
    return True


# -- reading GitHub ------------------------------------------------------------------------------------------------


class Unreadable(Exception):
    """A read of an entry that failed with the code the hub keeps (`github_not_connected`, `repo_unreadable`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@contextlib.asynccontextmanager
async def entry_client(context: Any, entry: Entry) -> Any:
    """The client of the identity the entry's workgroup uses for the admin who added it, scoped to its repository."""
    operation = cast(Any, Reader(entry.added_by))
    scope = cast(Any, Scope(NIL, entry.org_id, entry.wg_id))
    try:
        found = await identity.resolve(PrecheckRequest(context, operation, scope, workgroup_settings.DEFAULTS, {}))
    except (CheckFailed, HubTransportError):
        raise Unreadable("github_not_connected") from None
    try:
        async with ops.identity_client(
            context, ops.on_repo(operation, entry.repo, ops.READ_OVERVIEW), found.data()
        ) as c:
            yield c
    except ops.NotConnected:
        raise Unreadable("github_not_connected") from None


def _owner_name(repo: str) -> dict[str, object]:
    owner, name = repo.split("/", 1)
    return {"owner": owner, "name": name}


async def _query(client: GitHubClient, query: str, variables: Mapping[str, object]) -> Mapping[str, Any]:
    """One query of the overview: a read (`graphql_read`) and background work (`KIND`, `quota.BACKGROUND_KINDS`) on the
    identity's `graphql` budget (ADR-1051) - nobody waits for it, so it waits below the background floor and never
    counts as a write or as a hold a person waits for. Any error of the answer fails the whole query, as before."""
    caller = quota.CALLER.set((KIND, None))
    try:
        found, errors = await client.graphql_read(query, variables)
        if errors:
            raise github_client.graphql_failure(errors)
        data = cast(dict[str, Any], found)
    except GitHubError as error:
        if error.kind in ("not_found", "forbidden", "unauthorized"):
            raise Unreadable("repo_unreadable" if error.kind != "unauthorized" else "github_not_connected") from None
        raise
    finally:
        quota.CALLER.reset(caller)
    repository = data.get("repository")
    if not isinstance(repository, Mapping):
        raise Unreadable("repo_unreadable")
    return repository


async def read_full(client: GitHubClient, repo: str) -> tuple[Facts, list[Mapping[str, Any]]]:
    """Every open pull request of `repo` and its facts (module docstring): page after page while GitHub says there is
    a next one, with no cut of its own - a repository of any size is read whole, as `report` reports it whole. A page
    whose cursor does not move on (a GitHub answer out of form) ends the read, so it never asks the same page again."""
    after: str | None = None
    nodes: list[Mapping[str, Any]] = []
    facts: Facts | None = None
    while True:
        repository = await _query(client, FULL, {**_owner_name(repo), "after": after})
        facts = facts or facts_of(repository)
        page = _obj(repository.get("pullRequests"))
        nodes.extend(item for item in page.get("nodes") or [] if isinstance(item, Mapping))
        info = _obj(page.get("pageInfo"))
        cursor = info.get("endCursor")
        if info.get("hasNextPage") is not True or not isinstance(cursor, str) or cursor == after:
            return facts, nodes
        after = cursor


async def read_pulls(client: GitHubClient, repo: str, numbers: list[int]) -> tuple[Facts, list[Mapping[str, Any]]]:
    """The pull requests `numbers` of `repo` (at most `BATCH`) and its facts; a number GitHub does not know is left
    out."""
    variables: dict[str, object] = {**_owner_name(repo), **{f"n{index}": n for index, n in enumerate(numbers)}}
    repository = await _query(client, pulls_query(len(numbers)), variables)
    found = [repository.get(f"p{index}") for index in range(len(numbers))]
    return facts_of(repository), [item for item in found if isinstance(item, Mapping)]


async def read_facts(client: GitHubClient, repo: str) -> Facts:
    return facts_of(await _query(client, FACTS_QUERY, _owner_name(repo)))


# -- reporting -----------------------------------------------------------------------------------------------------


async def _keys_of(
    context: Any, storage_key: bytes, entry: Entry
) -> tuple[int, dict[str, bytes], list[tuple[int, bytes]]]:
    """The entry's epoch with its overview keys - the tag of a pull request stays the same for the entry's life, so a
    rotation of the workgroup key never makes the hub take a pull request for a new one - and the link keys of every
    epoch of the workgroup this device holds (`Unreadable("keys_missing")` without the entry's)."""
    held: list[tuple[int, bytes]] = []
    for epoch in await _epochs(context, entry.wg_id):
        key = await _key(context, storage_key, entry.wg_id, epoch)
        if key is not None:
            held.append((epoch, key))
    own = dict(held).get(entry.epoch)
    if own is None:
        raise Unreadable("keys_missing")
    return entry.epoch, crypto.keys(own), [(epoch, link_crypto.pr_link_key(found)) for epoch, found in held]


def pull_item(
    entry: Entry,
    node: Mapping[str, Any],
    *,
    facts: Facts,
    epoch: int,
    found: dict[str, bytes],
    links: list[tuple[int, bytes]],
) -> dict[str, Any]:
    """The report item of one pull request (module docstring). A body larger than the sealed form holds (titles and
    branch names of many escaped characters) is sealed with its title and branches cut to `SHORT`, so one pull
    request never keeps its repository from being reported."""
    body = body_of(node, entry.repo)
    try:
        tag, sealed, fp = crypto.seal_pull(found, watch_id=entry.watch_id, epoch=epoch, body=body)
    except CryptoError:
        short = {**body, **{name: body[name][:SHORT] for name in ("title", "head", "base")}}
        tag, sealed, fp = crypto.seal_pull(found, watch_id=entry.watch_id, epoch=epoch, body=short)
    return {
        "tag": tag,
        **classify(node, facts),
        **ended_of(node),
        "epoch": epoch,
        "sealed": sealed,
        "fp": fp,
        "links": [
            {"epoch": link_epoch, "tag": link_crypto.pr_link_tag(key, entry.repo, int(node["number"]))}
            for link_epoch, key in links
        ],
    }


def _time() -> str:
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


async def report(context: Any, watch_id: str, body: dict[str, Any]) -> bool:
    """`POST /v1/device/repo-overview/{watch}`; False when the hub refused or could not be reached."""
    sync = runtime(context)
    if sync is None:
        return False
    try:
        await sync.client.request("POST", f"{TARGET}/{watch_id}", body={"read_at": _time(), **body})
    except (HubRefusal, HubTransportError) as failed:
        _line(context, f"report_failed error={type(failed).__name__}")
        return False
    return True


async def report_read(context: Any, watch_id: str, snapshot: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """The reports of one read: the snapshot with the first `REPORT_MAX` pull requests, the rest in further reports of
    at most `REPORT_MAX` each (the hub's bound of one report), so a repository of any size is reported."""
    await report(context, watch_id, {"snapshot": snapshot, "pulls": items[:REPORT_MAX]})
    for start in range(REPORT_MAX, len(items), REPORT_MAX):
        await report(context, watch_id, {"pulls": items[start : start + REPORT_MAX]})


async def _opened_keys(context: Any, storage_key: bytes, entry: Entry) -> dict[int, dict[str, bytes]]:
    found: dict[int, dict[str, bytes]] = {}
    for item in entry.open:
        epoch = item.get("epoch")
        if isinstance(epoch, int) and epoch not in found:
            key = await _key(context, storage_key, entry.wg_id, epoch)
            if key is not None:
                found[epoch] = crypto.keys(key)
    return found


async def held_open(context: Any, storage_key: bytes, entry: Entry) -> list[int]:
    """The numbers of the pull requests the hub holds open for the entry (their bodies opened with their epoch's key),
    in the hub's order, each once - the device puts no order of its own on them."""
    keys = await _opened_keys(context, storage_key, entry)
    numbers: list[int] = []
    for item in entry.open:
        found = keys.get(item.get("epoch"))  # type: ignore[arg-type]
        if found is None:
            continue
        try:
            body = crypto.open_pull(
                found,
                watch_id=entry.watch_id,
                epoch=int(item["epoch"]),
                pull_tag=str(item["tag"]),
                sealed=item["sealed"],
            )
        except (CryptoError, KeyError, TypeError, ValueError):
            continue
        numbers.append(int(body["number"]))
    return list(dict.fromkeys(numbers))


def unknown_again(state: State, watch: str, nodes: list[Mapping[str, Any]], now: float) -> None:
    """After a read at `now`: every open pull request of `nodes` whose merge state GitHub did not know yet is read again
    after the hub's next delay (`unknown_retry_s`, attempt n after the n-th), an event's earlier read stays; one whose
    state GitHub knows (or that ended) leaves the re-reads. With the delays used up nothing is added: the next full read
    takes over."""
    delays = state.unknown_retry_s or ()
    for node in nodes:
        number = int(node["number"])
        key = (watch, number)
        if node.get("state") != "OPEN" or node.get("mergeable") != "UNKNOWN":
            state.unknown_reads.pop(key, None)
            continue
        attempt = state.unknown_reads.get(key, 0)
        if attempt >= len(delays):
            continue
        state.unknown_reads[key] = attempt + 1
        due, at = state.pulls_due.setdefault(watch, {}), now + delays[attempt]
        due[number] = min(due.get(number, at), at)


async def full_round(context: Any, storage_key: bytes, state: State, entry: Entry, *, now: float) -> None:
    """A full read of an entry and its report (module docstring)."""
    epoch, found, links = await _keys_of(context, storage_key, entry)
    async with entry_client(context, entry) as client:
        facts, nodes = await read_full(client, entry.repo)
        listed = {int(node["number"]) for node in nodes}
        ended = [number for number in await held_open(context, storage_key, entry) if number not in listed]
        for start in range(0, len(ended), BATCH):
            _facts, more = await read_pulls(client, entry.repo, ended[start : start + BATCH])
            nodes.extend(more)
    state.facts[entry.watch_id] = facts
    state.heads[entry.watch_id] = {
        str(node.get("headRefOid") or "").lower(): int(node["number"]) for node in nodes if node.get("state") == "OPEN"
    }
    unknown_again(state, entry.watch_id, nodes, now)
    items = [pull_item(entry, node, facts=facts, epoch=epoch, found=found, links=links) for node in nodes]
    await report_read(context, entry.watch_id, facts.snapshot(), items)


async def pulls_round(
    context: Any, storage_key: bytes, state: State, entry: Entry, numbers: list[int], *, now: float
) -> None:
    """A read of single pull requests of an entry (`BATCH` per query, every one of `numbers`) and its report."""
    epoch, found, links = await _keys_of(context, storage_key, entry)
    nodes: list[Mapping[str, Any]] = []
    async with entry_client(context, entry) as client:
        for start in range(0, len(numbers), BATCH):
            facts, more = await read_pulls(client, entry.repo, numbers[start : start + BATCH])
            nodes.extend(more)
    state.facts[entry.watch_id] = facts
    heads = state.heads.setdefault(entry.watch_id, {})
    for node in nodes:
        if node.get("state") == "OPEN":
            heads[str(node.get("headRefOid") or "").lower()] = int(node["number"])
    unknown_again(state, entry.watch_id, nodes, now)
    items = [pull_item(entry, node, facts=facts, epoch=epoch, found=found, links=links) for node in nodes]
    await report_read(context, entry.watch_id, facts.snapshot(), items)


async def facts_round(context: Any, state: State, entry: Entry) -> None:
    async with entry_client(context, entry) as client:
        facts = await read_facts(client, entry.repo)
    state.facts[entry.watch_id] = facts
    await report(context, entry.watch_id, {"snapshot": facts.snapshot()})


# -- the round -----------------------------------------------------------------------------------------------------


def _timing(state: State) -> tuple[float, float, float]:
    """The hub's `refresh_s`, `live_refresh_s` and `min_interval_s` of the newest valid assignment (set together by
    `assignment`, before any entry is read)."""
    refresh, live, interval = state.refresh_s, state.live_refresh_s, state.min_interval_s
    if refresh is None or live is None or interval is None:
        raise RuntimeError("decision_missing")  # unreachable: `round_once` reads only after a valid assignment
    return refresh, live, interval


def _due_at(state: State, watch: str, number: int) -> float:
    """When the single read of a due pull request may run: its due time (`pulls_due`), and at the earliest the hub's
    `min_interval_s` after its last single read."""
    last = state.read_at.get((watch, number))
    floor = -1e18 if last is None else last + _timing(state)[2]
    return max(state.pulls_due[watch][number], floor)


def _interval(context: Any, state: State, entry: Entry) -> float:
    settings = github_client.settings_for(context)
    live = settings.cache.is_live(events.repo_path(entry.repo), settings.wall())
    refresh, live_refresh, _ = _timing(state)
    return live_refresh if live else refresh


async def _guarded(context: Any, entry: Entry, work: Any) -> None:
    """One read of an entry; a failure GitHub or the identity names is reported with its code, any other is logged."""
    try:
        await work
    except Unreadable as failed:
        await report(context, entry.watch_id, {"error": failed.code})
    except (GitHubError, HubTransportError, CryptoError) as failed:
        _line(context, f"read_failed error={type(failed).__name__}")


async def round_once(context: Any, storage_key: bytes, now: float) -> None:
    """One round: the assignment when due, then every due read (module docstring)."""
    state = state_for(context)
    stale = (
        state.hinted
        or state.assigned_at is None
        or state.refresh_s is None
        or now - state.assigned_at >= state.refresh_s
    )
    if stale and not await assignment(context, storage_key, state, now):
        return
    for entry in list(state.entries.values()):
        watch = entry.watch_id
        if watch not in state.full_at or now - state.full_at[watch] >= _interval(context, state, entry):
            state.full_at[watch] = now
            state.pulls_due.pop(watch, None)
            state.facts_due.discard(watch)
            for key in [key for key in state.unknown_reads if key[0] == watch]:
                del state.unknown_reads[key]  # the full read starts the hub's delays again
            await _guarded(context, entry, full_round(context, storage_key, state, entry, now=now))
            continue
        due = sorted(number for number in state.pulls_due.get(watch, {}) if _due_at(state, watch, number) <= now)
        if due:
            for number in due:
                state.read_at[(watch, number)] = now
                del state.pulls_due[watch][number]
            await _guarded(context, entry, pulls_round(context, storage_key, state, entry, due, now=now))
        elif watch in state.facts_due:
            state.facts_due.discard(watch)
            await _guarded(context, entry, facts_round(context, state, entry))


async def run(context: Any) -> None:
    """The daemon task: a round on every hint or event, and at least every `pause` (the hub's timing)."""
    state = state_for(context)
    settings = github_client.settings_for(context)
    while not context.stopping.is_set():
        sync = runtime(context)
        if sync is not None:
            try:
                await round_once(context, sync.storage_key, settings.wall())
            except Exception as exc:
                _line(context, f"round_crashed error={type(exc).__name__}")
        seconds = pause(state, settings.wall())
        if seconds is None:
            await _hinted(context, state)
        else:
            await events.until(context, state.wake, seconds)
        state.wake.clear()


async def _hinted(context: Any, state: State) -> None:
    """Wait for the hub's hint (or an event) without a time of the device's own; the end of the runner ends it too."""
    waiters = {asyncio.ensure_future(state.wake.wait()), asyncio.ensure_future(context.stopping.wait())}
    try:
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiters:
            task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)


def pause(state: State, now: float) -> float | None:
    """How long the daemon waits at `now` for a hint or an event before its next round: the hub's `min_interval_s`
    while it reads entries (a read an event asked for, or a full read, may come due), its `refresh_s` without any, and
    no longer than until the next due single read of an entry (`_due_at`: a re-read of an unknown merge state comes
    due after the hub's `unknown_retry_s`); None before the hub's first valid assignment - the daemon then waits only
    for the hub's hint `repo_overview`, which the hub sends on every connection of this device (E-76: the device keeps
    no schedule of its own). A failed read of the assignment is asked again after `retry_s` (the protocol's backoff or
    the hub's `Retry-After`)."""
    if state.retry_s is not None:
        return state.retry_s
    if state.refresh_s is None or state.min_interval_s is None:
        return None
    seconds = state.min_interval_s if state.entries else state.refresh_s
    for watch in state.entries:
        for number in state.pulls_due.get(watch, {}):
            # a read already due waits for the next round on the usual pause (a round that could not read it, for
            # example while the hub refuses the assignment, never turns into a loop without a pause)
            ahead = _due_at(state, watch, number) - now
            if ahead > 0:
                seconds = min(seconds, ahead)
    return seconds
