"""The operation `ci.rerun` of a session: ended checks of a pull request head run again (ADR-889, addendum of
2026-12-29; 03-api.md section 9).

A session reads the platform's CI checks of a task with `get_task` and names those that run again. Its registration
carries `ci_rerun` (`CiRerun`): the pull request, its head and the names. The hub decides when it accepts the
registration, by the rules of a member's rerun (`store.create` with `rerun`): the task's owner, for whom the session
works, needs write rights in the task's workgroup, as GitHub asks for write access; the pull request is open, linked to
a task of the workgroup or a release of the repository's own branches; no other workgroup is known to bear its checks
(`store`, "A pull request outside the core repositories"); no open rerun of the head names one of the checks; and, for a session alone, each of them ended on the head already. A head the hub does not keep yet waits as in
every start (`agent_hub.cistart.store`). The start's ID is the
operation's ID and its actor the owner; the audit row names the session as well.

The answer (`ANSWER`) is the stored start, or the error of the work as in `agent_hub.records.operations`:
`not_found`, `rights_denied`, or `params_invalid` with the reason `not_open`, `other_workgroup`, `duplicate` or
`not_ended`. A repeated registration answers the start as it stands now and writes nothing; when there is none, the
first registration was refused: `params_invalid`, reason `first_refused`.

The type exists only while `ci_start_action` is on, without which no controller reads a start.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, LiteralString, cast
from uuid import UUID

import psycopg
from pydantic import Field, field_validator

from agent_hub.auth.fields import Strict
from agent_hub.cistart import store
from agent_hub.cistart.models import CHECKS_MAX, CheckName
from agent_hub.errors import HubError
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
TYPE = "ci.rerun"
FIELD = "ci_rerun"
"""The field of the registration."""
ANSWER = "ci_start"
"""The field of the hub's answer to an accepted registration."""
SHOWN = ("id", "repo", "number", "head_sha", "checks", "state", "created_at")
"""What of the start (`store.view`) the session reads."""
REPO_RE = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"
SHA_RE = r"^[0-9a-f]{40}([0-9a-f]{24})?$"
CODES = {"not_found": "not_found", "forbidden": "rights_denied"}
"""The operation's error by the code of a refused start; `conflict` names its reason."""
OF_OPERATION: LiteralString = (
    f"SELECT {store.S_COLUMNS}, p.state, p.head_sha, {store.WAITS}, s.rerun, s.past_review"
    f" FROM hub.ci_start s{store.FACTS} WHERE s.id = %s AND s.wg_id = %s AND s.rerun"
)
"""The rerun of an operation with its pull request's facts, both by key."""


class CiRerun(Strict):
    """`ci_rerun` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    repo: Annotated[str, Field(pattern=REPO_RE, max_length=140)]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: Annotated[str, Field(pattern=SHA_RE)]
    checks: Annotated[list[CheckName], Field(min_length=1, max_length=CHECKS_MAX)]

    @field_validator("checks")
    @classmethod
    def _each_once(cls, checks: list[str]) -> list[str]:
        if len(set(checks)) != len(checks):
            raise ValueError("a check is named once")
        return checks


def refusal(operation_type: str, request: CiRerun | None) -> tuple[str, str] | None:
    """A `ci.rerun` without its field, which an older or broken runner sends, is `rejected` `params_invalid`."""
    return ("rejected", "params_invalid") if operation_type == TYPE and request is None else None


def _shown(start: dict[str, Any]) -> dict[str, Any]:
    return {name: start[name] for name in SHOWN}


def order(
    connection: Connection, task: TaskRow, request: CiRerun, *, operation: UUID, session: UUID, now: datetime
) -> dict[str, Any]:
    """Store the rerun of an accepted `ci.rerun` and answer it, or answer why it was refused (module docstring)."""
    by = store.BySession(operation=operation, session=session, task=task.id)
    try:
        start = store.create(
            connection,
            task.owner_id,
            task.wg_id,
            repo=request.repo,
            number=request.number,
            head_sha=request.head_sha,
            checks=request.checks,
            now=now,
            rerun=True,
            by=by,
        )
    except store.Refused as refused:
        store.audit_refusal(connection, refused, now, by)
        return {"error": "params_invalid", "reason": refused.reason}
    except HubError as failed:
        if failed.code not in CODES:
            raise
        return {"error": CODES[failed.code]}
    return _shown(start)


def again(
    connection: Connection, operation_type: str, wg: UUID, operation: UUID, now: datetime, *, accepted: bool
) -> dict[str, Any]:
    """The field of the answer of a repeated registration (module docstring), empty for every other type and for one the
    hub did not accept."""
    if operation_type != TYPE or not accepted:
        return {}
    row = connection.execute(OF_OPERATION, (operation, wg)).fetchone()
    if row is None:
        return {ANSWER: {"error": "params_invalid", "reason": "first_refused"}}
    return {ANSWER: _shown(store.view(cast(tuple[Any, ...], row), now))}
