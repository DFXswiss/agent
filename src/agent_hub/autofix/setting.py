"""A person's setting of auto-fix per pull request (ADR-1088 section 7): `hub.pr_fix_setting`, updated in place and
never deleted (E-66); a pull request without a row is `on`."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects

from . import pulls as port
from . import store


def set_setting(
    connection: store.Connection,
    user: UUID,
    org: UUID,
    ref: tuple[str, int],
    *,
    setting: str,
    now: datetime,
    session: bool,
    switches: Switches,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` (`ref` the repository in lower case and the
    number): the setting replaces the previous one in place; `off` outdates an open order not handed yet, a handed one
    runs to its end. The same setting changes nothing. The right is `wg:write` on the workgroup of the pull request's
    newest task link; a pull request of the central state no task is linked to yet (no workgroup) is set by an admin of
    the organization (`org:admin`), so the opt-out is stored before the first order exists (ADR-1088 section 7). A
    pull request the central state does not hold in the organization, or no state bound, is `404`; a person without
    the right `403 forbidden`; a session's request `403 forbidden`, audited by the pipeline as refused."""
    state = port.bound()
    pull = None if state is None else state.find(connection, org, [ref]).get(ref)
    if pull is None:
        raise HubError("not_found")
    if pull.wg_id is None:
        # ADR-1137 keeps no workgroup: without a task link there is no workgroup whose right applies, so the
        # organization's admin decides
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    else:
        rights.require(connection, user, rights.WG_WRITE, wg_id=pull.wg_id, write=True)
    if session:
        raise HubError("forbidden")
    pull_id = pull.id
    store.hold(connection, pull_id, org, wait=True)  # the pull request's decision row first (`store.hold`)
    stored = connection.execute(
        "SELECT setting FROM hub.pr_fix_setting WHERE pull_id = %s FOR UPDATE", (pull_id,)
    ).fetchone()
    if (store.ON if stored is None else stored[0]) == setting:
        unchanged()
        return store.states(connection, [pull_id])[pull_id]
    connection.execute(
        "INSERT INTO hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (pull_id) DO UPDATE SET setting = EXCLUDED.setting, set_by = EXCLUDED.set_by,"
        " set_at = EXCLUDED.set_at",
        (pull_id, org, setting, user, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=store.AUDIT_SETTING,
            result="ok",
            org_id=org,
            wg_id=pull.wg_id,
            target_kind="pull",
            target_id=str(pull_id),
            detail={"pull_id": str(pull_id), "setting": setting},
        ),
    )
    if setting == store.OFF:
        decision = store.Decision(connection, now, switches, Effects(), actor=("user", user, None))
        store.end(decision, store.orders(connection, pull_id, lock=True), (store.ORDERED,), store.OUTDATED)
    return store.states(connection, [pull_id])[pull_id]
