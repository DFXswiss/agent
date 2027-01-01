"""What the page of the release pull request shows before the one release click, and why the click is locked (ADR-1821
section 12).

- **Read in the background** (`collect`, the job `release.overview`): for every open release pull request with fresh
  facts (`hub.release_fact`), once per pair of its head and the head of `main`, with the hub's reader App
  (`pulls.reader.app_of`) under its rate guard and its installation's scope: the merged pull requests of the commits
  `main` does not have (GitHub's comparison, `PAGES` pages at most), the file names of the two migration series
  (`SERIES`) and the feature switches (`FEATURES`) at both commits. Only numbers and names are kept
  (`hub.release_overview`), never a file's text (E-67); a failed read keeps its code and is asked again after `RETRY`.
  Every pass also reads which checks GitHub itself requires on `main` (`release.rules`).
- **Answered** (`view`, `GET /v1/workgroups/{wg}/release-overview?repo=&number=`): the kept read only when it is of
  exactly the current head and the current head of `main`, else nulls - facts of another head are never shown as
  current -, with the titles the hub keeps of the pull requests (`hub.core_pull.title`, E-83), the checks of the head
  as they are now, the ones that did not pass (`open`), `lock`, the one reason why the release takes no approval, and
  whether the asking person may except those checks (`exception`, `exception.withheld`). With `limit` its lists are
  short and name their totals, with `part` it is one page of one list (`release.parts`); a page of the checks names
  every open one, since the approval and its exception are confirmed there. `own` names every condition the person
  passes over: only a request with `conditions` gets the first ones with their number, for a client that signs what
  it read without asking for less would sign past what it never showed. The caller reads it in one snapshot
  (`agent_hub.db.snapshot`), so the checks and the lock belong to the head it names. The hub's own tables only
  (ADR-1191).
- **Refused** (`admit`): `POST .../release-approvals` asks the same reasons in the same order before it verifies the
  passkey's signature, so nothing the page locks passes the hub. Both ask the merge constraints of the workgroup that
  releases by the merge executor's own judgement (`exception.read` with the workgroup, `mergepolicy.constraints`), so no
  approval is offered that the executor then refuses for them. The missing approving review is no reason here
  (`exception.refusal`): the approval gives it, and the executor waits for it (`release.review`).
- **As on GitHub** (`own`, `admit_own`, ADR-3726): what the asking person may do with their own account whatever
  `lock` says - merge the open release, or order the rollout of one merged on GitHub -, and what they pass over.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol, cast
from uuid import UUID

import psycopg

from agent_hub import github_access
from agent_hub.automerge.hubfacts import AppRead
from agent_hub.crypto.encoding import format_time
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.features import MERGE_REQUESTS
from agent_hub.merging import freeze
from agent_hub.merging.github_writer import SHA
from agent_hub.orgs import rights
from agent_hub.personacts import release as personal
from agent_hub.personacts.store import Judged, Scope
from agent_hub.pulls import etag_figures
from agent_hub.pulls.derive import RELEASE_HEADS
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, GraphQLAnswer, named
from agent_hub.pulls.reader import app_of as reader_app_of
from agent_hub.release import exception, facts, merge_word, parts, rules
from agent_hub.release.text import BRANCH, HEAD_BRANCH, Release, governs, repo_now

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.release")
SERIES: Mapping[str, str] = {
    "hub": "src/agent_hub/db/migrations",
    "runner": "src/agent_runner/store/migrations",
}
"""The migration series and their directories as `.agent/migrations.json` declares them (compared by a test)."""
FEATURES = "src/agent_hub/features.json"
PAGES = 40
"""At most this many pages of 100 commits of one comparison; more is the failure `too_many_commits`."""
KEPT_PULLS = 1000
SHOWN_PULLS = 200
SHOWN_CHECKS = 300
NUMBERS = 2_147_483_647
"""The highest number of a pull request (`release_overview.contained`)."""
RETRY = timedelta(seconds=60)
LOCK_KEY = 1821_0001
_DUE = (
    "SELECT f.org_id, f.number, f.head_sha, f.main_sha FROM hub.release_fact f"
    " LEFT JOIN hub.release_overview o ON o.org_id = f.org_id AND o.number = f.number"
    " WHERE f.org_id = %(org)s AND f.number = %(number)s AND f.head_sha IS NOT NULL AND f.main_sha IS NOT NULL"
    " AND f.read_at >= %(fresh)s AND (o.head_sha IS DISTINCT FROM f.head_sha OR o.base_sha IS DISTINCT FROM f.main_sha)"
    " AND (o.error_at IS NULL OR o.error_at <= %(retry)s)"
)
_KEEP = (
    "INSERT INTO hub.release_overview (org_id, number, head_sha, base_sha, contained, contained_total, migrations,"
    " switches, read_at) VALUES (%(org)s, %(number)s, %(head)s, %(base)s, %(pulls)s, %(total)s, %(migrations)s::jsonb,"
    " %(switches)s, %(now)s) ON CONFLICT (org_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha,"
    " base_sha = EXCLUDED.base_sha, contained = EXCLUDED.contained, contained_total = EXCLUDED.contained_total,"
    " migrations = EXCLUDED.migrations, switches = EXCLUDED.switches, read_at = EXCLUDED.read_at, read_error = NULL,"
    " error_at = NULL"
)
_FAILED = (
    "INSERT INTO hub.release_overview (org_id, number, read_error, error_at) VALUES (%(org)s, %(number)s, %(code)s,"
    " %(now)s) ON CONFLICT (org_id, number) DO UPDATE SET read_error = EXCLUDED.read_error,"
    " error_at = EXCLUDED.error_at"
)
STATE = (
    "SELECT r.id, p.state, p.base, p.head, p.head_sha, f.head_sha, f.main_sha, f.merge_sha, f.read_at, o.head_sha,"
    " o.base_sha, o.contained[1:%(shown)s], o.contained_total, o.migrations, o.switches, o.read_at"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.release_fact f ON f.org_id = r.org_id AND f.number = p.number"
    " LEFT JOIN hub.release_overview o ON o.org_id = r.org_id AND o.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The reader's row, the kept facts and the kept overview of one pull request, each by its key."""
