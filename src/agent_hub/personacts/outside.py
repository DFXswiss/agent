"""The pull requests of repositories the hub does not keep, for the acts of a person (ADR-3819, "Every repository").

The hub's reader keeps the pull requests of the coordinated repositories only. For any other repository the platform's
GitHub connection reaches, a person names the pull request, and the hub reads it once in the background:

- **Named** (`name`, `POST /v1/orgs/{org}/person-pulls`): the person's own row of `hub.person_pull` waits for a read.
  Naming it again asks for a new read, at most one in `AGAIN`. No request reads GitHub (E-93, ADR-1191).
- **Only for a proven account** (`rights.LIVE`). The number of anybody's account is public, and naming one proves
  nothing, so nothing is read, and nothing that was read is shown, unless GitHub itself named the person's present
  account for the token of the record they have connected now. Until then every pull request looks the same: asked for,
  and not read.
- **Read again for another account** (`_ANEW`): what a person named within `rights.MAX_AGE` before GitHub named their
  account, and was not read for that account, waits for a new read. The job marks the rows (`refresh`), and the page
  says so once it did: the request that proves the account writes none of them. A client that names the pull request
  again after the proof has it wait at once.
- **Read** (`run_pass`, the job `personacts.pulls`): the pull request - state, draft, base, head, node ID, conflict and
  GitHub's own word on the merge (`mergeable_state`) -, the merge methods its repository allows and those of them a rule
  of its base excludes (`methods_of`), and the role GitHub gives the person's account, with the hub's read access.
  `outcome` is `read`, `unread` (GitHub did not answer) or `unknown`: GitHub shows the hub no such pull request, the
  connection does not reach the repository, or it is private and the account may not read it. These three are told
  apart nowhere, so nobody learns from it that a private repository exists.
- **Shown as stored** (rule E-101): the job judges the acts of what it read and stores them with the row, and
  `refresh` stores what changes without a read: a read nobody made within `WAITS`, an account GitHub named since, a
  right older than `rights.MAX_AGE` and the organization's freeze. The page selects them.
- **Used** (`of`): the facts and the right, for the person who named it alone, and only for the account they were read
  for. A repository the hub keeps is never judged from here. The write is judged from a read no older than `FRESH`:
  GitHub's merge pins the head and not the base, so an older read is repeated first (`store.ask`).

An act pins the base and the head of this read, and GitHub judges the write. The platform has no condition of its own
there but the organization's merge freeze; what GitHub's rules hold is named as a warning the person confirms, and so
is a word GitHub did not say (`UNREAD_RULES`): it names none for a draft. Nothing is written on a pull request into
`main`, `master` or `staging` there (`outside_merge.released`): the hub cannot tell what a release of such a
repository needs. The one exception is a repository that has no release path and takes every change on that branch
(`working_base`, ADR-4749): there such a base is the working branch, and no release.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast
from urllib.parse import quote
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge import conditions
from agent_hub.automerge.hubfacts import computed, merge_methods
from agent_hub.automerge.rules.methods import METHODS, QUEUE_RULE
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.operations.releases import RELEASE_HEADS
from agent_hub.personacts import rights
from agent_hub.pulls.github_app import GitHubAppError

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.personacts")
READ, UNKNOWN, UNREAD = "read", "unknown", "unread"
RELEASE_BASE = "release_base"
"""The refusal of every act on a pull request into a release base (`records.outside_merge.released`)."""
UNREAD_RULES = "github_unread"
"""The condition of a merge whose rules at GitHub the hub could not read: the person decides knowing that."""
RULES_READ = frozenset({"clean", "unstable", "has_hooks", "blocked", "behind", "dirty"})
"""GitHub's words that say whether one of its rules holds the merge; `draft` and `unknown` do not."""
AGAIN = timedelta(seconds=10)
"""How soon after a read the same person may ask for the next one."""
WAITS = timedelta(minutes=5)
"""How long a page says that a read is awaited; after it nobody reads (no GitHub connection), and the row says so."""
FRESH = timedelta(seconds=30)
"""How old the read an act is written from may be."""
OPEN_ROWS = 100
"""The pull requests one person may have waiting for a read at a time."""
REFRESH_ROWS = 100
"""The rows one pass of `refresh` judges again, and those it marks for another account."""
PROVEN_WITHIN = timedelta(days=1)
"""The proofs a pass of `refresh` looks at: far longer than the job ever pauses, so none is missed."""
PER_PASS = 10
"""The reads of one pass."""
LOOK = 100
"""The waiting rows one statement of `due` selects."""
RETRY = frozenset({"throttled", "rate_limited"})
"""A refusal of GitHub that ends the pass: the rows stay due."""
GONE = frozenset({"not_found", "forbidden"})
PATH_BRANCHES = RELEASE_HEADS[:-1]
"""The branches of the release path before its last one (`operations.releases`): a repository that has one of them works
there, and its `main` or `master` is a release base (`working_base`)."""
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_NODE = re.compile(r"[A-Za-z0-9_=+/-]{1,128}")
_WORD = re.compile(r"[a-z_]{1,40}")
_KEPT_REPO = (
    "SELECT 1 FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL"
    " AND r.coordinated"
)
_WAITING = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.person_pull WHERE person_id = %(person)s AND waiting"
    " AND asked_at > %(waits)s LIMIT %(limit)s) w"
)
_PROVEN = f"(SELECT a.account_id FROM hub.github_account a WHERE a.user_id = p.person_id AND {rights.LIVE})"
_NAME = (
    "INSERT INTO hub.person_pull AS p (person_id, org_id, repo, number, asked_at) VALUES (%(person)s, %(org)s,"
    " %(repo)s, %(number)s, %(now)s) ON CONFLICT (person_id, org_id, repo, number) DO UPDATE SET"
    " asked_at = EXCLUDED.asked_at, waiting = true WHERE p.asked_at < %(again)s"
    f" OR (NOT p.waiting AND p.account_id IS DISTINCT FROM {_PROVEN})"
)
"""Name a pull request; a row asked for within `AGAIN` keeps its time, so a page that asks twice causes one read, unless
nothing was read for the person's present account and nothing waits."""
_ANEW = (
    f"a.user_id = p.person_id AND {rights.LIVE} AND p.account_id IS DISTINCT FROM a.account_id"
    " AND p.asked_at < a.confirmed_at AND p.asked_at > a.confirmed_at - %(age)s"
)
"""The pull request `p` was named before GitHub named the account `a` of its person, and not read for that one."""
_AGAIN = (
    "UPDATE hub.person_pull q SET asked_at = %(now)s, waiting = true FROM (SELECT p.person_id, p.org_id, p.repo,"
    " p.number FROM hub.github_account a JOIN hub.person_pull p ON p.person_id = a.user_id"
    f" WHERE a.confirmed_at > %(proven)s AND NOT p.waiting AND {_ANEW} LIMIT %(limit)s FOR UPDATE OF p SKIP LOCKED) l"
    " WHERE q.person_id = l.person_id AND q.org_id = l.org_id AND q.repo = l.repo AND q.number = l.number"
)
"""Such rows wait for a read again; each once per proof, because it is asked for after that proof then."""
_MOVED = (
    "UPDATE hub.person_pull SET asked_at = %(now)s, waiting = true WHERE person_id = %(person)s AND org_id = %(org)s"
    " AND repo = %(repo)s AND number = %(number)s"
)
_FACTS = "state, draft, base, head, head_sha, node_id, conflict, word, author_id, methods, method, ruled, working_base"
_COLUMNS = f"asked_at, read_at, outcome, account_id, role, waiting, stale, frozen, acts, {_FACTS}"
_FROZEN = "COALESCE((SELECT z.frozen FROM hub.merge_freeze z WHERE z.org_id = p.org_id), false)"
_OF = (
    f"SELECT {_COLUMNS}, {_FROZEN}, {_PROVEN} FROM hub.person_pull p WHERE person_id = %(person)s"
    f" AND org_id = %(org)s AND repo = %(repo)s AND number = %(number)s AND NOT EXISTS ({_KEPT_REPO})"
)
_DUE = (
    "SELECT p.asked_at, p.person_id, p.org_id, p.repo, p.number, a.account_id FROM hub.person_pull p"
    f" JOIN hub.github_account a ON a.user_id = p.person_id AND {rights.LIVE}"
    " WHERE p.waiting AND (p.asked_at, p.person_id, p.org_id, p.repo, p.number)"
    " > (%(asked_at)s, %(person)s, %(org)s, %(repo)s, %(number)s)"
    " ORDER BY p.asked_at, p.person_id, p.org_id, p.repo, p.number LIMIT %(limit)s"
)
"""One page of the rows that wait for a read, after the named one (index `person_pull_due`), each with its person's
account; none for a person whose account is not proven."""
_KEEP = (
    "UPDATE hub.person_pull SET read_at = %(read_at)s, waiting = asked_at > %(read_at)s, stale = false,"
    " outcome = %(outcome)s, account_id = %(account)s, role = %(role)s, state = %(state)s, draft = %(draft)s,"
    " base = %(base)s, head = %(head)s, head_sha = %(head_sha)s, node_id = %(node_id)s, conflict = %(conflict)s,"
    " word = %(word)s, author_id = %(author_id)s, methods = %(methods)s, method = %(method)s, ruled = %(ruled)s,"
    " working_base = %(working_base)s, frozen = %(frozen)s, acts = %(acts)s"
    " WHERE person_id = %(person)s AND org_id = %(org)s AND repo = %(repo)s AND number = %(number)s"
)
_ENDED = (
    "UPDATE hub.person_pull SET waiting = false, outcome = COALESCE(outcome, 'unread')"
    " WHERE waiting AND asked_at <= %(waits)s"
)
"""A read nobody made in time (index `person_pull_due`)."""
_MOVES = (
    f"SELECT p.person_id, p.org_id, p.repo, p.number, {_COLUMNS}, {_FROZEN}, p.account_id FROM hub.person_pull p"
    " WHERE p.outcome = 'read' AND NOT p.stale AND (p.read_at < %(oldest)s"
    f" OR p.frozen IS DISTINCT FROM {_FROZEN}) ORDER BY p.read_at LIMIT %(limit)s"
)
"""The rows whose stored acts no longer say what holds now (index `person_pull_counts`)."""
_JUDGED = (
    "UPDATE hub.person_pull SET stale = %(stale)s, frozen = %(frozen)s, acts = %(acts)s WHERE person_id = %(person)s"
    " AND org_id = %(org)s AND repo = %(repo)s AND number = %(number)s AND read_at = %(read_at)s"
)
FACTS = tuple(name.strip() for name in _FACTS.split(","))
NOTHING: Mapping[str, Any] = dict.fromkeys(FACTS)


