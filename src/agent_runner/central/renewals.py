"""Pending renewals between a runner device and the central executor (rule E-62, ADR-538 section 6, step P2;
05-runner.md section 10.6b; hub side `agent_hub.central.renewals`, 04-crypto.md section 4.15b).

A renewal of a further subscription holds the provider's new refresh token in `runner.subscription_renewal` until the
hub confirmed the record's next version (`quota.renewal`, ADR-092 section 2). Once the hub says the measurement runs
centrally (`central.functions` names `measurement`), it accepts that write only from the measuring central executor.

**On a runner device** (`hands`, `hand`; called by `quota.further` for every pending row on every tick, as the write
was before): the row is sealed to the device key of every central executor this device's own check confirms
(`role.executors`: the root's signature and the verified platform log) and signed with this device's key, and sent
with `POST /v1/device/renewal-handovers`. The hub answers what happens to it:

- `handed: false` - the owner is not measured centrally (or the record is gone): this device writes the renewal itself,
  as before (`hand` answers False);
- `handed: true` - a central executor writes it; this device keeps its row and asks again with the next tick;
- `confirmed: true` - a central executor confirmed it with `outcome`: this device deletes its row.

A refusal, a transport error or no confirmed central executor leaves the row as it is, says so in the log
(`runner.central`) and is tried again with the next tick: this device never writes a renewal the hub did not hand
back to it.

**On a central executor** (`take`; only while a valid central certificate names this installation, `role.acting`):
for every hand-over the desired state lists (`central.renewals`) it checks the sender's signature with the sender's
key from its own verified platform log, opens the seal with its device key, checks that the two sealed records are
the record and versions the fields name, and keeps the row as its own pending renewal; the `quota` task then writes
it like every renewal of this device (`quota.renewal.flush`), which also settles a record that changed meanwhile.
When the row is gone it confirms the hand-over with how it ended (`written`, `gone`, `superseded`). A hand-over that
does not verify, does not open or holds other records is confirmed `refused`, so it does not hold up the next ones; a
hand-over of a sender this device's platform log does not know yet waits for the log. A record this device is itself
writing a renewal for is taken after that write ended.

The tokens stay inside the sealed records, which only open under the owner's `CK`; nothing of a hand-over is logged
but IDs and codes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.central import role
from agent_runner.credentials import cache
from agent_runner.crypto import central as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import DECERTIFIED
from agent_runner.orgs.book import book_for
from agent_runner.quota import renewal
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/renewal-handovers"
CONFIRM = f"{TARGET}/confirm"
COPIES = 8
"""Central executors one request names (the hub's bound of `items`, `agent_hub.central.renewals`)."""
ATTRIBUTE = "central_renewals"
REFUSED = "refused"
ENDED = {"written": "written", "gone": "gone", "newer_login": "superseded"}
"""Why a pending row went (`quota.renewal._drop`) -> the outcome of its hand-over."""


@dataclass
class Memory:
    """What this daemon knows of the hand-overs: the ones a runner device was told about once (`said`, for the log),
    and on a central executor the ones it took (`taken`: hand-over -> record) and the ones it confirmed while the
    desired state still lists them (`done`: a state read before the confirmation is not taken again)."""

    said: set[tuple[str, int]] = field(default_factory=set)
    taken: dict[str, str] = field(default_factory=dict)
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
    """This installation hands its pending renewals over: the hub says the measurement runs centrally, and no valid
    central certificate names this installation."""
    return role.MEASUREMENT in role.functions(desired) and not role.acting(context, desired)


def _items(context: Any, desired: Mapping[str, Any] | None, item: renewal.Pending) -> list[dict[str, str]]:
    """The row sealed for every confirmed central executor but this device, at most `COPIES`, by device."""
    identity = context.identity
    own = identity.device.device_id
    found = [executor for device, executor in sorted(role.executors(context, desired).items()) if device != own]
    items: list[dict[str, str]] = []
    for executor in found[:COPIES]:
        fields = crypto.renewal_fields(
            sender=own,
            recipient=executor.device,
            subscription=item.id,
            owner=item.owner,
            base_version=item.base_version,
        )
        sealed = crypto.seal_renewal(
            executor.kem,
            identity.keys.signing_key(),
            fields,
            base_record=dict(item.base_record),
            record=dict(item.record),
        )
        items.append({"device": executor.device, **sealed})
    return items


async def hand(context: Any, desired: Mapping[str, Any] | None, item: renewal.Pending) -> bool:
    """Hand one pending renewal to the central executors (module docstring); False when the hub says this device
    writes it itself."""
    try:
        items = _items(context, desired, item)
    except CryptoError as exc:
        _line(context, f"handover_failed id={item.id} code={exc.code}")
        return True
    if not items:
        _line(context, f"handover_waiting id={item.id} reason=no_executor")
        return True
    body = {"subscription_id": item.id, "owner_id": item.owner, "base_version": item.base_version, "items": items}
    try:
        answer = await cache._sync(context).client.request("POST", TARGET, body)
    except (HubRefusal, HubTransportError) as exc:
        code = f" code={exc.code}" if isinstance(exc, HubRefusal) else ""
        _line(context, f"handover_failed id={item.id} error={type(exc).__name__}{code}")
        return True
    if answer.get("handed") is not True:
        return False
    said = memory_for(context).said
    if answer.get("confirmed") is True:
        said.discard((item.id, item.base_version))
        await renewal._drop(context, item.id, f"handed_over_{answer.get('outcome')}")
    elif (item.id, item.base_version) not in said:
        said.add((item.id, item.base_version))
        _line(context, f"handed_over id={item.id} base={item.base_version} executors={len(items)}")
    return True


# -- a central executor takes ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Handed:
    """One entry of `central.renewals`."""

    handover: str
    sender: str
    subscription: str
    owner: str
    base_version: int
    sealed: str
    sig: str


def _handed(item: object) -> Handed:
    """The entry in its form (`wire.ResponseInvalid` otherwise)."""
    data = wire.obj(item, "central.renewals")
    sealed, sig = data.get("sealed"), data.get("sig")
    if not isinstance(sealed, str) or not isinstance(sig, str):
        raise wire.ResponseInvalid("central.renewals")
    return Handed(
        handover=wire.uuid_text(data.get("handover_id"), "central.renewals"),
        sender=wire.uuid_text(data.get("device_id"), "central.renewals"),
        subscription=wire.uuid_text(data.get("subscription_id"), "central.renewals"),
        owner=wire.uuid_text(data.get("owner_id"), "central.renewals"),
        base_version=wire.seq(data.get("base_version"), "central.renewals", 0),
        sealed=sealed,
        sig=sig,
    )


def _names(record: object, found: Handed, version: int) -> bool:
    """The sealed record is the named record of the named owner in `version`."""
    header = record.get("header") if isinstance(record, Mapping) else None
    if not isinstance(header, Mapping):
        return False
    return (header.get("id"), header.get("owner"), header.get("version")) == (found.subscription, found.owner, version)


def opened(context: Any, found: Handed) -> renewal.Pending | str | None:
    """The pending row of a hand-over; `REFUSED` when it does not verify, open or name its records; None while this
    device's verified platform log does not know its sender yet (module docstring)."""
    state = book_for(context).platform_state
    if state is None or found.sender not in state.devices:
        return None
    if state.status(found.sender) == DECERTIFIED:
        return REFUSED
    signer = b64u_decode(state.certifications[state.devices[found.sender]].sig, 32)
    identity = context.identity
    try:
        fields = crypto.renewal_fields(
            sender=found.sender,
            recipient=identity.device.device_id,
            subscription=found.subscription,
            owner=found.owner,
            base_version=found.base_version,
        )
        crypto.verify_renewal(signer, fields, sealed=found.sealed, sig=found.sig)
        records = crypto.open_renewal(identity.keys.kem_key(), fields, sealed=found.sealed)
    except CryptoError:
        return REFUSED
    base, record = records["base_record"], records["record"]
    if not _names(base, found, found.base_version) or not _names(record, found, found.base_version + 1):
        return REFUSED
    return renewal.Pending(
        found.subscription,
        found.owner,
        found.base_version,
        cast(Mapping[str, Any], base),
        cast(Mapping[str, Any], record),
    )


async def _confirm(context: Any, found: Handed, outcome: str) -> bool:
    """Tell the hub how the hand-over ended; False when the hub could not be told (tried again with the next tick)."""
    body = {"handover_id": found.handover, "outcome": outcome}
    try:
        await cache._sync(context).client.request("POST", CONFIRM, body)
    except HubTransportError as exc:
        _line(context, f"confirm_failed handover={found.handover} error={type(exc).__name__}")
        return False
    except HubRefusal as exc:
        # the hub no longer addresses it to this device: nothing is left to confirm
        _line(context, f"confirm_refused handover={found.handover} code={exc.code}")
    else:
        _line(context, f"confirmed handover={found.handover} id={found.subscription} outcome={outcome}")
    return True


async def _take_one(context: Any, memory: Memory, found: Handed) -> None:
    if found.handover in memory.done:
        return
    ended = renewal.watched(context)
    waiting = await renewal.pending(context, found.subscription)
    if found.handover in memory.taken:
        if not waiting and await _confirm(context, found, ENDED.get(ended.get(found.subscription) or "", "written")):
            del memory.taken[found.handover]
            memory.done.add(found.handover)
            ended.pop(found.subscription, None)  # one hand-over of a record is taken at a time
        return
    if waiting:
        return  # a renewal of this record is being written here: this one is taken once that one ended
    row = opened(context, found)
    if row is None:
        _line(context, f"take_waiting handover={found.handover} reason=sender_unknown")
    elif isinstance(row, str):
        _line(context, f"take_refused handover={found.handover} id={found.subscription}")
        if await _confirm(context, found, REFUSED):
            memory.done.add(found.handover)
    else:
        ended[found.subscription] = None
        await renewal._keep(context, row)
        memory.taken[found.handover] = found.subscription
        _line(context, f"taken handover={found.handover} id={found.subscription} base={found.base_version}")


async def take(context: Any, desired: Mapping[str, Any] | None) -> None:
    """Take the renewals handed to this central executor and confirm the ones that ended (module docstring)."""
    if not role.acting(context, desired):
        return
    listed = role.section(desired).get("renewals")
    memory = memory_for(context)
    seen: set[str] = set()
    for item in listed if isinstance(listed, list) else []:
        try:
            found = _handed(item)
        except wire.ResponseInvalid:
            _line(context, "take_failed error=response_invalid")
            continue
        seen.add(found.handover)
        await _take_one(context, memory, found)
    memory.done &= seen  # the hub lists a confirmed hand-over no more: nothing to remember