TITLES = "SELECT number, title FROM hub.core_pull WHERE repo_id = %s AND number = ANY(%s)"


# --- the answer and the lock ---


def _state(connection: Connection, org: UUID, number: int, shown: int = SHOWN_PULLS) -> tuple[Any, ...] | None:
    found = connection.execute(STATE, {"org": org, "repo": repo_now(), "number": number, "shown": shown}).fetchone()
    return None if found is None else tuple(found)


def _current(row: tuple[Any, ...]) -> bool:
    """The kept overview is of exactly the current head and the current head of `main`."""
    return row[9] is not None and (row[9], row[10]) == (row[4], row[6])


def _held(
    connection: Connection, org: UUID, row: tuple[Any, ...] | None, found: exception.Found | None, now: datetime
) -> str | None:
    """The first reason before the checks why the release takes no approval, None when nothing holds it. Without a
    computed merge of staging into main it is a conflict only when GitHub said so (`merge_word.reasons`)."""
    if row is None or (row[1], row[2], row[3]) != ("open", BRANCH, HEAD_BRANCH):
        return "not_open"
    if freeze.frozen(connection, org):
        return "frozen"
    if row[8] is None or row[8] < now - facts.MAX_AGE or row[5] != row[4]:
        return "facts_missing"
    if row[7] is None:
        conflict = found is not None and merge_word.CONFLICT in found.merge
        return merge_word.CONFLICT if conflict else merge_word.UNCLEAR
    return None if _current(row) else "overview_missing"


def _admin(connection: Connection, org: UUID, user: UUID) -> bool:
    """The user is an active admin of the organization on the platform; nothing else gives an exception."""
    return rights.org_role(connection, org, user) == exception.ADMIN


def admit(
    connection: Connection,
    org: UUID,
    wg: UUID,
    release: Release,
    given: Mapping[str, str] | None,
    *,
    user: UUID,
    now: datetime,
) -> exception.Excepted | None:
    """The exception the approval of `release` by `user` in `wg` carries, None without one; refused with the page's own
    reason otherwise (module docstring). `given`: the checks the person excepts with the states the page showed."""
    found = exception.read(connection, org, release.pull, now, wg)
    reason = _held(connection, org, _state(connection, org, release.pull), found, now)
    if reason is not None:
        raise HubError("conflict", detail={"reason": reason})
    return exception.admit(found, release.head, given, admin=_admin(connection, org, user))