@dataclass(frozen=True)
class Named:
    """A row of `_OF`: a pull request a person named, as the hub last read it for that person."""

    asked_at: datetime
    read_at: datetime | None
    outcome: str | None
    account_id: int | None
    role: str | None
    waiting: bool
    stale: bool
    judged_frozen: bool | None
    acts: list[dict[str, Any]] | None
    state: str | None
    draft: bool | None
    base: str | None
    head: str | None
    head_sha: str | None
    node_id: str | None
    conflict: bool | None
    word: str | None
    author_id: int | None
    methods: list[str] | None
    method: str | None
    ruled: list[str] | None
    """Those of `methods` a rule of the base excludes."""
    working_base: str | None
    """The branch the repository works on (`working_base`), read only for a base that is a release base by its name."""
    frozen: bool
    proven: int | None
    """The person's account while it is proven, else None."""

    @property
    def read(self) -> bool:
        """The facts are there."""
        return self.outcome == READ

    def shown(self) -> dict[str, Any]:
        """What the page says of the read itself, as it is stored; `outcome` null while the first one is awaited."""
        return {
            "outcome": self.outcome,
            "waiting": self.waiting,
            "asked_at": format_time(self.asked_at),
            "read_at": None if self.read_at is None else format_time(self.read_at),
            "methods": self.methods,
            "method": self.method,
            "ruled": self.ruled or [],
        }


