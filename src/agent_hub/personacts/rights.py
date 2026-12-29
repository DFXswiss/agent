"""The right GitHub gives a person's account in a repository (ADR-3726 points 2 and 5).

- **Named** (`name`, `PUT /v1/me/github-account`): the person's client names the account of the person's own record,
  which the hub cannot open. A name proves nothing: it decides what the page offers.
- **Proven** (`prove`, `POST /v1/device/requests/{id}/github-account`): the person writes their record themselves, so
  the number in it proves nothing either. The central executor asks GitHub whose token it opened (`GET /user`) and names
  that account and the signature of the record. The proof keeps the account, the record's ID and its signature, and
  counts only while all three fit (`LIVE`): the person's account is that one, and their primary `github` record is the
  very one GitHub was asked with. An answer about an earlier record is refused (`RECORD_CHANGED`) and takes nobody's
  place. Before a write the executor names the record again (`proven`). An executor from before names none: the number
  it finds in the record takes the place of the named one (`confirm`), proves nothing and lets nothing be written
  outside the kept repositories (`store.ask`).
- **Ended** by the database, whichever hub writes (migration `20261228231500_person_proof_record`): every write of the
  person's primary `github` record - stored, changed, removed, made primary or not primary any more - clears the proof
  in its own commit, so a record that becomes primary again is proven anew; and so does another account.
- **Held** (`prove`, `hold`, `proven`): whoever stores a proof or decides a write by a proof, an account or a right
  locks the person's present record first and their account after it, both until the transaction ends. A proof takes the
  record for itself, a decision shares it with other decisions, and every write of the record takes it before it clears
  the proof: of a proof, a decision and a write of the record one waits for the other, also while the person has no
  account row yet. That row is nothing to lock then, so who names an account takes the person's row first (`routes`),
  which an order and an approval hold. An act was ordered for a named account, so `proven` and `confirm` find the row.
  One order for everybody: the person's row (`requests.store.lock_user`,
  `credentials.records.lock_owner`), their device requests, the act, the record, the account, the audit. Who needs none
  of the first ones begins further on, and nobody goes back. ADR-3819 lists every pair of writers.
- **An older hub** counts `proven_account`, which names no record. The database keeps that column null whoever writes,
  so an older hub, beside this one or after a rollback, has no proof: it reads, shows and writes no pull request outside
  the kept repositories. It asks for none before a re-run there, as before. ADR-3819 names what each pairing of an
  older hub or executor does ("Consequences").
- **Read in the background** (`run_pass`, the job `personacts.rights`): the collaborators of each coordinated repository
  of the App's organization in which a member named an account, and the role GitHub gives each named one; an account
  GitHub does not list has none (`none`). A failed read leaves the rights to age out. A pass takes the repositories
  whose last read or try is longest ago first, so one that always fails never keeps another from its turn.
- **Used** (`of`): only within `MAX_AGE` of the read. No request reads GitHub (E-93, ADR-1191).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.pulls.github_app import GitHubAppError

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.personacts")
ROLES = ("none", "read", "triage", "write", "maintain", "admin")
"""GitHub's roles in a repository, each with every right of the ones before it."""
PERMISSIONS = {"pull": "read", "triage": "triage", "push": "write", "maintain": "maintain", "admin": "admin"}
"""GitHub's permissions of a collaborator and the role each stands for: a custom role is what it permits."""
MAX_AGE = timedelta(minutes=15)
PAGES = 10
REPOS_PER_PASS = 50
UNNAMED, UNREAD, MISSING = "account_unknown", "right_unread", "right_missing"
UNCONFIRMED = "account_unconfirmed"
UNPROVEN = frozenset({UNNAMED, UNCONFIRMED})
"""Why no right is known or enough."""
AUTHOR, CONFIRMED = ":author", ":confirmed"
"""The marks of a kind of person beside the role (`Right.kind`)."""
RECORD_CHANGED = "credential_changed"
"""The refusal of a proof made with another record than the person's present one."""
_RECORD = "c.kind = 'github' AND c.owner_kind = 'user' AND c.is_primary"
LIVE = (
    "(a.proof_account = a.account_id AND EXISTS (SELECT 1 FROM hub.credential c WHERE c.owner_id = a.user_id"
    f" AND {_RECORD} AND c.id = a.proof_record AND c.sig = a.proof_sig))"
)
"""The account `a` is proven (module docstring), never null while `a` is a row: a proof has all its columns or none."""
_NAME = (
    "INSERT INTO hub.github_account (user_id, account_id, named_at) VALUES (%(user)s, %(account)s, %(now)s)"
    " ON CONFLICT (user_id) DO UPDATE SET account_id = EXCLUDED.account_id, named_at = EXCLUDED.named_at,"
    " confirmed_at = NULL WHERE hub.github_account.account_id <> EXCLUDED.account_id RETURNING account_id"
)
_CONFIRM = (
    "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at) VALUES (%(user)s, %(account)s,"
    " %(now)s, %(now)s) ON CONFLICT (user_id) DO UPDATE SET account_id = EXCLUDED.account_id, named_at ="
    " CASE WHEN hub.github_account.account_id = EXCLUDED.account_id THEN hub.github_account.named_at"
    " ELSE EXCLUDED.named_at END, confirmed_at = EXCLUDED.confirmed_at"
)
"""Another account than the proven one ends the proof with either statement (trigger `github_account_proof`)."""
_PRESENT = f"SELECT c.id FROM hub.credential c WHERE c.owner_id = %(user)s AND {_RECORD} AND c.sig = %(record)s"
"""The person's present record while it is the one with the signature `record`."""
_PROVE = (
    "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at, proof_account, proof_record,"
    " proof_sig) VALUES (%(user)s, %(account)s, %(now)s, %(now)s, %(account)s, %(id)s, %(record)s)"
    " ON CONFLICT (user_id) DO UPDATE SET account_id = EXCLUDED.account_id, named_at ="
    " CASE WHEN hub.github_account.account_id = EXCLUDED.account_id THEN hub.github_account.named_at"
    " ELSE EXCLUDED.named_at END, confirmed_at = EXCLUDED.confirmed_at, proof_account = EXCLUDED.proof_account,"
    " proof_record = EXCLUDED.proof_record, proof_sig = EXCLUDED.proof_sig"
)
_PROVEN = (
    "SELECT a.account_id FROM hub.github_account a WHERE a.user_id = %(user)s AND a.proof_sig = %(record)s"
    f" AND {LIVE} FOR SHARE OF a"
)
_HOLD = (
    f"SELECT 1 FROM hub.credential c WHERE c.owner_id = %(user)s AND {_RECORD} FOR SHARE",
    "SELECT 1 FROM hub.github_account a WHERE a.user_id = %(user)s FOR SHARE",
)
"""The person's present record, then their account (module docstring, "Held")."""
_OF = (
    f"SELECT a.account_id, {LIVE}, g.role, g.read_at"
    " FROM hub.github_account a LEFT JOIN hub.github_right g ON g.account_id = a.account_id"
    " AND g.repo_id = (SELECT r.id FROM hub.core_repo r"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated)"
    " WHERE a.user_id = %(user)s"
)
"""The person's account and its right in one repository, each by its key."""
_REPOS = (
    "WITH named AS (SELECT DISTINCT a.account_id FROM hub.org_member m JOIN hub.github_account a"
    " ON a.user_id = m.principal_id WHERE m.org_id = %(org)s AND m.removed_seq IS NULL)"
    " SELECT r.id, r.full_name, array_agg(n.account_id ORDER BY n.account_id),"
    " CASE WHEN bool_and(g.read_at IS NOT NULL) THEN min(g.read_at) END"
    " FROM hub.core_repo r CROSS JOIN named n"
    " LEFT JOIN hub.github_right g ON g.repo_id = r.id AND g.account_id = n.account_id"
    " WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated GROUP BY r.id, r.full_name"
    " ORDER BY r.full_name"
)
"""The repositories with the accounts the organization's members name now, and when all of them were last read."""
_KEEP = (
    "INSERT INTO hub.github_right (repo_id, account_id, org_id, role, read_at) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (repo_id, account_id) DO UPDATE SET role = EXCLUDED.role, read_at = EXCLUDED.read_at,"
    " expired_at = NULL"
)
_EXPIRE = "UPDATE hub.github_right SET expired_at = %s WHERE expired_at IS NULL AND read_at < %s"
_SHOWN = _OF.replace("g.role, g.read_at", "CASE WHEN g.expired_at IS NULL THEN g.role END, g.read_at")
"""The same row as the pages show it: the job `personacts.settle` marks a right that became too old (`expire`)."""