def _shown(row: tuple[Any, ...] | None, now: datetime) -> personal.Shown:
    """The row of `STATE` as the person's own act is judged by."""
    if row is None:
        return personal.Shown(open=False, fresh=False, computed=False, current=False)
    return personal.Shown(
        open=(row[1], row[2], row[3]) == ("open", BRANCH, HEAD_BRANCH),
        fresh=row[8] is not None and row[8] >= now - facts.MAX_AGE and row[5] == row[4],
        computed=row[7] is not None,
        current=_current(row),
    )


def shown_of(connection: Connection, org: UUID, number: int, now: datetime) -> personal.Shown:
    """What the hub holds of the release pull request, as the person's own act is judged by."""
    return _shown(_state(connection, org, number), now)


def admit_own(
    connection: Connection, scope: Scope, wg: UUID, release: Release, given: personal.Given, *, merged: str | None
) -> personal.Admitted:
    """The person's own act an approval of `release` carries, judged as the page shows it (`own`); `merged` the merge
    commit of a release that was merged on GitHub."""
    judged = Judged(None, (personal.ON_GITHUB,))
    if merged is None:
        found = exception.read(connection, scope.org, release.pull, scope.now, wg)
        shown = shown_of(connection, scope.org, release.pull, scope.now)
        draft = personal.drafted(connection, scope.org, release.pull)
        judged = personal.conditions(connection, scope.org, shown, found, draft=draft)
    return personal.admit(connection, scope, judged, given, merged=merged, wg=wg)


def _exception(
    connection: Connection, org: UUID, user: UUID, found: exception.Found | None, lock: str | None
) -> dict[str, Any] | None:
    """Whether the asking person may except the open checks: `reason` None, or why not with the names of the `checks`
    GitHub requires; None when something else than nameable checks holds the release."""
    if found is None or not found.open or lock != f"checks_{found.state}":
        return None
    held = exception.withheld(found, admin=_admin(connection, org, user))
    return {"reason": None, "checks": []} if held is None else {"reason": held[0], "checks": list(held[1])}


def _pulls(connection: Connection, repo: UUID, numbers: Sequence[int]) -> list[dict[str, Any]]:
    """The pull requests of `numbers` with the titles the hub keeps."""
    titles: dict[int, str] = {}
    if numbers:
        titles = {int(n): str(title) for n, title in connection.execute(TITLES, (repo, list(numbers))).fetchall()}
    return [{"number": int(n), "title": titles.get(int(n))} for n in numbers]


def _checks(items: Iterable[exception.Check]) -> list[dict[str, Any]]:
    return [{"name": item.name, "state": item.state, "run": item.run} for item in items]


def _brings(connection: Connection, row: tuple[Any, ...], ask: parts.Asked | None) -> dict[str, Any]:
    """What the release brings, whole or its lists in short with their totals; `row` is of the current pair."""
    names = [list(row[13].get(series, [])) for series in SERIES]
    switches = list(row[14])
    found: dict[str, Any] = {
        "pulls": _pulls(connection, row[0], row[11]),
        "pulls_total": int(row[12]),
        "migrations": [{"series": series, "names": listed} for series, listed in zip(SERIES, names, strict=True)],
        "switches": switches,
    }
    if ask is not None:
        found["migrations_total"] = sum(len(listed) for listed in names)
        for item, listed in zip(found["migrations"], parts.short(names, ask.limit), strict=True):
            item["total"], item["names"] = len(item["names"]), listed
        found["switches_total"], found["switches"] = len(switches), switches[: ask.limit]
    return found


def _confirmed(
    connection: Connection,
    scope: Scope,
    number: int,
    row: tuple[Any, ...],
    found: exception.Found | None,
    *,
    wg: UUID,
    conditions: int | None = None,
) -> dict[str, Any]:
    """What a person confirms with the approval, whole: the one state of the checks, the open ones an exception names,
    whether the person may give one, the lock - the same judgement as `admit`, over every check - and the person's own
    act as the job `personacts.offers` stored it, with `conditions` only so many of its conditions and their stored
    number."""
    lock = _held(connection, scope.org, row, found, scope.now) or exception.refusal(found)
    return {
        "checks_state": exception.UNREAD if found is None else found.state,
        "open": [] if found is None else list(found.names),
        "exception": _exception(connection, scope.org, scope.person, found, lock),
        "lock": lock,
        "own": personal.offered(connection, scope, number, wg=wg, first=conditions),
    }