def _theirs(named: Named) -> Named:
    """The row, without everything that was read for another account than the person's proven one (module docstring):
    a row nobody ever read names no account and holds nothing."""
    if named.account_id is None or named.account_id == named.proven:
        return named
    blank = dict.fromkeys(("read_at", "outcome", "account_id", "role", "acts", *FACTS))
    return replace(named, stale=False, **cast(Any, blank))


def of(connection: Connection, person: UUID, org: UUID, repo: str, number: int) -> Named | None:
    """The person's own row of the pull request, None for one they did not name and for a repository the hub keeps."""
    params = {"person": person, "org": org, "repo": repo, "number": number}
    row = connection.execute(_OF, params).fetchone()
    return None if row is None else _theirs(Named(*row))


def keeps(connection: Connection, org: UUID, repo: str) -> bool:
    """The hub keeps the repository (listed and coordinated)."""
    return connection.execute(_KEPT_REPO, {"org": org, "repo": repo}).fetchone() is not None


def right(named: Named | None, account: rights.Right, now: datetime) -> rights.Right:
    """The right of the person's account (`account`, as `rights.of` names it) in the repository of the read, which
    counts for no other account than the one it was made for."""
    if account.account is None:
        return account
    if not account.confirmed:
        return rights.Right(account.account, reason=rights.UNCONFIRMED)
    theirs = named is not None and named.account_id == account.account
    if named is None or not theirs or named.role is None or named.read_at is None:
        return rights.Right(account.account, account.confirmed, reason=rights.UNREAD)
    if named.read_at < now - rights.MAX_AGE:
        return rights.Right(account.account, account.confirmed, reason=rights.UNREAD)
    return rights.Right(account.account, account.confirmed, named.role, named.read_at, None)


