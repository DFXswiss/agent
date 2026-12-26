"""Retiring a device that will not return (`POST /v1/platform/devices/{device}/retire`, ADR-1006, 03-api.md section
4.11; CLI `agent-platform device retire`; feature `device_retirement`).

**Right** `platform:operator`, as the pause (`agent_hub.platform.pause`): a user who holds the platform role
`operator`; anyone else is `403 forbidden`. Every device of the platform overview can be retired: platform devices and
the devices of every organization, also of one the operator is no member of.

`retire` checks in this order (the first that fails answers): the role (`403 forbidden`), `confirm` equal to the
path's device ID (`400 request_invalid`, pointer `/confirm`), then - under the device row lock - the row
(`404 not_found` for an unknown device and for a removed one without a retirement, as the pause), a retirement already
stored (`200` with `changed: false` and the stored values; nothing is written, no audit row) and the presence (`409
conflict` with the reason `device_online` for a device with a live connection and a fresh heartbeat, the overview's
`online`).

**Lock order.** The device row first (`FOR NO KEY UPDATE`, `agent_hub.platform.pause.DEVICE_ROW_LOCK`), then the rows
the effects change (the device's VM rows, its open device requests, the DFX keys the revocation ends), then the global
audit lock (`AUDIT_LOCK`), when `append_audit` writes the rows. Device and VM rows come before the audit lock in every
writer that changes them and then audits - the connect, heartbeat, disconnect and expiry of a presence
(`agent_hub.stream.presence`), the pause (`agent_hub.platform.pause`), a device request's change
(`agent_hub.requests.store`), the VM and DFX items of the outbox. The rows of the one order of
`agent_hub.sessions.taskstate` that follow the audit lock (task rows, session rows, audit rows) are no rows of a
retirement. The writers that take the audit lock first never wait to write these rows: the device-failure sweep takes
device rows `SKIP LOCKED` (`agent_hub.failover.sweep.handle`), the scheduler places nothing on a device that is offline
or removed, and an insert that names the device (a work start's ticket) takes only the foreign key's `FOR KEY SHARE`,
which the device row lock never blocks.

The effects, in one transaction: the mark (`state = 'removed'`, `retired_at`, `retired_by`, `retire_reason`; the row
stays, E-66; the trigger of migration `20261212091414_device_retirement` keeps it retired), every live VM row of the
device `deleted`, every open device request `failed` (`agent_hub.requests.store.fail_device`), the revocation of the
DFX keys (`agent_hub.models.dfx.revoke`, the first step of `models.dfx.plan`; it revokes every key whose device no
longer serves) and, last, the audit rows: `device.retire {kind, state_before, vms, requests, dfx_keys}` (`org_id` the
owning org of an org device) and one `device_request.failed {kind, error_code: "device_not_assigned"}` per failed
request (actor the hub, as `requests.store.fail_ineligible` writes it; a failed request sends nothing else there
either, its user reads the state). The route
sends after the commit the hint `decertified` to the device, the hint `reconcile` to every device whose DFX key was
revoked and, when one was, to the elected issuer (`Retired.key_hints`, what the job `models.dfx_keys` sends after its
pass, so the issuer deletes the provider key at once), and the signal `device.retired` (`agent_hub.scheduler.signals`:
the device-failure sweep at once, then the scheduler for its workgroups).

The revocation stays in the transaction rather than being left to the job: the key of a retired device must not serve
for up to one more job interval, and the audit row counts what this transaction revoked.

The answer `{device_id, changed, retired, kind, owner_org, owed}` names, computed at every answer, what only a key
holder can still do (`owed`): `platform_decertify` for a platform device the verified platform log still certifies,
`org_removal` the owning org of an org device that is still an active member there.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.log.platform import CERTIFIED
from agent_hub.models import dfx
from agent_hub.orgs import logs as org_logs
from agent_hub.platform.fleet import is_admin
from agent_hub.platform.pause import DEVICE_ROW_LOCK, OPERATOR_ROLES
from agent_hub.requests import store as requests_store
from agent_hub.scheduler.load import online_after
from agent_hub.workgroups.read import retirement_json

Connection = psycopg.Connection[Any]
RETIRE = "device.retire"
ONLINE = "device_online"
NOT_ELIGIBLE = "device_not_assigned"
"""The error code of a failed device request whose device no longer serves its user: the code of
`agent_hub.requests.store.fail_ineligible`, which the job would write for a retired device as well."""


@dataclass(frozen=True)
class Retired:
    """What `retire` did: the answer of the route and the devices to hint `reconcile` after the commit
    (`_key_hints`; none for a repeat)."""

    answer: dict[str, Any]
    key_hints: tuple[UUID, ...] = ()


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


def _answer(connection: Connection, root: bytes, device: UUID, changed: bool, row: tuple[Any, ...]) -> dict[str, Any]:
    kind, owner_org, retired = row[0], row[1], row[2:5]
    return {
        "device_id": str(device),
        "changed": changed,
        "retired": retirement_json(*retired),
        "kind": kind,
        "owner_org": None if owner_org is None else str(owner_org),
        "owed": owed(connection, root, device, kind, owner_org),
    }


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
    """Retire the device for good (module docstring)."""
    if not is_admin(connection, user, OPERATOR_ROLES):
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
    online = connection.execute(
        "SELECT 1 FROM hub.device_presence WHERE device_id = %s AND disconnected_at IS NULL AND last_heartbeat_at > %s",
        (device, online_after(now, online_seconds)),
    ).fetchone()
    if online is not None:
        raise HubError("conflict", detail={"reason": ONLINE})
    kind, owner_org, state_before = row[0], row[1], row[5]
    connection.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = %s,"
        " updated_at = GREATEST(updated_at, %s) WHERE id = %s",
        (now, user, reason, now, device),
    )
    vms = connection.execute(
        "UPDATE hub.vm SET state = 'deleted', state_at = %s WHERE device_id = %s AND state <> 'deleted'", (now, device)
    ).rowcount
    failed = requests_store.fail_device(connection, device)
    revoked = dfx.revoke(connection, now)
    dfx_keys = revoked.count(device)
    # the audit lock and the audit rows after every row of the effects (the lock order): the retirement, then one
    # `device_request.failed` per request, in the form the job `requests.expire` writes for a device that is no longer
    # eligible (`requests.store.fail_ineligible`)
    append_audit(
        connection,
        AuditRow(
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
                "vms": vms,
                "requests": len(failed),
                "dfx_keys": dfx_keys,
            },
        ),
    )
    for request in failed:
        requests_store.audit_state(
            connection, request, requests_store.FAILED, now=now, actor=requests_store.HUB, error_code=NOT_ELIGIBLE
        )
    answer = _answer(connection, root, device, True, (kind, owner_org, now, user, reason))
    return Retired(answer, _key_hints(connection, revoked, now, online_seconds))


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