def _shortened(answer: dict[str, Any], found: exception.Found | None, limit: int) -> dict[str, Any]:
    """The answer with its checks in short, and how many there are, did not pass, an exception has to name and GitHub
    requires (`exception.checks_total`)."""
    held = answer["exception"]
    return {
        **answer,
        "checks": [] if found is None else _checks(exception.shown(found, limit)),
        "open": answer["open"][:limit],
        "exception": held and {**held, "checks": held["checks"][:limit], "checks_total": len(held["checks"])},
        "checks_total": 0 if found is None else len(found.checks),
        "checks_not_passed": 0 if found is None else exception.not_passed(found.checks),
        "open_total": len(answer["open"]),
    }


def _checks_page(found: exception.Found | None, ask: parts.Asked) -> dict[str, Any]:
    """One page of every check of the head as they are now."""
    checks = () if found is None else found.checks
    shown, following = parts.page(((parts.key(exception.rank(item), item.name), item) for item in checks), ask)
    return {"part": parts.CHECKS, "checks": _checks(shown), "total": len(checks), "next_before": following}


def _page(connection: Connection, row: tuple[Any, ...], ask: parts.Asked) -> dict[str, Any]:
    """One page of the list `ask.part` of what the release brings, its `total` and `next_before`; all three null for
    what the hub has not read of the current pair."""
    listed: Any = None
    total: int | None = None
    following: str | None = None
    if _current(row) and ask.part == parts.PULLS:
        numbers = [int(n) for n in row[11]]
        # the newest first: the key ascends where the number falls
        page, following = parts.page(((parts.key(0, f"{NUMBERS - n:010d}"), n) for n in numbers), ask)
        listed, total = _pulls(connection, row[0], page), int(row[12])
    elif _current(row) and ask.part == parts.MIGRATIONS:
        names = [(rank, name) for rank, series in enumerate(SERIES) for name in row[13].get(series, [])]
        shown_names, following = parts.page(((parts.key(*item), item) for item in names), ask)
        listed = [
            {"series": series, "names": [name for at, name in shown_names if at == rank]}
            for rank, series in enumerate(SERIES)
        ]
        total = len(names)
    elif _current(row):
        listed, following = parts.page(((parts.key(0, name), name) for name in row[14]), ask)
        total = len(row[14])
    return {"part": ask.part, str(ask.part): listed, "total": total, "next_before": following}