def shown_right(named: Named, account: rights.Right) -> rights.Right:
    """The same for the page: whether the right is too old is stored (`stale`)."""
    counts = named.read_at is not None and not named.stale
    return right(named if counts else None, account, named.read_at or named.asked_at)


def name(connection: Connection, person: UUID, org: UUID, repo: str, number: int, *, now: datetime) -> None:
    """The person asks for a read of the pull request; nothing for a repository the hub keeps, whose reader reads it."""
    params = {"person": person, "org": org, "repo": repo, "number": number, "now": now, "again": now - AGAIN}
    if connection.execute(_KEPT_REPO, params).fetchone() is not None:
        return
    waiting = connection.execute(_WAITING, {**params, "waits": now - WAITS, "limit": OPEN_ROWS}).fetchone()
    if waiting is not None and waiting[0] >= OPEN_ROWS:
        raise HubError("rate_limited")
    connection.execute(_NAME, params)


def moved(connection: Connection, person: UUID, org: UUID, repo: str, number: int, *, now: datetime) -> None:
    """An act of the person ended, or is about to be written: a pull request they named is read anew."""
    connection.execute(_MOVED, {"person": person, "org": org, "repo": repo, "number": number, "now": now})


def anew(now: datetime) -> dict[str, Any]:
    """The parameters of `_AGAIN`."""
    return {"now": now, "proven": now - PROVEN_WITHIN, "age": rights.MAX_AGE, "limit": REFRESH_ROWS}


def awaits(connection: Connection, person: UUID, org: UUID, repo: str, number: int, *, now: datetime) -> bool:
    """Whether an act on the pull request has to wait for a newer read (`FRESH`), which is then asked for: GitHub's
    merge names no base, so the hub judges the base of a read made right before the write."""
    named = of(connection, person, org, repo, number)
    if named is None or named.proven is None or (named.read_at is not None and named.read_at >= now - FRESH):
        return False
    if not named.waiting:
        moved(connection, person, org, repo, number, now=now)
    return True


