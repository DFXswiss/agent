"""A person's setting of auto-fix per pull request (ADR-1088 section 7): `hub.pr_fix_setting`, updated in place and
never deleted (E-66); a pull request without a row is `on`."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.merging import grants as merge_grants
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects

from . import pulls as port
from . import store

CHANGE = (
    "INSERT INTO hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at) SELECT %s, %s, %s, %s, %s"
    " WHERE %s <> 'on' OR EXISTS (SELECT 1 FROM hub.pr_fix_setting WHERE pull_id = %s)"
    " ON CONFLICT (pull_id) DO UPDATE SET setting = EXCLUDED.setting, set_by = EXCLUDED.set_by,"
    " set_at = EXCLUDED.set_at WHERE hub.pr_fix_setting.setting <> EXCLUDED.setting RETURNING 1"
)
"""The setting replaces the stored one in one statement and answers a row only when it changed: `on` for a pull
request without a row is its setting already (no row: `on`), and the same setting changes nothing. The pull request's
decision row (`store.hold`) serialises its writers, so no other request changes the setting meanwhile."""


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
    newest task link, or an active admin of the organization while that workgroup is not archived
    (`agent_hub.merging.grants.may_ask`, as for auto-merge); a pull request of the central state no task is linked to
    yet (no workgroup) is set by an admin of the organization (`org:admin`), so the opt-out is stored before the first
    order exists (ADR-1088 section 7). A pull request the central state does not hold in the organization, or no state
    bound, is `404`; a member without the right `403 forbidden`; a session's request `403 forbidden`, audited by the
    pipeline as refused. Whoever is no active member of the organization is answered `404` before the lookup, so the
    answer never tells them whether the pull request exists."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    state = port.bound()
    pull = None if state is None else state.find(connection, org, [ref]).get(ref)
    if pull is None:
        raise HubError("not_found")
    if pull.wg_id is None:
        # ADR-1137 keeps no workgroup: without a task link there is no workgroup whose right applies, so the
        # organization's admin decides
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    else:
        merge_grants.require_ask(connection, pull.wg_id, user)
    if session:
        raise HubError("forbidden")
    pull_id = pull.id
    # the setting it has already, by reads without a lock, changes nothing and takes no lock: a row lock is a write of
    # the transaction, whose commit waits for a flush of the write-ahead log (ADR-1191 section 4). The answer is read
    # after that check (each statement its own snapshot): only when it still shows the asked setting is the request
    # answered so; when another person's request changed it in between, the request goes on as a change below, under
    # the locks, exactly as every request did before
    if store.setting(connection, pull_id) == setting:
        answer = store.states(connection, [pull_id], known={pull_id: pull})[pull_id]
        if answer["setting"] == setting:
            unchanged()
            return answer
    store.hold(connection, pull_id, org, wait=True)  # the pull request's decision row first (`store.hold`)
    if connection.execute(CHANGE, (pull_id, org, setting, user, now, setting, pull_id)).fetchone() is None:
        unchanged()  # a writer set it to the asked setting between the read and the lock
        return store.states(connection, [pull_id], known={pull_id: pull})[pull_id]
    # the audit rows are held and appended last, so the request holds the audit lock only until its commit
    decision = store.Decision(connection, now, switches, Effects(), actor=("user", user, None), held=[])
    decision.append(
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
        )
    )
    if setting == store.OFF:
        found = store.orders(connection, pull_id, lock=True, only=(store.ORDERED,))
        store.end(decision, found, (store.ORDERED,), store.OUTDATED)
    answer = store.states(connection, [pull_id], known={pull_id: pull})[pull_id]
    decision.flush()
    return answer
