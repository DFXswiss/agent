"""Catch-up wrapping, the browser's job 3 (06-web.md section 11, 04-crypto.md section 5.11, 03-api.md section 4.3; twin
of `web/src/core/jobs/catch-up.ts` and `confirmedSlots` of `web/src/core/log/catchup.ts`).

`org catch-up --org`: `GET /v1/orgs/{org}/catch-up` lists the slots of the current epochs without a wrap that the
user may create. Only what the verified logs confirm is wrapped: `org`/`wg` slots of the current epoch whose
recipient is entitled now and that the user may wrap (W1/W2), with the scope key the user holds; the user's own `cred`
slots of the newest `CK` epoch for devices the verified logs entitle to it; for an admin the organization's `cred` slots
of every epoch the actor opens, for the admins of the verified log and their agents and never for a device (ADR-1892,
KM-35), so an admin added later reads the organization's subscriptions and its KAS login. Recipient keys come from the
verified log, never from the hub. The wraps go out one `POST /v1/wraps` after another, at most
`WRAPS_PER_REQUEST` each, so the hub answers each within its maximum (ADR-1191); nothing is sent when nothing is left.

`--trust "<org name>"` (ADR-082 section 9.1 as amended, `trust.org_trust`): first the person's explicit confirmation of
the org, by its exact verified name - the `trust` entry, only while the org waits for it because the agent that joined
it for the user was replaced or disconnected - so the catch-up then gives the org's devices the user's current `CK`
(`trusted`: whether it appended).

Support (ADR-096): for an org with an active release, the persons of the support roster of the verified platform log
(`support_roster`) are recipients of every epoch of a released workgroup the user holds (W2 with the roster), sealed to
the keys of their root certification, so a person that joined support later gets the existing releases.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from agent_platform import refusals, trust
from agent_platform.account import Account
from agent_platform.batch import make_wrap
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import excluded
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.log.state import DEVICE, ORG, WG, OrgState, Roster
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import CRED, WrapSlot, may_wrap, may_wrap_cred

WRAPS_PER_REQUEST = 20
"""The wraps of one `POST /v1/wraps` (module docstring; as `WRAPS_PER_REQUEST` of the web client's `catch-up.ts`)."""


def offered(answer: dict[str, Any]) -> list[WrapSlot]:
    slots = set()
    for item in rows_of(answer, "missing"):
        scope, scope_id, epoch, recipient = (item.get(k) for k in ("scope", "scope_id", "epoch", "recipient_id"))
        texts = isinstance(scope, str) and isinstance(scope_id, str) and isinstance(recipient, str)
        if texts and isinstance(epoch, int) and not isinstance(epoch, bool):
            slots.add(WrapSlot(str(scope), str(scope_id), epoch, str(recipient)))
    return sorted(slots)


def _logs(account: Account) -> list[VerifiedLog]:
    """The verified logs of the user's orgs; wraps only an unreadable one would allow stay out, so it is named."""
    found = []
    for item in account.me().get("orgs", []):
        org = str(item.get("org_id")) if isinstance(item, dict) else ""
        try:
            found.append(account.org_log(org))
        except PlatformError as error:
            refusals.refuse("wrap_credentials", error, org_id=org)
    return found


def _kem(states: list[OrgState], principal: str) -> bytes:
    return next(b64u_decode(s.principals[principal].kem, 32) for s in states if principal in s.principals)


def _cred_wraps(account: Account, mine: list[WrapSlot]) -> list[dict[str, object]]:
    """The user's own `cred` slots of the newest verified `CK` epoch (none without one)."""
    try:
        epoch, key = account.cred_key()
    except PlatformError as error:
        refusals.refuse("wrap_credentials", error, slots=len(mine))
        return []
    logs = _logs(account)
    states = [found.state for found in logs]
    skip = [device for found in logs for device in excluded(account, found)]
    return [
        make_wrap(account.signer, slot, _kem(states, slot.recipient), key)
        for slot in mine
        if slot.epoch == epoch and may_wrap_cred(states, slot, account.actor, epoch, skip)
    ]


def _org_cred_wraps(
    account: Account, log: VerifiedLog, offer: list[WrapSlot], skip: Iterable[str]
) -> list[dict[str, object]]:
    """The organization's `cred` slots of the epochs the actor opens, for the admins of its verified log and their
    agents (ADR-1892); a slot of a device is dropped, whatever the hub offers (KM-35 as amended on 2026-12-21)."""
    keys = account.org_cred_keys(log.state.org, skip)
    states = [log.state]
    return [
        make_wrap(account.signer, slot, _kem(states, slot.recipient), keys[slot.epoch])
        for slot in offer
        if slot.epoch in keys
        and may_wrap_cred(states, slot, account.actor, slot.epoch, skip)
        and log.state.principals[slot.recipient].kind != DEVICE
    ]


def support_roster(account: Account, state: OrgState) -> Roster:
    """The support roster of the verified platform log for an org with an active release (empty otherwise or without
    a platform root key)."""
    if not state.support or not account.platform_root:
        return {}
    return account.platform().support_roster()


def _recipient_kem(state: OrgState, roster: Roster, slot: WrapSlot) -> bytes:
    """A reader's key from the log; a support person's from its root certification."""
    if slot.recipient in state.readers(slot.scope, slot.scope_id):
        return _kem([state], slot.recipient)
    return b64u_decode(roster[slot.recipient].kem, 32)


def org_catch_up(account: Account, org: str) -> dict[str, Any]:
    log = account.org_log(uuid_argument(org))
    slots = offered(account.call("GET", f"/v1/orgs/{segment(org)}/catch-up"))
    skip = excluded(account, log)
    ring = account.keys(org)
    state = log.state
    roster = support_roster(account, state)
    wraps = []
    scoped = [
        s
        for s in slots
        if s.scope in (ORG, WG)
        and (s.epoch == state.epoch(s.scope, s.scope_id) or (s.scope_id in state.support and s.recipient in roster))
    ]
    for slot in scoped:
        key = ring.get((slot.scope, slot.scope_id, slot.epoch))
        if key is not None and may_wrap(log, slot, account.actor, skip, roster):
            wraps.append(make_wrap(account.signer, slot, _recipient_kem(state, roster, slot), key))
    mine = [slot for slot in slots if slot.scope == CRED and slot.scope_id == account.user_id]
    if mine:
        wraps += _cred_wraps(account, mine)
    shared = [slot for slot in slots if slot.scope == CRED and slot.scope_id == state.org]
    if shared:
        wraps += _org_cred_wraps(account, log, shared, skip)
    for start in range(0, len(wraps), WRAPS_PER_REQUEST):
        account.call("POST", "/v1/wraps", {"wraps": wraps[start : start + WRAPS_PER_REQUEST]})
    return {"org_id": org, "offered": len(slots), "wrapped": len(wraps)}


def _catch_up(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.trust is None:
        return org_catch_up(account, args.org)
    trusted = trust.org_trust(account, args.org, args.trust)
    return {**org_catch_up(account, args.org), "trusted": trusted["changed"], "name": trusted["name"]}


def register(tree: Tree) -> None:
    group = tree.group("org", "organizations")
    sub = tree.command(
        group,
        "catch-up",
        _catch_up,
        'wrap the org\'s keys for members and devices still without them; --trust "<org name>" first confirms, by its'
        " exact name and only after the person confirmed it, an org an agent of theirs joined that was replaced or"
        " disconnected since, so its devices receive their credentials again (ADR-082; `status` lists the orgs that"
        " wait)",
        example="agent-platform org catch-up --org <org_id>",
        words="nachholen schlüssel fehlende verteilen mitglieder missing keys distribute vertrauen bestaetigen trust"
        " confirm organization credentials devices",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--trust", metavar="ORG_NAME")
