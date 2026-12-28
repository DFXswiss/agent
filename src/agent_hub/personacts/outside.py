"""The pull requests of repositories the hub does not keep, for the acts of a person (ADR-3726, "Every repository").

The hub's reader keeps the pull requests of the coordinated repositories only. For any other repository the platform's
GitHub connection reaches, a person names the pull request, and the hub reads it once in the background:

- **Named** (`name`, `POST /v1/orgs/{org}/person-pulls`): the person's own row of `hub.person_pull` waits for a read.
  Naming it again asks for a new read, at most one in `AGAIN`; so does a new name of the person's account
  (`again`). No request reads GitHub (E-93, ADR-1191).
- **Read** (`run_pass`, the job `personacts.pulls`): the pull request - state, draft, base, head, node ID, conflict and
  GitHub's own word on the merge (`mergeable_state`) - and the role GitHub gives the person's account, with the hub's
  read access. `outcome` is `read`, `unread` (GitHub did not answer) or `unknown`: GitHub shows the hub no such pull
  request, the connection does not reach the repository, or it is private and the account may not read it. These three
  are told apart nowhere, so nobody learns from it that a private repository exists.
- **Used** (`of`): the facts and the right, for the person who named it alone. A right counts within `rights.MAX_AGE` of
  the read and only for the account it was read for. A repository the hub keeps is never judged from here.

An act pins the base and the head of this read, and GitHub judges the write. The platform has no condition of its own
there but the organization's merge freeze; what GitHub's rules hold is named as a warning the person confirms, and so
is a word GitHub did not say (`UNREAD_RULES`): it names none for a draft. `main`, `master` and `staging` are no target of
a merge there (`RELEASE_BASES`): the hub cannot tell what a release of such a repository needs.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge.hubfacts import computed
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.personacts import rights
from agent_hub.pulls.github_app import GitHubAppError

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.personacts")
READ, UNKNOWN, UNREAD = "read", "unknown", "unread"
RELEASE_BASES = frozenset({"main", "master", "staging"})
RELEASE_BASE = "release_base"
"""The refusal of a merge into one of them."""
UNREAD_RULES = "github_unread"
"""The condition of a merge whose rules at GitHub the hub could not read: the person decides knowing that."""
RULES_READ = frozenset({"clean", "unstable", "has_hooks", "blocked", "behind", "dirty"})
"""GitHub's words that say whether one of its rules holds the merge; `draft` and `unknown` do not."""
AGAIN = timedelta(seconds=10)
"""How soon after a read the same person may ask for the next one."""
WAITS = timedelta(minutes=5)
"""How long a page says that a read is awaited; after it nobody reads (no GitHub connection), and the row says so."""
OPEN_ROWS = 100
"""The pull requests one person may have waiting for a read at a time."""
PER_PASS = 10
RETRY = frozenset({"throttled", "rate_limited"})
"""A refusal of GitHub that ends the pass: the rows stay due."""
GONE = frozenset({"not_found", "forbidden"})
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_NODE = re.compile(r"[A-Za-z0-9_=+/-]{1,128}")
_WORD = re.compile(r"[a-z_]{1,40}")
_KEPT_REPO = (
    "SELECT 1 FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL"
    " AND r.coordinated"
)
_WAITING = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.person_pull WHERE person_id = %(person)s"
    " AND (read_at IS NULL OR read_at < asked_at) AND asked_at > %(waits)s LIMIT %(limit)s) w"
)
_NAME = (
    "INSERT INTO hub.person_pull (person_id, org_id, repo, number, asked_at) VALUES (%(person)s, %(org)s, %(repo)s,"
    " %(number)s, %(now)s) ON CONFLICT (person_id, org_id, repo, number) DO UPDATE SET asked_at = EXCLUDED.asked_at"
    " WHERE hub.person_pull.asked_at < %(again)s"
)
"""Name a pull request; a row asked for within `AGAIN` keeps its time, so a page that asks twice causes one read."""
_AGAIN = "UPDATE hub.person_pull SET asked_at = %(now)s WHERE person_id = %(person)s AND asked_at > %(since)s"
_MOVED = (
    "UPDATE hub.person_pull SET asked_at = %(now)s WHERE person_id = %(person)s AND org_id = %(org)s"
    " AND repo = %(repo)s AND number = %(number)s"
)
_COLUMNS = (
    "asked_at, read_at, outcome, account_id, role, state, draft, base, head, head_sha, node_id, conflict, word,"
    " author_id"
)
_OF = (
    f"SELECT {_COLUMNS}, COALESCE((SELECT z.frozen FROM hub.merge_freeze z WHERE z.org_id = %(org)s), false)"
    " FROM hub.person_pull WHERE person_id = %(person)s AND org_id = %(org)s AND repo = %(repo)s"
    f" AND number = %(number)s AND NOT EXISTS ({_KEPT_REPO})"
)
_DUE = (
    "SELECT p.person_id, p.org_id, p.repo, p.number, (SELECT a.account_id FROM hub.github_account a"
    " WHERE a.user_id = p.person_id) FROM hub.person_pull p WHERE (p.read_at IS NULL OR p.read_at < p.asked_at)"
    " AND p.asked_at > %(waits)s ORDER BY p.asked_at LIMIT %(limit)s"
)
"""The rows that wait for a read (index `person_pull_due`), each with its person's account."""
_KEEP = (
    "UPDATE hub.person_pull SET read_at = %(read_at)s, outcome = %(outcome)s, account_id = %(account)s,"
    " role = %(role)s, state = %(state)s, draft = %(draft)s, base = %(base)s, head = %(head)s,"
    " head_sha = %(head_sha)s, node_id = %(node_id)s, conflict = %(conflict)s, word = %(word)s,"
    " author_id = %(author_id)s WHERE person_id = %(person)s AND org_id = %(org)s AND repo = %(repo)s"
    " AND number = %(number)s"
)
FACTS = ("state", "draft", "base", "head", "head_sha", "node_id", "conflict", "word", "author_id")
NOTHING: Mapping[str, Any] = dict.fromkeys(FACTS)


