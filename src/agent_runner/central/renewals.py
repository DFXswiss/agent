"""Pending renewals between a runner device and the central executor (rule E-62, ADR-538 section 6, step P2;
05-runner.md section 10.6b; hub side `agent_hub.central.renewals`, 04-crypto.md section 4.15c).

A renewal of a further subscription holds the provider's new refresh token in a table of its kind
(`quota.renewal.further_table`) until the hub confirmed the record's next version (`quota.renewal`,
`quota.program_renewal`, ADR-092 section 2). Once the hub says the measurement runs centrally (`central.functions`
names `measurement`), it accepts that write only from the measuring central executor.

**On a runner device** (`hands`, `hand`; called by `quota.further` and `quota.program_renewal` for every pending row
on every tick, as the write was before): the row is sealed to the device key of every central executor this device's
own check confirms (`role.executors`: the root's signature and the verified platform log) and signed with this
device's key, and sent with `POST /v1/device/renewal-handovers`. The hub answers what happens to it:

- `handed: false` - the owner is not measured centrally (or the record is gone): this device writes the renewal itself,
  as before (`hand` answers False);
- `handed: true` - a central executor writes it; this device keeps its row and asks again with the next tick;
- the request names the generation of the renewal, the digest of the signature of the record it replaces
  (`crypto.renewal_generation`): a record deleted and created again under its ID reaches its old versions again, and
  the end of the former login's renewal must not end this one. A hub below `central.api` `GENERATIONS` knows none. It
  gets the hand-over in the older form, so an executor still writes it, but nothing it says ends the row
  (`handover_unproven`): the updated hub is asked again with the generation;
- `confirmed: true` - an executor ended it (`written`, `gone`, `superseded`) or the newest copy of every executor is
  `refused` (that `outcome`): this device deletes its row, and unless it was `written` what it noted of the version
  the renewal was to write (`quota.refusals`), which is another login's then. While one copy is refused and another -
  of another executor or of the same executor's newer certification - is still open, the hub answers
  `confirmed: false` and the row stays (`agent_hub.central.renewals`).

One request names at most `COPIES` executors, so the row goes to all of them in several (`_told`). The hub takes only
executors that may write this renewal and answers a request without one `params_invalid`: the next batch is asked then,
so an executor is reached wherever it sorts. `refused` counts only as the answer to the last batch, because an
executor of a later one may still open its copy.

A refusal, a transport error or no confirmed central executor leaves the row as it is, says so in the log
(`runner.central`) and is tried again with the next tick: this device never writes a renewal the hub did not hand
back to it.

**On a central executor** (`take`; only while a valid central certificate names this installation, `role.acting`):
for every hand-over the desired state lists (`central.renewals`) it checks the sender's signature with the sender's
key from its own verified platform log, opens the seal with its device key, checks that the two sealed records are the
record and versions the fields name and of one subscription kind this release knows, that the replaced record yields the
generation when the entry names one (a runner of an older release names none), and keeps the row as its own
pending renewal; the `quota` task then writes it like every renewal of this device (`quota.renewal.flush`,
`quota.program_renewal`), which also settles a record that changed meanwhile. When the row is gone it confirms the
hand-over with how it ended (`written`, `gone`, `superseded`). A hand-over that does not verify, does not open or
holds other records is confirmed `refused`, so it does not hold up the next ones; the hub then closes only this
executor's copy. An entry that fails in any other way is logged by its error's name (`take_failed`) and tried again with
the next state; the entries after it are taken in the same tick.
A hand-over waits for the log instead while this device's platform log does not know its sender yet
(`sender_unknown`), and while that log is behind the hub's head (`central.platform_head`, `behind`) when the sender's
certification it knows is decertified or does not verify the signature (`log_behind`): the sender may be certified
again with new keys in the entries it does not have yet (ADR-471). Only at the hub's head is such a hand-over refused.
A record this device is itself writing a renewal for, or of which it took another hand-over that is not confirmed yet,
is taken after that one ended. A taken hand-over the hub no longer lists (another executor closed every copy with its
outcome) is forgotten (`take_closed`), so the next hand-over of its record does
not wait for it. A confirmed hand-over a later state of the hub still lists was not closed: the hub skips a confirmation
that does not name the generation of its row, as hub code of before sends one to the store. It is confirmed again with
the same outcome, not taken again.

The tokens stay inside the sealed records, which only open under the owner's `CK`; nothing of a hand-over is logged
but IDs and codes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from agent_runner.central import role
from agent_runner.credentials import cache
from agent_runner.crypto import central as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import DECERTIFIED
from agent_runner.orgs.book import book_for
from agent_runner.quota import renewal
from agent_runner.reconcile import wire
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/renewal-handovers"
CONFIRM = f"{TARGET}/confirm"
COPIES = 8
"""Central executors one request names (the hub's bound of `items`, `agent_hub.central.renewals`)."""
NOBODY = "params_invalid"
"""The hub's refusal of a hand-over none of whose executors may take it."""
ATTRIBUTE = "central_renewals"
REFUSED = "refused"
SENDER_UNKNOWN = "sender_unknown"
LOG_BEHIND = "log_behind"
"""Why a hand-over waits (`opened`): this device's verified platform log does not know its sender yet, or is behind the
hub's head while the sender's certification it knows does not confirm the hand-over."""
GENERATIONS = 4
"""The `central.api` from which the hub tells the generations of a renewal apart (03-api.md section 6.1)."""
ENDED = {"written": "written", "gone": "gone", "newer_login": "superseded"}
"""Why a pending row went (`quota.renewal.went`) -> the outcome of its hand-over."""


@dataclass
class Memory:
    """What this daemon knows of the hand-overs: the ones a runner device was told about once (`said`, for the log, and
    `unproven`, the ones an older hub said ended; each record, replaced version and generation), and on a central
    executor the ones it took (`taken`: hand-over -> record) and the ones it confirmed while the desired state still
    lists them (`done`: hand-over -> its outcome and the list it was confirmed from; a state read before the
    confirmation is not taken again). A hand-over is the hub's copy of one generation, so its ID tells two generations
    of a record apart."""

    said: set[tuple[str, int, str]] = field(default_factory=set)
    unproven: set[tuple[str, int, str]] = field(default_factory=set)
    taken: dict[str, str] = field(default_factory=dict)
    done: dict[str, tuple[str, object]] = field(default_factory=dict)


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


class Waiting(Protocol):
    """A pending renewal of a further record, whatever its kind."""

    @property
    def id(self) -> str: ...
    @property
    def owner(self) -> str: ...
    @property
    def base_version(self) -> int: ...
    @property
    def base_record(self) -> Mapping[str, Any]: ...
    @property
    def record(self) -> Mapping[str, Any]: ...


def tells_generations(desired: Mapping[str, Any] | None) -> bool:
    """The hub keeps the generations of a renewal apart: its `central.api` is an integer of at least `GENERATIONS`."""
    level = role.section(desired).get("api")
    return isinstance(level, int) and not isinstance(level, bool) and level >= GENERATIONS


def _items(
    context: Any, desired: Mapping[str, Any] | None, item: Waiting, generation: str | None
) -> list[dict[str, Any]]:
    """The row sealed for every confirmed central executor but this device, by device, each signed for the `generation`
    when the hub knows it."""
    identity = context.identity
    own = identity.device.device_id
    found = [executor for device, executor in sorted(role.executors(context, desired).items()) if device != own]
    items: list[dict[str, Any]] = []
    for executor in found:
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
        if generation is not None:
            signer = identity.keys.signing_key()
            sealed["generation_sig"] = crypto.sign_generation(signer, fields, generation, sealed=sealed["sealed"])
        items.append({"device": executor.device, "seq": executor.seq, **sealed})
    return items


async def _told(context: Any, body: Mapping[str, Any], items: list[dict[str, Any]]) -> dict[str, object]:
    """The hub's answer to the hand-over of `items`, in batches of `COPIES` (module docstring): the one that ends the
    renewal or hands it back, else that to the last batch the hub took; its refusal when it took none."""
    answer: dict[str, object] | None = None
    refusal: HubRefusal | None = None
    for at in range(0, len(items), COPIES):
        batch = {**body, "items": items[at : at + COPIES]}
        try:
            answer = await cache._sync(context).client.request("POST", TARGET, batch)
        except HubRefusal as exc:
            if exc.code != NOBODY:
                raise
            refusal = exc
            continue
        if answer.get("handed") is not True:
            break
        if answer.get("confirmed") is True and answer.get("outcome") != REFUSED:
            break
    if answer is None:
        raise refusal or HubTransportError("response_invalid")
    return answer


async def hand[Row: Waiting](
    context: Any, desired: Mapping[str, Any] | None, item: Row, end: Callable[..., Awaitable[None]] = renewal._end
) -> bool:
    """Hand one pending renewal to the central executors (module docstring); False when the hub says this device
    writes it itself. `end` deletes the row, with the reason and the version that stands (`quota.renewal._end`)."""
    known = tells_generations(desired)
    try:
        generation = crypto.renewal_generation(item.base_record)
        items = _items(context, desired, item, generation if known else None)
    except CryptoError as exc:
        _line(context, f"handover_failed id={item.id} code={exc.code}")
        return True
    if not items:
        _line(context, f"handover_waiting id={item.id} reason=no_executor")
        return True
    body = {"subscription_id": item.id, "owner_id": item.owner, "base_version": item.base_version}
    if known:
        body["generation"] = generation
    try:
        answer = await _told(context, body, items)
    except (HubRefusal, HubTransportError) as exc:
        code = f" code={exc.code}" if isinstance(exc, HubRefusal) else ""
        _line(context, f"handover_failed id={item.id} error={type(exc).__name__}{code}")
        return True
    if answer.get("handed") is not True:
        return False
    memory, this = memory_for(context), (item.id, item.base_version, generation)
    if answer.get("confirmed") is True and not known:
        if this not in memory.unproven:
            memory.unproven.add(this)
            _line(context, f"handover_unproven id={item.id} base={item.base_version} reason=hub_api")
    elif answer.get("confirmed") is True:
        memory.said.discard(this)
        memory.unproven.discard(this)
        outcome = answer.get("outcome")
        stands = item.base_version + 1 if outcome == renewal.WRITTEN else None
        await end(context, item, f"handed_over_{outcome}", stands=stands)
    elif this not in memory.said:
        memory.said.add(this)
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
    generation: str | None = None
    generation_sig: str | None = None


def _handed(item: object) -> Handed:
    """The entry in its form (`wire.ResponseInvalid` otherwise)."""
    data = wire.obj(item, "central.renewals")
    sealed, sig = data.get("sealed"), data.get("sig")
    generation, generation_sig = data.get("generation"), data.get("generation_sig")
    if not isinstance(sealed, str) or not isinstance(sig, str):
        raise wire.ResponseInvalid("central.renewals")
    if not isinstance(generation, str | None) or not isinstance(generation_sig, str | None):
        raise wire.ResponseInvalid("central.renewals")
    if (generation is None) != (generation_sig is None):
        raise wire.ResponseInvalid("central.renewals")
    return Handed(
        handover=wire.uuid_text(data.get("handover_id"), "central.renewals"),
        sender=wire.uuid_text(data.get("device_id"), "central.renewals"),
        subscription=wire.uuid_text(data.get("subscription_id"), "central.renewals"),
        owner=wire.uuid_text(data.get("owner_id"), "central.renewals"),
        base_version=wire.seq(data.get("base_version"), "central.renewals", 0),
        sealed=sealed,
        sig=sig,
        generation=generation,
        generation_sig=generation_sig,
    )


def _names(record: object, found: Handed, version: int) -> bool:
    """The sealed record is the named record of the named owner in `version`."""
    header = record.get("header") if isinstance(record, Mapping) else None
    if not isinstance(header, Mapping):
        return False
    return (header.get("id"), header.get("owner"), header.get("version")) == (found.subscription, found.owner, version)


def _kind(record: object) -> str | None:
    """The subscription kind of this release the sealed record names (`_names` checked its header), None for anything
    else: the sender wrote the header, so its `kind` may be a value of any type."""
    kind = cast(Mapping[str, Any], record)["header"].get("kind")
    return kind if isinstance(kind, str) and kind in SUBSCRIPTION_KINDS else None


def behind(context: Any, desired: Mapping[str, Any] | None) -> bool:
    """This device's verified platform log is behind the hub's head (`central.platform_head`), or the hub named none:
    a sender may be certified again with other keys in the entries it does not have yet (ADR-471)."""
    head = role.section(desired).get("platform_head")
    local = book_for(context).platform_head
    return not isinstance(head, int) or isinstance(head, bool) or local is None or local.seq < head


def opened(context: Any, found: Handed, late: bool = False) -> renewal.Pending | str:
    """The pending row of a hand-over, or why there is none (module docstring): `SENDER_UNKNOWN` while this device's
    verified platform log does not know its sender yet; a sender it shows decertified or a signature that fails is
    `LOG_BEHIND` while that log is behind the hub's head (`late`, `behind`) and `REFUSED` at the head; a seal that
    does not open or records that are not the named ones are `REFUSED` (they do not depend on the log)."""
    state = book_for(context).platform_state
    if state is None or found.sender not in state.devices:
        return SENDER_UNKNOWN
    identity = context.identity
    try:
        fields = crypto.renewal_fields(
            sender=found.sender,
            recipient=identity.device.device_id,
            subscription=found.subscription,
            owner=found.owner,
            base_version=found.base_version,
        )
    except CryptoError:
        return REFUSED
    signer = b64u_decode(state.certifications[state.devices[found.sender]].sig, 32)
    try:
        crypto.verify_renewal(signer, fields, sealed=found.sealed, sig=found.sig)
        if found.generation is not None:
            crypto.verify_generation(signer, fields, found.generation, sealed=found.sealed, sig=found.generation_sig)
        verified = state.status(found.sender) != DECERTIFIED
    except CryptoError:
        verified = False
    if not verified:
        return LOG_BEHIND if late else REFUSED
    try:
        records = crypto.open_renewal(identity.keys.kem_key(), fields, sealed=found.sealed)
        base, record = records["base_record"], records["record"]
        generation = None if found.generation is None else crypto.renewal_generation(base)
    except CryptoError:
        return REFUSED
    named = _names(base, found, found.base_version) and _names(record, found, found.base_version + 1)
    # one of another kind would be written by the rules of a kind it is not
    if not named or generation != found.generation or _kind(base) is None or _kind(record) != _kind(base):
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


async def _take_one(context: Any, memory: Memory, found: Handed, listed: object, late: bool) -> None:
    if found.handover in memory.done:
        outcome, seen = memory.done[found.handover]
        if seen is not listed and await _confirm(context, found, outcome):  # a later state lists it still
            memory.done[found.handover] = (outcome, listed)
        return
    ended = renewal.watched(context)
    waiting = await renewal.waits(context, found.subscription)
    if found.handover in memory.taken:
        reason = ended.get(found.subscription)
        if waiting and reason is None:
            return
        # with a reason the row of this hand-over went; one that waits now is a later renewal, of another login perhaps
        outcome = ENDED.get(reason or "", "written")
        if await _confirm(context, found, outcome):
            del memory.taken[found.handover]
            memory.done[found.handover] = (outcome, listed)
            ended.pop(found.subscription, None)  # one hand-over of a record is taken at a time
        return
    if waiting or found.subscription in memory.taken.values():
        # a renewal of this record is being written here, or a taken one is not confirmed yet (its outcome is kept in
        # `ended` until then): this one is taken once that one ended
        return
    row = opened(context, found, late)
    if row == REFUSED:
        _line(context, f"take_refused handover={found.handover} id={found.subscription}")
        if await _confirm(context, found, REFUSED):
            memory.done[found.handover] = (REFUSED, listed)
    elif isinstance(row, str):
        _line(context, f"take_waiting handover={found.handover} reason={row}")
    else:
        ended[found.subscription] = None
        try:
            await renewal._keep(context, row)
        except BaseException:
            ended.pop(found.subscription, None)  # nothing of it waits here: nobody watches it
            raise
        memory.taken[found.handover] = found.subscription
        _line(context, f"taken handover={found.handover} id={found.subscription} base={found.base_version}")


async def take(context: Any, desired: Mapping[str, Any] | None) -> None:
    """Take the renewals handed to this central executor and confirm the ones that ended (module docstring)."""
    if not role.acting(context, desired):
        return
    listed = role.section(desired).get("renewals")
    memory = memory_for(context)
    late = behind(context, desired)
    seen: set[str] = set()
    for item in listed if isinstance(listed, list) else []:
        try:
            found = _handed(item)
        except wire.ResponseInvalid:
            _line(context, "take_failed error=response_invalid")
            continue
        seen.add(found.handover)
        try:
            await _take_one(context, memory, found, listed, late)
        except Exception as exc:  # one entry never holds up the ones after it, nor the rest of the tick
            _line(context, f"take_failed handover={found.handover} error={type(exc).__name__}")
    # the hub lists a confirmed hand-over no more: nothing to remember
    memory.done = {handover: ended for handover, ended in memory.done.items() if handover in seen}
    if isinstance(listed, list):
        # a taken hand-over the hub lists no more was closed by another executor (`written`, `gone`
        # and `superseded` close every copy): nothing is left to confirm here, and a later hand-over
        # of its record must not wait for it; a pending row of the record that is still being
        # written here holds the next one back by itself (`waiting`)
        ended = renewal.watched(context)
        for handover, subscription in list(memory.taken.items()):
            if handover not in seen:
                del memory.taken[handover]
                ended.pop(subscription, None)
                _line(context, f"take_closed handover={handover} id={subscription}")