@dataclass(frozen=True)
class Right:
    """What the hub knows of a person's right in a repository; `role` None with `reason` while it knows none."""

    account: int | None = None
    confirmed: bool = False
    role: str | None = None
    read_at: datetime | None = None
    reason: str | None = UNNAMED

    def allows(self, needed: str) -> bool:
        """The right is known and is `needed` or a higher one."""
        return self.role is not None and ROLES.index(self.role) >= ROLES.index(needed)

    def refusal(self, needed: str) -> str | None:
        """Why the person may not, None when the right is enough."""
        return None if self.allows(needed) else self.reason or MISSING

    @property
    def kind(self) -> str:
        """The kind of person the stored offers know (`KINDS`): the role, or why none is known."""
        return self.role or str(self.reason)


def name(connection: Connection, user: UUID, account: int, now: datetime) -> bool:
    """The person's client names the account of the person's record; False when it is the kept one already. The caller
    holds the person's row (module docstring, "Held")."""
    params = {"user": user, "account": account, "now": now}
    return connection.execute(_NAME, params).fetchone() is not None


def confirm(connection: Connection, user: UUID, account: int, now: datetime) -> None:
    """A central executor from before the proof of a record found `account` in the person's record."""
    connection.execute(_CONFIRM, {"user": user, "account": account, "now": now})


