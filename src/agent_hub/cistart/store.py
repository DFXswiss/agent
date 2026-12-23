"""The starts of heavy checks (docs/platform/pull-request-records.md, "The comments end"; migration
`20261223180000_ci_start`).

A member with write rights in the workgroup asks the hub to start the heavy checks `checks` of exactly `head_sha` of
pull request `number` of `repo` (no names: every heavy check of the base's definition), as the comment
`/agent-ci run <head sha> [<check> ...]` of a person with write access starts them (ADR-889). The rules of the comment
hold: write rights, the current head of the open pull request, never before the head's Review 1, and a newer commit
cancels (the controller ends the checks of a head that is pushed over, `_end_head`). The hub judges what its own
records show (ADR-1137, no GitHub read) and answers at once:

- the repository is one the hub keeps for the organization, listed and coordinated, and the pull request is linked to a
  task of this workgroup (`PULL`) - otherwise `404 not_found`, never a hint that it exists elsewhere;
- write rights (`403 forbidden`), never an agent acting as a session (`403 mode_needs_instruction`, as for the merge
  requests: a session starts heavy checks only on a person's explicit order, by the person's own action);
- the pull request is open (`409 conflict` `not_open`), `head_sha` is its head (`not_the_head`, the code of the
  comment command's `ci.order_dropped`), the head's Review 1 counts no defect (`review1_missing`, the code of the
  review rule), and no start of the head is open (`duplicate`).

Each of these refusals after the rights check is audited `pr.ci_start` with result `denied` and the reason
(`Refused`, appended by the route in a transaction of its own, `audit_refusal`); a stored start is audited `requested`.

The CI controller of a device of the organization reads the open starts (`open_starts`, oldest first, at most
`DEVICE_SHOWN`) and ends each once (`end`): `taken` - then it starts the checks exactly as for a comment (the same
`pending` of `agent_runner.ci.controller`) - or `refused` with the reason only it can judge: `unknown_check` (a name
the base's `.agent/ci.json` does not define as a heavy check), `not_the_head` (the head moved before the controller
saw it), `not_open` (the pull request closed). The end is one conditional update of an open row, so a start is taken
at most once, also across the controller's restarts and between two controllers; the same end again by the same device
answers the same state (a lost answer), any other `409 conflict` `ended`. A start no controller ended within
`OPEN_FOR_S` is `expired`: the device list no longer names it, its end is `409 conflict` `expired`, and a new start of
the head may be asked; the row stays as it is (the hub deletes nothing and needs no job for it).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.orgs import rights

from .models import EndRequest

Connection = psycopg.Connection[Any]
AUDIT = "pr.ci_start"
READ_AUDIT = "read.workgroup.ci_starts"
OPEN_FOR_S = 3600
"""How long a start stays open for the controllers; older open ones are `expired` (module docstring)."""
SHOWN = 20
"""The newest starts of a pull request a person's read answers."""
DEVICE_SHOWN = 100
"""The oldest open starts the device's read answers; `cut` says when more are open."""
HUB_REASONS = ("not_open", "not_the_head", "review1_missing", "duplicate")
"""The reasons the hub judges from its own records (`409 conflict`)."""
CONTROLLER_REASONS = ("unknown_check", "not_the_head", "not_open")
"""The reasons only the controller judges (`EndRequest.reason`, the table's `CHECK`)."""
COLUMNS = "id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at, ended_at, device_id"
PULL = (
    "SELECT p.state, p.head_sha, p.review1_result, p.review1_head_sha, EXISTS (SELECT 1 FROM hub.core_pull_task ct"
    " JOIN hub.task t ON t.id = ct.task_id WHERE ct.repo_id = r.id AND ct.number = p.number AND t.wg_id = %(wg)s)"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The hub reader's facts of a pull request of the organization's repository (ADR-1137), as `merging.requests.PULL`
reads them, with the head's Review 1: no row for a repository of another organization, one the hub reads only for the
overview (`coordinated` false) or an unknown number."""
OPEN_HEAD = (
    "SELECT id FROM hub.ci_start WHERE org_id = %s AND repo = %s AND number = %s AND head_sha = %s AND state = 'open'"
    " AND created_at > %s LIMIT 1"
)
INSERT = (
    "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)"
    f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open', %s) RETURNING {COLUMNS}"
)
OF_PULL = (
    f"SELECT {COLUMNS} FROM hub.ci_start WHERE wg_id = %s AND repo = %s AND number = %s"
    " ORDER BY created_at DESC, id DESC LIMIT %s"
)
OPEN_OF_ORGS = (
    f"SELECT {COLUMNS} FROM hub.ci_start WHERE org_id = ANY(%s::uuid[]) AND state = 'open' AND created_at > %s"
    " ORDER BY created_at, id LIMIT %s"
)
END = (
    "UPDATE hub.ci_start SET state = %s, reason = %s, ended_at = %s, device_id = %s"
    " WHERE id = %s AND org_id = ANY(%s::uuid[]) AND state = 'open' AND created_at > %s"
    f" RETURNING {COLUMNS}"
)
ONE = f"SELECT {COLUMNS} FROM hub.ci_start WHERE id = %s AND org_id = ANY(%s::uuid[])"


@dataclass(frozen=True)
class Pull:
    """The hub reader's facts of a pull request (`PULL`)."""

    state: str
    head_sha: str
    review1_result: str | None
    review1_head_sha: str | None
    linked: bool


class Refused(HubError):
    """A refusal of a person's start after the rights check, with what its audit row names (`audit_refusal`)."""

    def __init__(self, reason: str, *, org: UUID, wg: UUID, user: UUID, checks: int) -> None:
        super().__init__("conflict", detail={"reason": reason})
        self.reason = reason
        self.org = org
        self.wg = wg
        self.user = user
        self.checks = checks


def pull(connection: Connection, *, org: UUID, wg: UUID, repo: str, number: int) -> Pull | None:
    """The facts of `repo#number` as the hub's reader keeps them; None when the organization has no such pull
    request."""
    row = connection.execute(PULL, {"org": org, "wg": wg, "repo": repo, "number": number}).fetchone()
    if row is None:
        return None
    return Pull(str(row[0]), str(row[1]), row[2], row[3], bool(row[4]))


def view(row: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    """The answer form of one start (`api/workgroup-ci-starts.response.json`); an open start older than `OPEN_FOR_S`
    reads `expired`."""
    ident, _org, _wg, repo, number, head, checks, actor, state, reason, created, ended, device = row
    if state == "open" and created <= now - timedelta(seconds=OPEN_FOR_S):
        state = "expired"
    return {
        "id": str(ident),
        "repo": repo,
        "number": number,
        "head_sha": head,
        "checks": list(checks),
        "actor_id": str(actor),
        "state": state,
        "reason": reason,
        "created_at": format_time(created),
        "ended_at": None if ended is None else format_time(ended),
        "device_id": None if device is None else str(device),
    }


def _row(
    *,
    now: datetime,
    kind: str,
    actor: UUID,
    org: UUID,
    wg: UUID,
    target: str,
    event: str,
    state: str,
    reason: str | None,
    checks: int,
    result: str = "ok",
) -> AuditRow:
    """One `pr.ci_start` row. No repository or branch name (02-data-model.md section 2.9): the start names them."""
    return AuditRow(
        at=now,
        actor_kind=kind,
        actor_id=actor,
        action=AUDIT,
        result=result,
        org_id=org,
        wg_id=wg,
        device_id=actor if kind == "device" else None,
        target_kind="ci_start" if result == "ok" else "workgroup",
        target_id=target,
        detail={"event": event, "state": state, "reason": reason, "checks": checks},
    )


def audit_refusal(connection: Connection, refused: Refused, now: datetime) -> None:
    """The row of a refused start (`Refused`), in the caller's own transaction: the route's transaction is rolled
    back with the refusal."""
    append_audit(
        connection,
        _row(
            now=now,
            kind="user",
            actor=refused.user,
            org=refused.org,
            wg=refused.wg,
            target=str(refused.wg),
            event="refused",
            state="refused",
            reason=refused.reason,
            checks=refused.checks,
            result="denied",
        ),
    )


def _lock(connection: Connection, org: UUID, repo: str, number: int) -> None:
    """Serialize the starts of one pull request of an organization, so the duplicate check and the insert see each
    other."""
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 2317))", (f"{org}:{repo}#{number}",)
    )


