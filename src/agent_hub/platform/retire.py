"""Retiring a device for good, online or offline (`POST /v1/platform/devices/{device}/retire`, ADR-1006 as amended by
ADR-5845, 03-api.md section 4.11; CLI `agent-platform device retire`; feature `device_retirement`).

**Right** `platform:operator` or `org:admin` (`allowed`): a user who holds the platform role `operator` retires every
device of the platform overview - platform devices and the devices of every organization, also of one the operator is no
member of; an admin of an organization retires the devices that organization owns. Anyone else is `403 forbidden`, and
so is an admin for a platform device, for another organization's device and for an unknown one alike: the refusal says
nothing about a device that is not the admin's.

`retire` checks in this order (the first that fails answers): the right (`403 forbidden`), `confirm` equal to the
path's device ID (`400 request_invalid`, pointer `/confirm`), then - under the device row lock - the row
(`404 not_found` for an unknown device and for a removed one without a retirement, as the pause) and a retirement
already stored (`200` with `changed: false`, the stored values and the counts 0; nothing is written, no audit row).
Whether the device is online is no condition: the device takes no step and is not asked.

**Lock order.** The device row first (`FOR NO KEY UPDATE`, `agent_hub.platform.pause.DEVICE_ROW_LOCK`), then the
presence row (as the connect and the heartbeat), then the rows the effects change (the device's VM rows, its open
device requests, the DFX keys the revocation ends), then the global audit lock (`AUDIT_LOCK`), when the audit rows are
appended, all with one append (`agent_hub.audit.chain.held`). Device and VM rows come before the audit
lock in every writer that changes them and then audits - the connect, heartbeat, disconnect and expiry of a presence
(`agent_hub.stream.presence`), the pause
(`agent_hub.platform.pause`), a device request's change (`agent_hub.requests.store`), the VM and DFX items of the
outbox. The rows of the one order of `agent_hub.sessions.taskstate` that follow the audit lock (task rows, session
rows, audit rows) are no rows a retirement locks: it only counts the sessions. The writers that take the audit lock
first never wait to write these rows: the device-failure sweep takes device rows `SKIP LOCKED`
(`agent_hub.failover.sweep.handle`), and an insert that names the device (a work start's ticket) takes only the foreign
key's `FOR KEY SHARE`, which the device row lock never blocks.

**Placements** (`agent_hub.scheduler.occupancy`, "A device that is retired meanwhile"). The placement of a waiting
session holds the chosen device's row in share mode to its commit: it either commits before this transaction gets the
row, which then counts the session, or finds the device removed and places it elsewhere. A placement under the global
audit lock commits before the audit rows here are appended, so the sweep after the commit sees its session; when it
falls between the count and the append, the count is without it.

The effects, in one transaction: the mark (`state = 'removed'`, `retired_at`, `retired_by`, `retire_reason`; the row
stays, E-66; the trigger of migration `20261212091414_device_retirement` keeps it retired), the end of a connection
that has not ended (`agent_hub.stream.presence.end`), every live VM row of the device `deleted`, every open device
request `failed` (`agent_hub.requests.store.fail_device`), the revocation of the DFX keys
(`agent_hub.models.dfx.revoke`, the first step of `models.dfx.plan`; it revokes every key whose device no longer
serves) and, last, the audit rows: `device.retire {kind, state_before, sessions, vms, requests, dfx_keys}` (`org_id`
the owning org of an org device), `device.disconnect` for an ended connection and one `device_request.failed {kind,
error_code: "device_not_assigned"}` per failed request (actor the hub, as `requests.store.fail_ineligible` writes it; a
failed request sends nothing else there either, its user reads the state). From the commit on the signature gate
refuses the device's key (`401 key_revoked`, `agent_hub.device.keys`), a connect and a heartbeat find it unusable
(`agent_hub.stream.presence`).

The route sends after the commit the hint `decertified` to the device, which closes its socket (code 1008,
`agent_hub.stream.service`), the hint `reconcile` to every device whose DFX key was revoked and, when one was, to the
elected issuer (`Retired.key_hints`, what the job `models.dfx_keys` sends after its pass, so the issuer deletes the
provider key at once), the signal `device.presence` (`online` 0) when a connection ended, as for every connection that
ends - the operations page follows only that one -, the signal `device.retired` (`agent_hub.scheduler.signals`: the
device-failure sweep at once, then the scheduler for its workgroups) and, once the stored fleet answer shows the
change, the frame `device_retired` to the open pages that list the device (`announce`, KONZEPT E-105). The authors of
prompts pending at the device are not told that these wait for it, because it never returns
(`agent_hub.notifications.signals`).

**The work on the device** ends outside the request: the sweep (`agent_hub.failover.sweep`) moves each task to another
device or, without one, ends its sessions there; either way every live session there ends `stopped` with
`device_failed`, which `GET /v1/tasks/{task}` shows. Should the signal be lost, the sweep's own job does it. The answer
only counts what was there at the commit: `sessions` (every session of the device that had not ended, resting ones
included) and `vms` (the VM rows marked deleted).

The revocation stays in the transaction rather than being left to the job: the key of a retired device must not serve
for up to one more job interval, and the audit row counts what this transaction revoked.

The answer `{device_id, changed, retired, kind, owner_org, owed, sessions, vms}` names, computed at every answer, what
only a key holder can still do (`owed`): `platform_decertify` for a platform device the verified platform log still
certifies, `org_removal` the owning org of an org device that is still an active member there.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, held, hold
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.log.platform import CERTIFIED
from agent_hub.models import dfx
from agent_hub.operations.waiting import NOBODY, Viewers, device_viewers
from agent_hub.orgs import logs as org_logs
from agent_hub.platform.fleet import is_admin
from agent_hub.platform.pause import DEVICE_ROW_LOCK, OPERATOR_ROLES
from agent_hub.requests import store as requests_store
from agent_hub.stream import presence
from agent_hub.stream.publish import Audience, publish
from agent_hub.workgroups.read import retirement_json

Connection = psycopg.Connection[Any]
RETIRE = "device.retire"
FRAME = "device_retired"
"""The frame of `GET /v1/stream` that tells an open page to read its device list again (`announce`)."""
NOT_ELIGIBLE = "device_not_assigned"
"""The error code of a failed device request whose device no longer serves its user: the code of
`agent_hub.requests.store.fail_ineligible`, which the job would write for a retired device as well."""


@dataclass(frozen=True)
class Retired:
    """What `retire` did: the answer of the route, the devices to hint `reconcile` after the commit (`_key_hints`; none
    for a repeat), whether it ended a connection, which the route then announces, and whose open pages show the device
    (`announce`)."""

    answer: dict[str, Any]
    key_hints: tuple[UUID, ...] = ()
    disconnected: bool = False
    viewers: Viewers = NOBODY


def allowed(connection: Connection, user: UUID, device: UUID) -> bool:
    """Whether `user` may retire `device` (module docstring): a platform operator any device, an active admin of the
    organization that owns it an org device."""
    if is_admin(connection, user, OPERATOR_ROLES):
        return True
    found = connection.execute(
        "SELECT 1 FROM hub.device d JOIN hub.org_member m ON m.org_id = d.owner_org AND m.principal_id = %s"
        " AND m.role = 'admin' AND m.removed_seq IS NULL WHERE d.id = %s AND d.kind = 'org'",
        (user, device),
    ).fetchone()
    return found is not None


def owed(connection: Connection, root: bytes, device: UUID, kind: str, owner_org: UUID | None) -> dict[str, Any]:
    """What only a key holder can still do for the retired device (module docstring)."""
    if kind == "platform":
        state = org_logs.platform_state(connection, root)
        certified = state is not None and state.status(str(device)) == CERTIFIED
        return {"platform_decertify": certified, "org_removal": []}
    member = connection.execute(
        "SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND kind = 'device'"
        " AND removed_seq IS NULL",
        (owner_org, device),
    ).fetchone()
    return {"platform_decertify": False, "org_removal": [] if member is None else [str(owner_org)]}


def _answer(
    connection: Connection,
    root: bytes,
    device: UUID,
    changed: bool,
    row: tuple[Any, ...],
    *,
    sessions: int = 0,
    vms: int = 0,
) -> dict[str, Any]:
    kind, owner_org, retired = row[0], row[1], row[2:5]
    return {
        "device_id": str(device),
        "changed": changed,
        "retired": retirement_json(*retired),
        "kind": kind,
        "owner_org": None if owner_org is None else str(owner_org),
        "owed": owed(connection, root, device, kind, owner_org),
        "sessions": sessions,
        "vms": vms,
    }


def _sessions(connection: Connection, device: UUID) -> int:
    """The sessions of the device that have not ended, the ones the sweep ends (a plain read: no lock)."""
    row = connection.execute(
        "SELECT count(*) FROM hub.session WHERE device_id = %s AND state NOT IN ('stopped', 'failed')", (device,)
    ).fetchone()
    return cast(tuple[int], row)[0]


def retire(
    connection: Connection,
    user: UUID,
    device: UUID,
    *,
    reason: str,
    confirm: str,
    root: bytes,
    now: datetime,
    online_seconds: int,
) -> Retired:
    """Retire the device for good (module docstring). `online_seconds`: the window in which the issuer of the DFX keys
    counts as online."""
    if not allowed(connection, user, device):
        raise HubError("forbidden")
    if confirm != str(device):
        raise HubError("request_invalid", detail={"pointers": ["/confirm"]})
    # the lock order (module docstring): the device row first, the rows of the effects next, then the audit lock
    row = connection.execute(
        "SELECT kind, owner_org, retired_at, retired_by, retire_reason, state FROM hub.device WHERE id = %s"
        f" {DEVICE_ROW_LOCK}",
        (device,),
    ).fetchone()
    if row is None or (row[5] == "removed" and row[2] is None):
        raise HubError("not_found")
    if row[2] is not None:
        unchanged()  # an idempotent repeat writes no audit row (ADR-063 section 1)
        return Retired(_answer(connection, root, device, False, tuple(row)))
    kind, owner_org, state_before = row[0], row[1], row[5]
    connection.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = %s,"
        " updated_at = GREATEST(updated_at, %s) WHERE id = %s",
        (now, user, reason, now, device),
    )
    disconnected = presence.end(connection, device, now)
    sessions = _sessions(connection, device)
    vms = connection.execute(
        "UPDATE hub.vm SET state = 'deleted', state_at = %s WHERE device_id = %s AND state <> 'deleted'", (now, device)
    ).rowcount
    failed = requests_store.fail_device(connection, device)
    revoked = dfx.revoke(connection, now)
    dfx_keys = revoked.count(device)
    # everything that only reads comes before the audit lock, which is then held for the append and the commit alone
    answer = _answer(connection, root, device, True, (kind, owner_org, now, user, reason), sessions=sessions, vms=vms)
    done = Retired(
        answer,
        _key_hints(connection, revoked, now, online_seconds),
        disconnected,
        device_viewers(connection, [str(device)]),
    )
    # the audit lock and the audit rows after every row of the effects (the lock order): the retirement, the end of its
    # connection, then one `device_request.failed` per request, in the form the job `requests.expire` writes for a
    # device that is no longer eligible (`requests.store.fail_ineligible`)
    own = AuditRow(
        at=now,
        actor_kind="user",
        actor_id=user,
        action=RETIRE,
        result="ok",
        org_id=cast(UUID, owner_org) if kind == "org" else None,
        device_id=device,
        target_kind="device",
        target_id=str(device),
        detail={
            "kind": kind,
            "state_before": state_before,
            "sessions": sessions,
            "vms": vms,
            "requests": len(failed),
            "dfx_keys": dfx_keys,
        },
    )
    with held(connection):  # one append for all of them, however many requests failed
        hold(connection, own)
        if disconnected:
            presence.audit_end(connection, device, now)
        for request in failed:
            requests_store.audit_state(
                connection, request, requests_store.FAILED, now=now, actor=requests_store.HUB, error_code=NOT_ELIGIBLE
            )
    return done


def announce(device: UUID, viewers: Viewers) -> None:
    """Tell the open pages that show the device (after the commit): the frame `device_retired` to the same audiences as
    the frame `device_waiting`. It names the device alone; the page reads its list again, by its own rights."""
    frame = {"device_id": str(device)}
    for org in viewers.orgs.get(str(device), []):
        publish(Audience("org", org), FRAME, frame)
    for reader in viewers.readers:
        publish(Audience("user", reader), FRAME, frame)


def _key_hints(connection: Connection, revoked: list[UUID], now: datetime, online_seconds: int) -> tuple[UUID, ...]:
    """The devices the route hints `reconcile` after the commit, as the job `models.dfx_keys` does after its pass
    (`agent_hub.models.jobs.keys_pass`): every device whose DFX key was revoked now (it drops the envelope) and, when a
    key was revoked, the elected issuer (it deletes the key at the provider at once)."""
    if not revoked:
        return ()
    hinted = sorted(set(revoked), key=str)
    elected = dfx.issuer(connection, now, online_seconds)
    if elected is not None and elected not in hinted:
        hinted.append(elected)
    return tuple(hinted)