def chosen(methods: list[str]) -> str | None:
    """The method proposed for a merge: the hub's own order (`automerge.conditions.METHODS`), else what is allowed."""
    return next((item for item in (*conditions.METHODS, *methods) if item in methods), None)


class _Answers:
    """GitHub's answers for the merge methods, each asked for once; without `rules` no rule of a branch counts, so what
    `merge_methods` finds then is what the repository's own settings allow. `queued` once a rule of the branch requires
    the merge queue, which `merge_methods` answers like rules that did not read: with no method."""

    def __init__(self, github: Any) -> None:
        self.github, self.rules, self.queued = github, True, False
        self.answers, self.settings = dict[str, Any](), dict[str, Any]()

    async def get(self, path: str, params: Any = None) -> Any:
        if "/rules/branches/" in path:
            if not self.rules:
                return []
            found = await self.github.get(path, params)
            listed = found if isinstance(found, list) else []
            self.queued = any(isinstance(rule, Mapping) and rule.get("type") == QUEUE_RULE for rule in listed)
            return found
        if path not in self.answers:
            self.answers[path] = await self.github.get(path, params)
        return self.answers[path]

    async def merge_settings(self, repo: str) -> Any:
        if repo not in self.settings:
            if not hasattr(self.github, "merge_settings"):
                raise ValueError("no such answer")
            self.settings[repo] = await self.github.merge_settings(repo)
        return self.settings[repo]


async def methods_of(github: Any, repo: str, base: str) -> dict[str, Any]:
    """What GitHub says of the merge methods, as `_KEEP` takes it: `methods`, those the repository's settings allow,
    `ruled`, those of them the rules of `base` exclude or a merge queue takes the place of, and `method`, the one
    proposed. GitHub refuses the others to everybody and these to whoever may not pass the rule, so only the first ones
    refuse an act (`store.judge`). Rules that did not read exclude them all; while GitHub names no setting, every method
    counts as allowed where a rule names some or requires the merge queue, which excludes every one, and nothing is
    known (null) where no rule does."""
    answers = _Answers(github)
    free = await merge_methods(answers, repo, base)
    answers.rules = False
    methods = await merge_methods(answers, repo, base) or (list(METHODS) if free or answers.queued else [])
    if not methods:
        return {"methods": None, "method": None, "ruled": None}
    return {"methods": methods, "method": chosen(free or methods), "ruled": [i for i in methods if i not in free]}


def _part(value: object, key: str) -> Any:
    return value.get(key) if isinstance(value, Mapping) else None


def _name_of(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value.encode()) <= 255:
        raise ValueError("a branch out of form")
    return value


def facts_of(pull: object) -> tuple[dict[str, Any], bool]:
    """The facts of GitHub's answer and whether the repository is private (anything but an explicit `false` counts as
    private); `ValueError` for another form."""
    if not isinstance(pull, Mapping):
        raise ValueError("a pull request out of form")
    base, head = pull.get("base"), pull.get("head")
    sha, node, draft, state = _part(head, "sha"), pull.get("node_id"), pull.get("draft"), pull.get("state")
    formed = (
        isinstance(sha, str)
        and _SHA.fullmatch(sha) is not None
        and isinstance(node, str)
        and _NODE.fullmatch(node) is not None
        and isinstance(draft, bool)
        and state in ("open", "closed")
    )
    if not formed:
        raise ValueError("a pull request out of form")
    word, author = pull.get("mergeable_state"), _part(pull.get("user"), "id")
    facts = {
        "state": "merged" if pull.get("merged") is True else state,
        "draft": draft,
        "base": _name_of(_part(base, "ref")),
        "head": _name_of(_part(head, "ref")),
        "head_sha": sha,
        "node_id": node,
        "conflict": pull.get("mergeable") is False and word == "dirty",
        "word": word if isinstance(word, str) and _WORD.fullmatch(word) is not None else None,
        "author_id": author if type(author) is int else None,
    }
    return facts, _part(_part(base, "repo"), "private") is not False