def prove(connection: Connection, user: UUID, account: int, record: bytes, now: datetime) -> None:
    """GitHub named `account` for the token of the person's own record with the signature `record`, which the central
    executor opened; `409 conflict` when that is not the person's present record. The record is locked first, for this
    proof alone (module docstring, "Held"). The caller holds no lock of `hub.audit` yet: the writers of a record take
    that one after the record too."""
    params = {"user": user, "account": account, "record": record, "now": now}
    present = connection.execute(f"{_PRESENT} FOR NO KEY UPDATE", params).fetchone()
    if present is None:
        raise HubError("conflict", detail={"reason": RECORD_CHANGED})
    connection.execute(_PROVE, {**params, "id": present[0]})


def proven(connection: Connection, user: UUID, record: bytes) -> int | None:
    """The person's account while it is proven with exactly the record `record` (its signature), else None. Both stay
    locked until the transaction ends (module docstring, "Held")."""
    params = {"user": user, "record": record}
    if connection.execute(f"{_PRESENT} FOR SHARE", params).fetchone() is None:
        return None
    row = connection.execute(_PROVEN, params).fetchone()  # a statement of its own: it sees what the first waited for
    return None if row is None else int(row[0])


def hold(connection: Connection, user: UUID) -> None:
    """Keep the person's present record and their account as they are until the transaction ends (module docstring,
    "Held"). The caller holds the person's row, without which no record of theirs is written and no account is named:
    while they have no account row, a name waits for that row and a proof for the record."""
    for statement in _HOLD:
        connection.execute(statement, {"user": user})