@dataclass(frozen=True)
class Named:
    """A row of `_OF`: a pull request a person named, as the hub last read it for that person."""

    asked_at: datetime
    read_at: datetime | None
    outcome: str | None
    account_id: int | None
    role: str | None
    state: str | None
    draft: bool | None
    base: str | None
    head: str | None
    head_sha: str | None
    node_id: str | None
    conflict: bool | None
    word: str | None
    author_id: int | None
    frozen: bool

    @property
    def read(self) -> bool:
        """The facts are there."""
        return self.outcome == READ

    def shown(self, now: datetime) -> dict[str, Any]:
        """What the page says of the read itself; `outcome` null while the first one is awaited, and `unread` when
        nobody read it within `WAITS`."""
        due = self.read_at is None or self.read_at < self.asked_at
        waiting = due and self.asked_at > now - WAITS
        return {
            "outcome": UNREAD if self.outcome is None and not waiting else self.outcome,
            "waiting": waiting,
            "asked_at": format_time(self.asked_at),
            "read_at": None if self.read_at is None else format_time(self.read_at),
        }


def of(connection: Connection, person: UUID, org: UUID, repo: str, number: int) -> Named | None:
    """The person's own row of the pull request, None for one they did not name and for a repository the hub keeps."""
    row = connection.execute(_OF, {"person": person, "org": org, "repo": repo, "number": number}).fetchone()
    return None if row is None else Named(*row)


def right(named: Named, account: rights.Right, now: datetime) -> rights.Right:
    """The right of the person's account (`account`, as `rights.of` names it) in the repository of the read."""
    if account.account is None:
        return account
    current = named.account_id == account.account and named.read_at is not None
    if not current or named.role is None or named.read_at is None or named.read_at < now - rights.MAX_AGE:
        return rights.Right(account.account, account.confirmed, reason=rights.UNREAD)
    return rights.Right(account.account, account.confirmed, named.role, named.read_at, None)