async def working_base(github: Any, repo: str, pull: Any) -> str | None:
    """The base of the pull request when it is the branch the repository works on: GitHub names it the default branch,
    and there is no branch of a release path before it (`PATH_BRANCHES`). None for every other base and for anything
    GitHub does not answer, so the base stays what its name says. Only a plain `not_found` shows that a branch does not
    exist, and only after the same read answered for the base itself: GitHub hides from a connection without the right
    to the contents of a repository all its branches alike. Each answer is asked for anew, since the write rests on
    it."""
    base = _part(pull, "base")
    name = _name_of(_part(base, "ref"))
    if _part(_part(base, "repo"), "default_branch") != name:
        return None
    path = f"/repos/{repo}/branches/"
    try:
        if _part(await github.fresh(path + quote(name, safe="")), "name") != name:
            return None
        for other in PATH_BRANCHES:
            try:
                await github.fresh(path + other)
            except GitHubAppError as error:
                if error.code != "not_found":
                    raise
            else:
                return None
    except GitHubAppError as error:
        if error.code in RETRY:
            raise
        LOG.warning("personacts.pulls: the branches did not read code=%s", error.code)
        return None
    return name


async def read(github: Any, repo: str, number: int, account: int) -> dict[str, Any]:
    """The pull request, the role of `account` there, the merge methods and for a release base by its name whether the
    repository works on it, as `_KEEP` takes them; `GitHubAppError` when GitHub does not answer. A list of collaborators
    GitHub does not give leaves the role unread; methods it does not name are not known."""
    from agent_hub.records import outside_merge  # noqa: PLC0415 - it reads the merge rules, which import this package

    path = f"/repos/{repo}/pulls/{number}"
    gone = {**NOTHING, "outcome": UNKNOWN, "account": account, "role": None}
    try:
        pull = await computed(github, path, await github.fresh(path))
        facts, private = facts_of(pull)
    except GitHubAppError as error:
        if error.code in GONE:
            return gone
        raise
    except ValueError:
        LOG.warning("personacts.pulls: a pull request is out of form")
        raise GitHubAppError("invalid_answer") from None
    role = None
    try:
        role = (await rights.read(github, repo)).get(account, "none")
    except GitHubAppError as error:
        if error.code in RETRY:
            raise
        LOG.warning("personacts.pulls: the collaborators did not read code=%s", error.code)
    if private and role in (None, "none"):
        return gone
    allowed = await methods_of(github, repo, quote(facts["base"], safe="/")) if facts["state"] == "open" else {}
    works = await working_base(github, repo, pull) if outside_merge.released(facts["base"]) else None
    return {**NOTHING, **facts, **allowed, "working_base": works, "outcome": READ, "account": account, "role": role}


def after(key: Sequence[Any]) -> dict[str, Any]:
    """The parameters of `_DUE` for the page after the row `key`."""
    return {**dict(zip(("asked_at", "person", "org", "repo", "number"), key, strict=True)), "limit": LOOK}


def due(pool: Any, now: datetime) -> Iterator[tuple[Any, ...]]:
    """The pull requests that wait for a read, the one asked for longest ago first, in pages of `LOOK`: each is one
    range of an index, in a transaction of its own that has ended before a row is used."""
    last: Sequence[Any] = (now - WAITS, UUID(int=0), UUID(int=0), "", 0)
    while True:
        with transaction(pool) as connection:
            rows = connection.execute(_DUE, after(last)).fetchall()
        yield from rows
        if len(rows) < LOOK:
            return
        last = rows[-1][:5]


Judge = Callable[[Named, datetime], list[dict[str, Any]]]
"""The acts the page offers on a read pull request (`store.offered_outside`)."""