def of(connection: Connection, user: UUID, org: UUID, repo: str, now: datetime) -> Right:
    """The right of the person's account in `repo` (lower case) of the organization."""
    row = connection.execute(_OF, {"user": user, "org": org, "repo": repo}).fetchone()
    if row is None:
        return Right()
    account, confirmed, role, read_at = row
    if read_at is None or read_at < now - MAX_AGE:
        return Right(int(account), bool(confirmed), reason=UNREAD)
    return Right(int(account), bool(confirmed), str(role), read_at, None)


def shown(connection: Connection, user: UUID, org: UUID, repo: str) -> Right:
    """The stored right of the person's account as a page shows it (KONZEPT E-101); no write is judged by it."""
    row = connection.execute(_SHOWN, {"user": user, "org": org, "repo": repo}).fetchone()
    if row is None:
        return Right()
    account, confirmed, role, read_at = row
    if role is None:
        return Right(int(account), bool(confirmed), reason=UNREAD)
    return Right(int(account), bool(confirmed), str(role), read_at, None)


def expire(connection: Connection, now: datetime) -> int:
    """Mark every right that is older than `MAX_AGE`; how many."""
    return connection.execute(_EXPIRE, (now, now - MAX_AGE)).rowcount


KINDS = (Right(), Right(0, reason=UNREAD), *(Right(0, role=role, reason=None) for role in ROLES))
"""One right of every kind of person, for the offers stored in advance (`offers`); no account has the number 0."""


def role_of(item: Any) -> tuple[int, str]:
    """The account and the role of one collaborator in GitHub's answer; `ValueError` for another form."""
    held = item.get("permissions") if isinstance(item, dict) else None
    if not isinstance(held, Mapping) or type(item.get("id")) is not int:
        raise ValueError("a collaborator out of form")
    roles = [role for permission, role in PERMISSIONS.items() if held.get(permission) is True]
    return int(item["id"]), max(roles, key=ROLES.index, default="none")


async def read(github: Any, repo: str) -> dict[int, str]:
    """The role of every collaborator of `repo`; `GitHubAppError` when the answer does not read or is out of form."""
    items = await github.items(f"/repos/{repo}/collaborators", max_pages=PAGES)
    found: dict[int, str] | None = None
    try:
        found = dict(role_of(item) for item in items)
    except ValueError:
        LOG.warning("personacts.rights: a list of collaborators is out of form")
    if found is None:
        raise GitHubAppError("invalid_answer")
    return found


def run_pass(
    pool: Any,
    clock: Callable[[], datetime],
    guard: Any,
    github: Any,
    org: UUID,
    *,
    permitted: Callable[[str], bool],
    run: Callable[[Any], dict[int, str]],
    tried: dict[UUID, datetime] | None = None,
) -> int:
    """Read and keep the rights of the named accounts in every repository of `org` (module docstring); the number of
    repositories read. The pass ends while the App's budget is low. `tried` keeps when each repository was last
    asked for, the caller's from pass to pass."""
    asked_at = {} if tried is None else tried
    with transaction(pool) as connection:
        rows = connection.execute(_REPOS, {"org": org}).fetchall()
    done = 0
    never = datetime.min.replace(tzinfo=UTC)
    due = [row for row in rows if permitted(str(row[1]))]
    due.sort(key=lambda row: max(row[3] or never, asked_at.get(row[0], never)))
    for repo_id, repo, accounts, _read_at in due[:REPOS_PER_PASS]:
        if guard.state(clock().timestamp()) != "ok":
            break
        asked = asked_at[repo_id] = clock()  # the age counts from before the request
        try:
            roles = run(read(github, str(repo)))
        except GitHubAppError as error:
            LOG.warning("personacts.rights read failed code=%s", error.code)
            continue
        with transaction(pool) as connection:
            for account in cast(list[int], accounts):
                connection.execute(_KEEP, (repo_id, account, org, roles.get(int(account), "none"), asked))
        done += 1
    return done