def name(connection: Connection, person: UUID, org: UUID, repo: str, number: int, now: datetime) -> None:
    """The person asks for a read of the pull request; nothing for a repository the hub keeps, whose reader reads it."""
    params = {"person": person, "org": org, "repo": repo, "number": number, "now": now, "again": now - AGAIN}
    if connection.execute(_KEPT_REPO, params).fetchone() is not None:
        return
    waiting = connection.execute(_WAITING, {**params, "waits": now - WAITS, "limit": OPEN_ROWS}).fetchone()
    if waiting is not None and waiting[0] >= OPEN_ROWS:
        raise HubError("rate_limited")
    connection.execute(_NAME, params)


def moved(connection: Connection, person: UUID, org: UUID, repo: str, number: int, now: datetime) -> None:
    """An act of the person ended, or is about to be written: a pull request they named is read anew."""
    connection.execute(_MOVED, {"person": person, "org": org, "repo": repo, "number": number, "now": now})


def again(connection: Connection, person: UUID, now: datetime) -> None:
    """The person's account changed: every pull request they named lately is read again with it."""
    connection.execute(_AGAIN, {"person": person, "now": now, "since": now - rights.MAX_AGE})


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


async def read(github: Any, repo: str, number: int, account: int | None) -> dict[str, Any]:
    """The pull request and the role of `account` there, as `_KEEP` takes them; `GitHubAppError` when GitHub does not
    answer. A list of collaborators GitHub does not give leaves the role unread."""
    path = f"/repos/{repo}/pulls/{number}"
    gone = {"outcome": UNKNOWN, "account": None, "role": None, **NOTHING}
    try:
        facts, private = facts_of(await computed(github, path, await github.fresh(path)))
    except GitHubAppError as error:
        if error.code in GONE:
            return gone
        raise
    except ValueError:
        LOG.warning("personacts.pulls: a pull request is out of form")
        raise GitHubAppError("invalid_answer") from None
    role = None
    if account is not None:
        try:
            role = (await rights.read(github, repo)).get(account, "none")
        except GitHubAppError as error:
            if error.code in RETRY:
                raise
            LOG.warning("personacts.pulls: the collaborators did not read code=%s", error.code)
    if private and role in (None, "none"):
        return gone
    return {"outcome": READ, "account": account, "role": role, **facts}


def due(pool: Any, now: datetime) -> list[tuple[Any, ...]]:
    """The pull requests that wait for a read, `PER_PASS` at most: one statement on an index of the waiting rows."""
    with transaction(pool) as connection:
        return list(connection.execute(_DUE, {"waits": now - WAITS, "limit": PER_PASS}).fetchall())


def run_pass(
    pool: Any,
    clock: Callable[[], datetime],
    guard: Any,
    github: Any,
    *,
    permitted: Callable[[UUID, str], bool | None],
    run: Callable[[Any], dict[str, Any]],
) -> int:
    """Read every pull request that waits (module docstring); the number of rows kept. `permitted` says whether the
    connection of the organization reaches the repository, None while GitHub has not said so. The pass ends while the
    App's budget is low."""
    done = 0
    for person, org, repo, number, account in due(pool, clock()):
        reached = permitted(org, str(repo))
        if reached is None:
            continue
        asked = clock()  # the age counts from before the request
        found: dict[str, Any] = {"outcome": UNKNOWN, "account": None, "role": None, **NOTHING}
        if reached:
            if guard.state(asked.timestamp()) != "ok":
                break
            try:
                found = run(read(github, str(repo), int(number), account))
            except GitHubAppError as error:
                LOG.warning("personacts.pulls read failed code=%s", error.code)
                if error.code in RETRY:
                    break
                found = {**found, "outcome": UNREAD}
        key = {"person": person, "org": org, "repo": repo, "number": number, "read_at": asked}
        with transaction(pool) as connection:
            connection.execute(_KEEP, {**key, **found})
        done += 1
    return done
