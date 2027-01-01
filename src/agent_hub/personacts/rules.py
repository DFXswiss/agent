"""The release of a pull request that changes rules documents (ADR-4767; `agent_hub.automerge.rulesrelease`).

`release` stores, in the caller's transaction, that a person releases exactly one pull request at exactly one head
(`POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release`). The person is always the signed-in user of the
request - in their browser, through their own local agent or through their hosted orchestrator -, never a name the
request carries. An agent that acts as a session releases nothing (`403 mode_needs_instruction`, the caller's check).

It is refused with `409 conflict` and a reason, in this order:

- `pull_unknown`, `not_open`: the hub keeps no open pull request of that number in a listed core repository.
- `stale_head`: its head is another one than the one released.
- `account_unknown`, `account_unconfirmed`: the person connected no GitHub account, or GitHub has not named it for their
  own record yet (`rights`).
- `right_unread`, `right_missing`: the hub has no read of their right in the repository within `rights.MAX_AGE`, or
  GitHub gives them less than `admin`. The role in the organization of the platform plays no part.
- `facts_missing`: the hub does not know the changed files of exactly this head: it has not read them yet, or could not
  read all of them, as with the 3,000 or more files of which GitHub lists no more.
- `rules_mixed`: the head changes other files too; no release helps.
- `rules_unchanged`: the head changes no rules document, so there is nothing to release.

A draft may be released: a release counts for its head, not for a state. The same release again changes nothing. A row
is never changed or deleted; a new head ends what it counts for. It lifts `rules_release`, `not_admin` and
`not_eligible` for its head (`rulesrelease.LIFTED`): reviews, checks and every other condition hold the merge as before.
No request reads GitHub (E-93).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge.rules.paths import RULES_MIXED, RULES_NONE, RULES_ONLY
from agent_hub.automerge.rulesrelease import MIXED
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.personacts import rights
from agent_hub.requests import store as device_requests

Connection = psycopg.Connection[Any]
AUDIT = "pr.rules_release"
NEEDS = "admin"
"""GitHub's role in the repository a release needs."""
_PULL = (
    "SELECT r.id, p.state, p.head_sha, CASE WHEN f.head_sha = p.head_sha AND f.base_ref = p.base"
    " THEN f.facts ->> 'rules_files' END"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The pull request and what its kept changed files are, each row by its key."""
_KEEP = (
    "INSERT INTO hub.rules_release (id, org_id, repo_id, number, head_sha, person_id, account_id, role_read_at,"
    " agent_id, session_id, released_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (repo_id, number, head_sha, account_id, person_id) DO NOTHING RETURNING id"
)
_KEPT = (
    "SELECT released_at FROM hub.rules_release WHERE repo_id = %s AND number = %s AND head_sha = %s"
    " AND account_id = %s AND person_id = %s"
)


def _refused(reason: str) -> HubError:
    return HubError("conflict", detail={"reason": reason})


def _files(kind: str | None) -> None:
    """Refuse a head that is no change of rules documents alone (module docstring)."""
    if kind == RULES_ONLY:
        return
    raise _refused({RULES_MIXED: MIXED, RULES_NONE: "rules_unchanged"}.get(str(kind), "facts_missing"))


def release(
    connection: Connection,
    *,
    person: UUID,
    org: UUID,
    repo: str,
    number: int,
    head: str,
    agent: UUID | None,
    session: UUID | None,
    now: datetime,
) -> tuple[UUID, dict[str, Any]]:
    """Store the release of the pull request `number` of `repo` (lower case) at `head` by `person`, passed on by
    `agent` of `session` where there is one; the repository's row ID and the answer. The person's record and account
    stay as they are until the commit (`rights`, "Held")."""
    device_requests.lock_user(connection, person)
    rights.hold(connection, person)
    found = connection.execute(_PULL, {"org": org, "repo": repo, "number": number}).fetchone()
    if found is None:
        raise _refused("pull_unknown")
    repo_id, state, present, kind = found
    if state != "open":
        raise _refused("not_open")
    if present != head:
        raise _refused("stale_head")
    right = rights.of(connection, person, org, repo, now)
    if right.account is None or not right.confirmed:
        raise _refused(rights.UNNAMED if right.account is None else rights.UNCONFIRMED)
    refusal = right.refusal(NEEDS)
    if refusal is not None or right.read_at is None:
        raise _refused(refusal or rights.UNREAD)
    _files(kind)
    key = (repo_id, number, head, right.account, person)
    ident = uuid7(int(now.timestamp() * 1000))
    values = (ident, org, repo_id, number, head, person, right.account, right.read_at, agent, session, now)
    if connection.execute(_KEEP, values).fetchone() is None:
        unchanged()
        kept = connection.execute(_KEPT, key).fetchone()
        return repo_id, answer(number, head, now if kept is None else kept[0])
    append_audit(  # last: it holds the audit lock until the commit
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=person,
            action=AUDIT,
            result="ok",
            org_id=org,
            target_kind="repo",
            target_id=str(repo_id),
            detail={
                "pull": number,
                "head": head,
                "role": right.role,
                "role_read_at": format_time(right.read_at),
                "agent_id": None if agent is None else str(agent),
                "session_id": None if session is None else str(session),
            },
        ),
    )
    return repo_id, answer(number, head, now)


def answer(number: int, head: str, at: datetime) -> dict[str, Any]:
    """A kept release as the route and the operation (`agent_hub.personacts.rulesops`) answer it."""
    return {"release": {"number": number, "head_sha": head, "released_at": format_time(at)}}