def view(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    repo: str,
    number: int,
    now: datetime,
    ask: parts.Asked | None = None,
    conditions: int | None = None,
) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/release-overview?repo=&number=&part=&before=&limit=&conditions=` (`wg:read`, module
    docstring)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    if not governs(repo, BRANCH):
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    org = cast(UUID, rights.wg_org(connection, wg))
    shown = SHOWN_PULLS if ask is None else ask.limit if ask.part is None else KEPT_PULLS
    row = _state(connection, org, number, shown)
    if row is None or (row[2], row[3]) != (BRANCH, HEAD_BRANCH):
        raise HubError("not_found")
    current = _current(row)
    pair = {"pull": number, "head": row[4], "base": row[6], "read_at": format_time(row[15]) if current else None}
    if ask is not None and ask.part not in (None, parts.CHECKS):
        return {**pair, **_page(connection, row, ask)}
    found = exception.read(connection, org, number, now, wg)
    confirmed = _confirmed(connection, Scope(user, org, now), number, row, found, wg=wg, conditions=conditions)
    if ask is not None and ask.part is not None:
        return {**pair, **_checks_page(found, ask), **confirmed}
    unread = dict.fromkeys(("pulls", "pulls_total", "migrations", "switches"))
    if ask is not None:
        unread |= {"migrations_total": None, "switches_total": None}
    answer = {
        **pair,
        **(_brings(connection, row, ask) if current else unread),
        "checks": _checks(() if found is None else found.checks[:SHOWN_CHECKS]),
        **confirmed,
    }
    return answer if ask is None else _shortened(answer, found, ask.limit)


# --- the background read ---


class Guard(Protocol):
    def state(self, now: float) -> str: ...


class App(Protocol):
    """What the job needs of the App client (`agent_hub.pulls.github_app.GitHubApp`)."""

    @property
    def guard(self) -> Guard: ...

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer: ...


@dataclass(frozen=True)
class Brought:
    """What a release brings (`read_one`)."""

    pulls: tuple[int, ...]
    migrations: dict[str, list[str]]
    switches: tuple[str, ...]


class Unread(Exception):
    """A read that gave no overview: its `code`, never a body."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def commits_query(head: str) -> str:
    """The query of one page of the commits `main` does not have, each with its pull requests."""
    if not SHA.fullmatch(head):
        raise ValueError("a commit out of form")
    return (
        "query($owner: String!, $name: String!, $after: String) { rateLimit { remaining resetAt }"
        " repository(owner: $owner, name: $name) {"
        f' ref(qualifiedName: "refs/heads/{BRANCH}") {{ target {{ oid }} compare(headRef: "{head}") {{'
        " commits(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes {"
        " associatedPullRequests(first: 5) { nodes { number state headRefName baseRepository { nameWithOwner } } }"
        " } } } } } }"
    )


def files_query(head: str, base: str) -> str:
    """The query of the names of the migrations and of the feature switches at both commits."""
    if not SHA.fullmatch(head) or not SHA.fullmatch(base):
        raise ValueError("a commit out of form")
    parts = []
    for side, sha in (("head", head), ("base", base)):
        blob = "{ ... on Blob { text isTruncated } }"
        parts.append(f'{side}_switches: object(expression: "{sha}:{FEATURES}") {blob}')
        parts += [
            f'{side}_{name}: object(expression: "{sha}:{path}") {{ ... on Tree {{ entries {{ name }} }} }}'
            for name, path in SERIES.items()
        ]
    return (
        "query($owner: String!, $name: String!) { rateLimit { remaining resetAt }"
        f" repository(owner: $owner, name: $name) {{ {' '.join(parts)} }} }}"
    )


def _node(value: Any, *names: str) -> Any:
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def pulls_of(nodes: Any) -> set[int]:
    """The merged pull requests of this repository the commits of one page belong to; a release pull request itself
    (`staging`, or `develop` into `staging`) is no change of its own."""
    if not isinstance(nodes, list):
        raise Unread("invalid_answer")
    found: set[int] = set()
    for commit in nodes:
        for pull in _node(commit, "associatedPullRequests", "nodes") or []:
            own = governs(str(_node(pull, "baseRepository", "nameWithOwner")), BRANCH)
            if own and _node(pull, "state") == "MERGED" and _node(pull, "headRefName") not in RELEASE_HEADS:
                number = _node(pull, "number")
                if type(number) is int and number > 0:
                    found.add(number)
    return found


def switches_of(blob: Any) -> frozenset[str]:
    """The switches that are on in production in one version of `FEATURES`; none for a commit without the file."""
    if blob is None:
        return frozenset()
    text = _node(blob, "text")
    if not isinstance(text, str) or _node(blob, "isTruncated") is not False:
        raise Unread("invalid_answer")
    try:
        listed = _node(json.loads(text), "features")
    except ValueError:
        raise Unread("invalid_answer") from None
    if not isinstance(listed, dict):
        raise Unread("invalid_answer")
    return frozenset(str(name) for name, item in listed.items() if _node(item, "environments", "prd") is True)


def names_of(tree: Any) -> frozenset[str]:
    """The migrations of one directory, their file names without `.sql`; none for a commit without it."""
    if tree is None:
        return frozenset()
    entries = _node(tree, "entries")
    if not isinstance(entries, list):
        raise Unread("invalid_answer")
    names = [_node(entry, "name") for entry in entries]
    return frozenset(name.removesuffix(".sql") for name in names if isinstance(name, str) and name.endswith(".sql"))


async def _asked(app: App, query: str, **variables: Any) -> dict[str, Any]:
    owner, name = repo_now().split("/", 1)
    answer = await app.graphql(query, {"owner": owner, "name": name, **variables})
    repository = answer.data.get("repository")
    if answer.issues or not isinstance(repository, dict):
        raise Unread("graphql_error")
    return repository


async def read_one(app: App, head: str, base: str) -> Brought:
    """What `head` brings to `main` at exactly `base` (module docstring); `moved` when `main` is elsewhere."""
    numbers: set[int] = set()
    after: str | None = None
    for _page in range(PAGES):
        ref = _node(await _asked(app, commits_query(head), after=after), "ref")
        if _node(ref, "target", "oid") != base:
            raise Unread("moved")
        commits = _node(ref, "compare", "commits")
        numbers |= pulls_of(_node(commits, "nodes"))
        if _node(commits, "pageInfo", "hasNextPage") is not True:
            break
        after = _node(commits, "pageInfo", "endCursor")
    else:
        raise Unread("too_many_commits")
    files = await _asked(app, files_query(head, base))
    if files.get("head_switches") is None or any(files.get(f"head_{name}") is None for name in SERIES):
        raise Unread("invalid_answer")
    return Brought(
        tuple(sorted(numbers, reverse=True)),
        {name: sorted(names_of(files[f"head_{name}"]) - names_of(files.get(f"base_{name}"))) for name in SERIES},
        tuple(sorted(switches_of(files["head_switches"]) - switches_of(files.get("base_switches")))),
    )


def due(connection: Connection, org: UUID, number: int, now: datetime) -> tuple[str, str] | None:
    """The pair of head and base of a release pull request to read now, None when the kept overview is of it, its
    facts are not fresh or its last read failed less than `RETRY` ago."""
    params = {"org": org, "number": number, "fresh": now - facts.MAX_AGE, "retry": now - RETRY}
    row = connection.execute(_DUE, params).fetchone()
    return None if row is None else (str(row[2]), str(row[3]))


def keep(connection: Connection, pull: tuple[UUID, int], pair: tuple[str, str], found: Brought, now: datetime) -> None:
    """Keep what `pull` (organization, number) brings with exactly `pair` (head, head of `main`)."""
    connection.execute(
        _KEEP,
        {
            "org": pull[0],
            "number": pull[1],
            "head": pair[0],
            "base": pair[1],
            "pulls": list(found.pulls[:KEPT_PULLS]),
            "total": len(found.pulls),
            "migrations": json.dumps(found.migrations),
            "switches": list(found.switches),
            "now": now,
        },
    )


@dataclass
class _Process:
    """The App client, its scope and the event loop of this hub process (as `glance.check` keeps its own)."""

    app: GitHubApp | None = None
    scope: github_access.Scope | None = None
    made: bool = False
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)


PROCESS = _Process()


def app_of(context: Any) -> GitHubApp | None:
    """The reader App client of this process; asked again while the one App's key has not arrived."""
    if not PROCESS.made or (PROCESS.app is None and getattr(context.config, "dfx_app", None) is not None):
        PROCESS.app = named(reader_app_of(context.config), etag_figures.OVERVIEW)
        PROCESS.scope = github_access.scope_of(context)
        PROCESS.made = True
    return PROCESS.app


def run_pass(
    pool: Any,
    clock: Callable[[], datetime],
    app: App,
    pulls: Sequence[tuple[UUID, int]],
    run: Callable[[Any], Brought],
) -> int:
    """Read and keep the overview of every due pull request of `pulls` (module docstring); the number read. The guard
    is asked before each, and a refusal of GitHub's rate limit ends the pass."""
    read = 0
    for org, number in pulls:
        with transaction(pool) as connection:
            pair = due(connection, org, number, clock())
        if pair is None:
            continue
        if app.guard.state(clock().timestamp()) != "ok":
            LOG.info("release.overview yields: the GitHub App's budget is below its slow mark")
            break
        try:
            found = run(read_one(app, *pair))
        except (Unread, GitHubAppError) as error:
            with transaction(pool) as connection:
                connection.execute(_FAILED, {"org": org, "number": number, "code": error.code, "now": clock()})
            LOG.warning("release.overview read failed number=%d code=%s", number, error.code)
            continue
        with transaction(pool) as connection:
            keep(connection, (org, number), pair, found, clock())
        read += 1
    return read


def collect(context: Any) -> int:
    """The job `release.overview`: one pass in one hub process at a time, nothing while the feature is off or without
    an App client."""
    if not context.config.features.enabled(MERGE_REQUESTS):
        return 0
    app = app_of(context)
    if app is None:
        return 0
    scope = PROCESS.scope
    with context.pool.connection() as connection:
        locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        if locked is None or not locked[0]:
            return 0
        try:
            pulls = [] if scope is None else facts.open_pulls(connection, [scope.org_id])
            if scope is None or not pulls:
                return 0
            scope.refresh_installed()
            scope.refresh(connection)
            permitted = [(org, number) for org, number in pulls if scope.permits(org, repo_now())]
            run = PROCESS.loop.run_until_complete
            read = run_pass(context.pool, context.clock, app, permitted, run)
            rules.run_pass(context.pool, context.clock, app.guard, AppRead(app, context.clock), permitted, run=run)
        finally:  # a failed unlock closes the connection, so the lock never stays on a pooled one
            advisory.unlock(
                connection, "SELECT pg_advisory_unlock(%s)", (LOCK_KEY,), key=LOCK_KEY, owner="release.overview"
            )
    if read:
        LOG.info("release.overview read=%d", read)
    return read