def create(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    repo: str,
    number: int,
    head_sha: str,
    checks: list[str],
    now: datetime,
    session: bool = False,
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/ci-starts` (`wg:write`, module docstring): the stored start, `open`."""
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    if session:
        raise HubError("mode_needs_instruction")
    org = cast(UUID, rights.wg_org(connection, wg))
    name = repo.lower()  # its form the route's model has checked (`models.StartRequest`, `Repo`)
    names = sorted(set(checks))

    def refuse(reason: str) -> Refused:
        return Refused(reason, org=org, wg=wg, user=user, checks=len(names))

    found = pull(connection, org=org, wg=wg, repo=name, number=number)
    if found is None or not found.linked:
        raise HubError("not_found")
    if found.state != "open":
        raise refuse("not_open")
    if found.head_sha != head_sha:
        raise refuse("not_the_head")
    if found.review1_result != "no_defect" or found.review1_head_sha != head_sha:
        raise refuse("review1_missing")
    _lock(connection, org, name, number)
    since = now - timedelta(seconds=OPEN_FOR_S)
    if connection.execute(OPEN_HEAD, (org, name, number, head_sha, since)).fetchone() is not None:
        raise refuse("duplicate")
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    row = cast(
        tuple[Any, ...],
        connection.execute(INSERT, (ident, org, wg, name, number, head_sha, names, user, now)).fetchone(),
    )
    append_audit(
        connection,
        _row(
            now=now,
            kind="user",
            actor=user,
            org=org,
            wg=wg,
            target=str(ident),
            event="requested",
            state="open",
            reason=None,
            checks=len(names),
        ),
    )
    return view(row, now)


def list_starts(
    connection: Connection, user: UUID, wg: UUID, *, repo: str, number: int, now: datetime
) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/ci-starts?repo=&number=` (`wg:read`): the newest `SHOWN` starts of the pull request
    in the workgroup, newest first; `cut` when older ones were left out."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    rows = connection.execute(OF_PULL, (wg, repo.lower(), number, SHOWN + 1)).fetchall()
    return {"starts": [view(row, now) for row in rows[:SHOWN]], "cut": len(rows) > SHOWN}


def _orgs(found: DeviceView) -> list[str]:
    """The organizations whose open starts the device's controller reads: those it serves a workgroup of."""
    return [item.org_id for item in found.orgs if item.wgs]


def open_starts(connection: Connection, found: DeviceView, now: datetime) -> dict[str, Any]:
    """`GET /v1/device/ci-starts` (module docstring): the oldest `DEVICE_SHOWN` open starts of the device's
    organizations, `{starts: [{id, repo, number, head_sha, checks, created_at}], cut}`."""
    orgs = _orgs(found)
    if not orgs:
        return {"starts": [], "cut": False}
    since = now - timedelta(seconds=OPEN_FOR_S)
    rows = connection.execute(OPEN_OF_ORGS, (orgs, since, DEVICE_SHOWN + 1)).fetchall()
    starts = [
        {
            "id": str(row[0]),
            "repo": row[3],
            "number": row[4],
            "head_sha": row[5],
            "checks": list(row[6]),
            "created_at": format_time(row[10]),
        }
        for row in rows[:DEVICE_SHOWN]
    ]
    return {"starts": starts, "cut": len(rows) > DEVICE_SHOWN}


def end(
    connection: Connection, found: DeviceView, device: UUID, start: UUID, body: EndRequest, *, now: datetime
) -> dict[str, Any]:
    """`POST /v1/device/ci-starts/{start}` (module docstring): `{state}` after the end."""
    orgs = _orgs(found)
    since = now - timedelta(seconds=OPEN_FOR_S)
    state = "taken" if body.outcome == "taken" else "refused"
    row = connection.execute(END, (state, body.reason, now, device, start, orgs, since)).fetchone()
    if row is not None:
        append_audit(
            connection,
            _row(
                now=now,
                kind="device",
                actor=device,
                org=cast(UUID, row[1]),
                wg=cast(UUID, row[2]),
                target=str(row[0]),
                event=state,
                state=state,
                reason=body.reason,
                checks=len(row[6]),
            ),
        )
        return {"state": state}
    known = connection.execute(ONE, (start, orgs)).fetchone()
    if known is None:
        raise HubError("not_found")
    if known[8] == "open":
        raise HubError("conflict", detail={"reason": "expired"})
    if (known[8], known[9], known[12]) == (state, body.reason, device):
        unchanged()  # the same end again (a lost answer): nothing changes, nothing is audited
        return {"state": state}
    raise HubError("conflict", detail={"reason": "ended"})
