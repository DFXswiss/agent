"""Minted GitHub tokens between a runner device and the central executor (rule E-62, ADR-538 section 6 and section 7
item 5, step P4; 05-runner.md section 10.6b; hub side `agent_hub.central.minted`, 04-crypto.md section 4.15h).

A runner device remembers the owner and the SHA-256 of every GitHub token it minted through the device flow
(`runner.github_minted`, `github.revoke`), so that "GitHub trennen" revokes the token at GitHub. The strip of step P6
empties that table; so once the hub says the revocation runs centrally (`central.functions` names `revocation`), the
runner device hands every row to the central executors, which revoke the token on a disconnect.

**On a runner device** (`hands`, `hand_all`; reconcile step `central_minted`): every row is sealed to the device key of
every central executor this device's own check confirms (`role.executors`: the root's signature and the verified
platform log) and signed with this device's key, and sent with `POST /v1/device/minted-handovers`. The hub answers what
happens to it:

- `handed: false` - no central executor that takes the revocation is eligible for the owner: the row stays, and this
  device revokes the token itself on a disconnect, as before;
- `handed: true` - the hub holds copies for the executors; this device keeps its row and asks again with the next
  reconcile;
- `confirmed: true` with `outcome: kept` - one executor kept the hash: this device deletes its row
  (`github.revoke.drop_digest`);
- `outcome: refused` (never confirmed) - the newest copy of every executor is refused: this device keeps its row, says
  so once (`minted_refused`) and keeps revoking the token itself; the doctor's `hardware_only` keeps naming the table,
  so the strip waits for it.

A hub refusal, a transport error or no confirmed central executor leaves the row as it is, says so in the log
(`runner.central`) and is tried again with the next reconcile. Until a row is deleted this device still revokes its
token on a disconnect itself; a token revoked twice is revoked once at GitHub.

**On a central executor** (`take`; only while a valid central certificate names this installation, `role.acting`):
for every hand-over the desired state lists (`central.minted`) it checks the sender's signature with the sender's key
from its own verified platform log, opens the seal with its device key and checks that the hash yields the named
reference. It then notes the hash as a token of its own (`github.revoke.keep_digest`), reads the owner's GitHub records
into its credential cache (`credentials.identities.refresh`) - the revocation gets the token from the cached record
before it is purged -, and confirms its copy `kept` only once the token's own record is read (`_record_read`): a
cached `github` record of the owner (the legacy kind or an identity record) opens to a token whose SHA-256 is the
handed hash, or every `github` record the hub names for the owner was read completely - the legacy kind of a user
read (a record that opens, or `404`) and every identity record of the owner's list cached at its listed version and
opening - and none of them holds the token: a reconnect replaced it, or the owner has none; keeping its hash is
harmless, and the sender drops its row. While a read failed (a refusal, a transport error, a record that does not
verify) or a listed record is missing, outdated or does not open, the copy stays open (`minted_take_waiting ...
reason=record_unread`) and is tried again with the next reconcile, so the sender keeps its row meanwhile. A
disconnect of the owner then revokes the token here exactly as `github.revoke` does on the device that minted it. A
hand-over that does not verify, does not open or names another hash is confirmed `refused`. It waits for the log
instead while this device's platform log does not know the sender yet (`sender_unknown`) or is behind the hub's head
when the sender's certification it knows does not confirm the hand-over (`log_behind`), as `central.renewals` does.

Only IDs, references and codes are logged, never a hash or a token.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.central import role
from agent_runner.central.renewals import LOG_BEHIND, REFUSED, SENDER_UNKNOWN, behind
from agent_runner.credentials import cache, identities
from agent_runner.crypto import central as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import DECERTIFIED
from agent_runner.github import revoke
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/minted-handovers"
CONFIRM = f"{TARGET}/confirm"
COPIES = 8
"""Central executors one request names (the hub's bound of `items`, `agent_hub.central.minted`)."""
ATTRIBUTE = "central_minted"
NOT_FOUND = "not_found"
"""The one refusal of a confirmation that ends the hand-over here: the hub no longer addresses the copy to this
device."""
RECORD_UNREAD = "record_unread"
"""Why a taken hand-over waits: the owner's GitHub record could not be read into the cache yet (`_record_read`)."""
KEPT = "kept"


@dataclass
class Memory:
    """What this daemon knows of the hand-overs: the rows a runner device was told about once (`said`) and the ones it
    was told every executor refused (`refused`), both for the log, and on a central executor the ones it confirmed while
    the desired state still lists them (`done`)."""

    said: set[tuple[str, str]] = field(default_factory=set)
    refused: set[tuple[str, str]] = field(default_factory=set)
    done: set[str] = field(default_factory=set)


def memory_for(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Memory):
        return found
    made = Memory()
    setattr(context, ATTRIBUTE, made)
    return made


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.central {text}\n")
    context.log.flush()


# -- a runner device hands over ----------------------------------------------------------------------------------------


def hands(context: Any, desired: Mapping[str, Any] | None) -> bool:
    """This installation hands its minted tokens over: the hub says the revocation runs centrally, and no valid central
    certificate names this installation."""
    return role.REVOCATION in role.functions(desired) and not role.acting(context, desired)


def _items(context: Any, desired: Mapping[str, Any] | None, owner: str, digest: str) -> list[dict[str, Any]]:
    """The hash sealed for every confirmed central executor but this device, at most `COPIES`, by device."""
    identity = context.identity
    own = identity.device.device_id
    found = [executor for device, executor in sorted(role.executors(context, desired).items()) if device != own]
    ref = crypto.minted_ref(digest)
    items: list[dict[str, Any]] = []
    for executor in found[:COPIES]:
        fields = crypto.minted_fields(sender=own, recipient=executor.device, owner=owner, ref=ref)
        sealed = crypto.seal_minted(executor.kem, identity.keys.signing_key(), fields, token_sha256=digest)
        items.append({"device": executor.device, "seq": executor.seq, **sealed})
    return items


async def hand(context: Any, desired: Mapping[str, Any] | None, owner: str, digest: str) -> None:
    """Hand one remembered token to the central executors (module docstring); the row goes once one kept it."""
    try:
        items = _items(context, desired, owner, digest)
        ref = crypto.minted_ref(digest)
    except CryptoError as exc:
        _line(context, f"minted_failed owner={owner} code={exc.code}")
        return
    if not items:
        _line(context, f"minted_waiting owner={owner} ref={ref} reason=no_executor")
        return
    body = {"owner_id": owner, "ref": ref, "items": items}
    try:
        answer = await cache._sync(context).client.request("POST", TARGET, body)
    except (HubRefusal, HubTransportError) as exc:
        code = f" code={exc.code}" if isinstance(exc, HubRefusal) else ""
        _line(context, f"minted_failed owner={owner} ref={ref} error={type(exc).__name__}{code}")
        return
    if answer.get("handed") is not True:
        return  # no central executor of the owner takes the revocation: this device keeps revoking it itself
    memory = memory_for(context)
    outcome = answer.get("outcome")
    if answer.get("confirmed") is True and outcome == KEPT:
        memory.said.discard((owner, ref))
        memory.refused.discard((owner, ref))
        await revoke.drop_digest(context, owner, digest)
        _line(context, f"minted_handed_over owner={owner} ref={ref} outcome={KEPT}")
    elif outcome == REFUSED:
        # every executor refused its copy: the row stays, this device keeps revoking the token itself, and the
        # doctor's `hardware_only` keeps naming the table until the strip
        if (owner, ref) not in memory.refused:
            memory.refused.add((owner, ref))
            _line(context, f"minted_refused owner={owner} ref={ref}")
    elif (owner, ref) not in memory.said:
        memory.said.add((owner, ref))
        _line(context, f"minted_handing owner={owner} ref={ref} executors={len(items)}")


async def hand_all(context: Any, desired: Mapping[str, Any] | None) -> None:
    """Hand every remembered token over while `hands` (module docstring)."""
    if not hands(context, desired):
        return
    for owner, digest in await revoke.minted(context):
        await hand(context, desired, owner, digest)


# -- a central executor takes ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Handed:
    """One entry of `central.minted`."""

    handover: str
    sender: str
    owner: str
    ref: str
    sealed: str
    sig: str


def _handed(item: object) -> Handed:
    """The entry in its form (`wire.ResponseInvalid` otherwise)."""
    data = wire.obj(item, "central.minted")
    ref, sealed, sig = data.get("ref"), data.get("sealed"), data.get("sig")
    if not isinstance(ref, str) or not isinstance(sealed, str) or not isinstance(sig, str):
        raise wire.ResponseInvalid("central.minted")
    return Handed(
        handover=wire.uuid_text(data.get("handover_id"), "central.minted"),
        sender=wire.uuid_text(data.get("device_id"), "central.minted"),
        owner=wire.uuid_text(data.get("owner_id"), "central.minted"),
        ref=ref,
        sealed=sealed,
        sig=sig,
    )


def opened(context: Any, found: Handed, late: bool = False) -> str:
    """The token hash of a hand-over (64 hex digits), or why there is none: `SENDER_UNKNOWN`, `LOG_BEHIND` or
    `REFUSED`, as `central.renewals.opened` judges a renewal (module docstring)."""
    state = book_for(context).platform_state
    if state is None or found.sender not in state.devices:
        return SENDER_UNKNOWN
    identity = context.identity
    try:
        fields = crypto.minted_fields(
            sender=found.sender, recipient=identity.device.device_id, owner=found.owner, ref=found.ref
        )
    except CryptoError:
        return REFUSED
    signer = b64u_decode(state.certifications[state.devices[found.sender]].sig, 32)
    try:
        crypto.verify_minted(signer, fields, sealed=found.sealed, sig=found.sig)
        verified = state.status(found.sender) != DECERTIFIED
    except CryptoError:
        verified = False
    if not verified:
        return LOG_BEHIND if late else REFUSED
    try:
        return crypto.open_minted(identity.keys.kem_key(), fields, sealed=found.sealed)
    except CryptoError:
        return REFUSED


async def _confirm(context: Any, found: Handed, outcome: str) -> bool:
    """Tell the hub how the copy ended; False when the hub could not be told (tried again with the next reconcile): a
    transport error or any refusal but `not_found` (a `429 rate_limited`, a `503 unavailable`, ...)."""
    body = {"handover_id": found.handover, "outcome": outcome}
    try:
        await cache._sync(context).client.request("POST", CONFIRM, body)
    except HubTransportError as exc:
        _line(context, f"minted_confirm_failed handover={found.handover} error={type(exc).__name__}")
        return False
    except HubRefusal as exc:
        if exc.code != NOT_FOUND:
            _line(context, f"minted_confirm_failed handover={found.handover} error=HubRefusal code={exc.code}")
            return False
        # the hub no longer addresses it to this device: nothing is left to confirm
        _line(context, f"minted_confirm_refused handover={found.handover} code={exc.code}")
    else:
        _line(context, f"minted_confirmed handover={found.handover} owner={found.owner} outcome={outcome}")
    return True


def _holds(body: Mapping[str, Any], digest: str) -> bool:
    token = body.get("token")
    return isinstance(token, str) and revoke.digest(token) == digest


async def _token_cached(context: Any, owner: str, digest: str) -> bool:
    """A `github` record of the owner in this device's cache - the legacy kind or an identity record - opens to the
    token whose SHA-256 is `digest`: the record a disconnect of that account purges, so the revocation gets the token.
    A record that does not open here counts as none."""
    async with session(context.pool) as conn:
        legacy = await cache.cached(conn, owner, identities.KIND)
        found = await identities.cached_of(conn, owner)
    if legacy is not None:
        try:
            body = await cache.open_record(context, owner, identities.KIND, legacy[1])
        except cache.CredentialUnavailable:
            pass
        else:
            matched = _holds(body, digest)
            body.clear()
            if matched:
                return True
    for one in found:
        try:
            async with identities.opened(context, one) as body:
                if _holds(body, digest):
                    return True
        except cache.CredentialUnavailable:
            continue
    return False


async def _opens(context: Any, owner: str, record: Mapping[str, Any]) -> bool:
    """The cached legacy record of the owner opens here (its body is cleared at once)."""
    try:
        body = await cache.open_record(context, owner, identities.KIND, record)
    except cache.CredentialUnavailable:
        return False
    body.clear()
    return True


async def _read_completely(context: Any, owner: str) -> bool:
    """Every `github` record the hub names for the owner is in this device's cache and opens: the legacy kind of a user
    was read (a record that opens, or `404`; an organization of this device has none) and every identity record of the
    owner's list is cached at its listed version and opens. False while a read failed or a listed record is missing,
    outdated or does not open."""
    if owner not in book_for(context).acting_orgs():
        try:
            legacy = await cache.fetch(context, owner, identities.KIND)
        except Exception:  # a refusal, a transport error or a record that does not verify: not read
            return False
        if legacy is not None and not await _opens(context, owner, legacy):
            return False
    listed = await identities.listing(context, owner)
    if listed is None:
        return False
    async with session(context.pool) as conn:
        held = {found.id: found for found in await identities.cached_of(conn, owner)}
    for identity_id, version in sorted(listed.items()):
        found = held.get(identity_id)
        if found is None or found.version != version:
            return False
        try:
            async with identities.opened(context, found):
                pass
        except cache.CredentialUnavailable:
            return False
    return True


async def _record_read(context: Any, owner: str, digest: str) -> bool:
    """The token's record is settled (module docstring): the revocation opens the token from the cached record before it
    is purged. True when a cached `github` record of the owner opens to the token of `digest` after the refresh, or when
    every record the hub names for the owner was read completely (`_read_completely`) - then none of them holds the
    token any more (a reconnect replaced it, or the owner has none), and keeping its hash is harmless; False while a
    read failed or a listed record is missing, outdated or does not open, so the copy is not confirmed yet."""
    await identities.refresh(context, owner)  # a user's legacy kinds and every GitHub identity record of the owner
    if await _token_cached(context, owner, digest):
        return True
    return await _read_completely(context, owner)


async def _take_one(context: Any, memory: Memory, found: Handed, late: bool) -> None:
    if found.handover in memory.done:
        return
    row = opened(context, found, late)
    if row in (SENDER_UNKNOWN, LOG_BEHIND):
        _line(context, f"minted_take_waiting handover={found.handover} reason={row}")
        return
    if row == REFUSED:
        _line(context, f"minted_take_refused handover={found.handover} owner={found.owner}")
        outcome = REFUSED
    else:
        await revoke.keep_digest(context, found.owner, row)
        if not await _record_read(context, found.owner, row):
            _line(context, f"minted_take_waiting handover={found.handover} reason={RECORD_UNREAD}")
            return
        _line(context, f"minted_taken handover={found.handover} owner={found.owner} ref={found.ref}")
        outcome = KEPT
    if await _confirm(context, found, outcome):
        memory.done.add(found.handover)


async def take(context: Any, desired: Mapping[str, Any] | None) -> None:
    """Take the minted tokens handed to this central executor and confirm each copy (module docstring)."""
    if not role.acting(context, desired):
        return
    listed = role.section(desired).get("minted")
    memory = memory_for(context)
    late = behind(context, desired)
    seen: set[str] = set()
    for item in listed if isinstance(listed, list) else []:
        try:
            found = _handed(item)
        except wire.ResponseInvalid:
            _line(context, "minted_take_failed error=response_invalid")
            continue
        seen.add(found.handover)
        await _take_one(context, memory, found, late)
    memory.done &= seen  # the hub lists a confirmed hand-over no more: nothing to remember
