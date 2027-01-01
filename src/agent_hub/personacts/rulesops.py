"""The operation `github.release_rules` of the hosted orchestrator: the release of a pull request that changes rules
documents, passed on for the person whose orchestrator it is (ADR-4767; 03-api.md section 9).

The local agent of a person passes the same release on with `agent-platform pr release-rules`; both end in
`agent_hub.personacts.rules.release`, which decides it. The person is the owner of the orchestrator's task, never a name
the operation carries. Only the main session of a hosted orchestrator may ask (`agents.hosted.is_hosted_session`): every
other session, a subagent of the orchestrator too, is `denied` `rights_denied`, so no session releases its own pull
request, whatever its profile says.

The registration carries `rules_release` (`RulesRelease`): the pull request and the head the person released. The
orchestrator lives in the person's private organization and the repository in another one, so the hub looks for the
repository in the organizations the person belongs to; when several list it, the release names none of them for certain
and is refused (`several_orgs`).

The answer (`ANSWER`) is the stored release, or `{"error": "params_invalid", "reason": ...}` with a reason of
`rules.release`. A repeated registration answers the release as it is kept and writes nothing, also once the hub no
longer coordinates the repository; when none is kept, the first one was refused: `first_refused`.

**Locks.** `rules.release` holds the person's row and account before the audit lock, and a registration takes the audit
lock early: `hold` takes the two before it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, LiteralString
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.agents.hosted import is_hosted_session
from agent_hub.auth.fields import Strict
from agent_hub.errors import HubError
from agent_hub.personacts import rights, rules
from agent_hub.requests import store as device_requests

Connection = psycopg.Connection[Any]
TYPE = "github.release_rules"
FIELD = "rules_release"
"""The field of the registration."""
ANSWER = "rules_release"
"""The field of the hub's answer to an accepted registration."""
RELEASED = "rules.released"
"""The signal after the commit of a release (`agent_hub.automerge.signals`)."""
REPO_RE = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"
SHA_RE = r"^[0-9a-f]{40}([0-9a-f]{24})?$"
_OWNER = "SELECT t.owner_id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"
_ORGS: LiteralString = (
    "SELECT r.org_id FROM hub.org_member m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = %s"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " WHERE m.principal_id = %s AND m.kind = 'user' AND m.removed_seq IS NULL LIMIT 2"
)
"""The organizations of the person that list the repository: their memberships by `org_member_principal`, and in each
the repository by its unique name."""
_KEPT: LiteralString = (
    "SELECT COALESCE(s.released_at, k.released_at) AS at FROM hub.org_member m"
    " JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = %s"
    " JOIN hub.rules_release k ON k.repo_id = r.id AND k.number = %s AND k.head_sha = %s"
    " AND k.person_id = m.principal_id LEFT JOIN hub.rules_release_scope s ON s.release_id = k.id"
    " WHERE m.principal_id = %s AND m.kind = 'user' AND m.removed_seq IS NULL ORDER BY at DESC LIMIT 1"
)
"""The newest kept release of the person for exactly this head, whether the hub still coordinates the repository or not:
a release it accepted stays accepted when the repository is only shown in the overview later."""


class RulesRelease(Strict):
    """`rules_release` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    repo: Annotated[str, Field(pattern=REPO_RE, max_length=140)]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: Annotated[str, Field(pattern=SHA_RE)]


def hold(connection: Connection, operation_type: str, session: UUID) -> None:
    """Before the audit lock of the registration (module docstring, "Locks"): the person's row and account stay as they
    are until the commit. Nothing for every other type and for a session that may not ask."""
    if operation_type != TYPE or not is_hosted_session(connection, session):
        return
    row = connection.execute(_OWNER, (session,)).fetchone()
    if row is not None:
        device_requests.lock_user(connection, row[0])
        rights.hold(connection, row[0])


def refusal(
    connection: Connection, operation_type: str, request: RulesRelease | None, session: UUID
) -> tuple[str, str] | None:
    """A session that is no hosted orchestrator's main session is `denied` `rights_denied`; a registration without its
    field, which a broken runner sends, is `rejected` `params_invalid`."""
    if operation_type != TYPE:
        return None
    if not is_hosted_session(connection, session):
        return "denied", "rights_denied"
    return ("rejected", "params_invalid") if request is None else None


def _refused(reason: object) -> dict[str, Any]:
    return {"error": "params_invalid", "reason": str(reason)}


def order(
    connection: Connection, person: UUID, request: RulesRelease, *, session: UUID, now: datetime
) -> tuple[dict[str, Any], dict[str, UUID] | None]:
    """Store the release of an accepted `github.release_rules`: its answer, and what the signal `RELEASED` names after
    the commit, None for a refused one (module docstring)."""
    repo = request.repo.lower()
    orgs = [row[0] for row in connection.execute(_ORGS, (repo, person)).fetchall()]
    if len(orgs) != 1:
        return _refused("several_orgs" if orgs else "pull_unknown"), None
    try:
        repo_id, answer = rules.release(
            connection,
            person=person,
            org=orgs[0],
            repo=repo,
            number=request.number,
            head=request.head_sha,
            agent=None,
            session=session,
            now=now,
        )
    except HubError as failed:
        if failed.code != "conflict" or not failed.detail:
            raise
        return _refused(failed.detail["reason"]), None
    return answer["release"], {"repo": repo_id, "org": orgs[0]}


def again(
    connection: Connection, operation_type: str, request: RulesRelease | None, session: UUID, *, accepted: bool
) -> dict[str, Any]:
    """The field of the answer of a repeated registration (module docstring), empty for every other type and for one the
    hub did not accept."""
    if operation_type != TYPE or not accepted or request is None:
        return {}
    owner = connection.execute(_OWNER, (session,)).fetchone()
    person = None if owner is None else owner[0]
    row = connection.execute(_KEPT, (request.repo.lower(), request.number, request.head_sha, person)).fetchone()
    if row is None:
        return {ANSWER: _refused("first_refused")}
    return {ANSWER: rules.answer(request.number, request.head_sha, row[0])["release"]}