def _named(found: Mapping[str, Any], read_at: datetime, frozen: bool) -> Named:
    """What was just read, in the form of a row."""
    return Named(
        asked_at=read_at,
        read_at=read_at,
        outcome=found["outcome"],
        account_id=found["account"],
        role=found["role"],
        waiting=False,
        stale=False,
        judged_frozen=frozen,
        acts=None,
        frozen=frozen,
        proven=found["account"],
        **{name: found[name] for name in FACTS},
    )


def keep(
    connection: Connection, key: Mapping[str, Any], found: Mapping[str, Any], read_at: datetime, judge: Judge
) -> None:
    """Store what a read brought, with the acts the page offers."""
    frozen = acts = None
    if found["outcome"] == READ:
        row = connection.execute(
            f"SELECT {_FROZEN} FROM (SELECT %(org)s::uuid AS org_id) p", {"org": key["org"]}
        ).fetchone()
        frozen = row is not None and bool(row[0])
        acts = Jsonb(judge(_named(found, read_at, frozen), read_at))
    connection.execute(_KEEP, {**found, **key, "read_at": read_at, "frozen": frozen, "acts": acts})


def refresh(pool: Any, now: datetime, judge: Judge) -> int:
    """Store what changes without a read (module docstring, "Shown as stored"); the number of rows judged again."""
    with transaction(pool) as connection:
        connection.execute(_ENDED, {"waits": now - WAITS})
        connection.execute(_AGAIN, anew(now))
        oldest = now - rights.MAX_AGE
        rows = connection.execute(_MOVES, {"oldest": oldest, "limit": REFRESH_ROWS}).fetchall()
        for person, org, repo, number, *columns in rows:
            named = Named(*columns)
            changed = {
                "stale": named.read_at is not None and named.read_at < oldest,
                "frozen": named.frozen,
                "acts": Jsonb(judge(named, now)),
                "read_at": named.read_at,
            }
            connection.execute(_JUDGED, {"person": person, "org": org, "repo": repo, "number": number, **changed})
    return len(rows)


def _answer(run: Callable[[Any], dict[str, Any]], github: Any, repo: str, number: int, account: int) -> dict[str, Any]:
    """What `read` brings. A read GitHub did not answer is made once more at once: an act may wait for it, and it
    waits no longer than `FRESH`."""
    try:
        return run(read(github, repo, number, account))
    except GitHubAppError as error:
        if error.code in RETRY:
            raise
        LOG.warning("personacts.pulls reads again code=%s", error.code)
    return run(read(github, repo, number, account))


def run_pass(
    pool: Any,
    clock: Callable[[], datetime],
    guard: Any,
    github: Any,
    *,
    permitted: Callable[[UUID, str], bool | None],
    run: Callable[[Any], dict[str, Any]],
    judge: Judge,
) -> int:
    """Read the pull requests that wait (module docstring), `PER_PASS` at most; the number of rows kept. `permitted`
    says whether the connection of the organization reaches the repository, None while GitHub has not said so: such a
    row stays due and is passed by, so it holds nobody else's read. The pass ends while the App's budget is low."""
    done = 0
    for _, person, org, repo, number, account in due(pool, clock()):
        if done == PER_PASS:
            break
        reached = permitted(org, str(repo))
        if reached is None:
            continue
        asked = clock()  # the age counts from before the request
        found: dict[str, Any] = {**NOTHING, "outcome": UNKNOWN, "account": account, "role": None}
        if reached:
            if guard.state(asked.timestamp()) != "ok":
                break
            try:
                found = _answer(run, github, str(repo), int(number), account)
            except GitHubAppError as error:
                LOG.warning("personacts.pulls read failed code=%s", error.code)
                if error.code in RETRY:
                    break
                found = {**found, "outcome": UNREAD}
        with transaction(pool) as connection:
            keep(connection, {"person": person, "org": org, "repo": repo, "number": number}, found, asked, judge)
        done += 1
    return done
