"""The platform key on a platform device (ADR-470, rule E-50; 04-crypto.md section 4.15, 05-runner.md section 2.5b).

One reconcile step (order 35: after the device's own wraps, before credentials are used) on a **certified platform
device** only; a device of an organization never takes part. Everything it trusts comes from the platform log it
verified with its configured root key, never from the hub:

1. `GET /v1/device/platform-key`: the certificates of the epochs (verified under the root key) and the wraps of the
   platform key for this device. A wrap is taken when its wrapper is the root (`wrapped_by` empty) or a platform device
   the verified log certifies now, its signature verifies under that key and the opened key's public half equals the
   certificate's `kem` (key confirmation); it is stored sealed with the storage key (`orgs.keys`, scope `platform`,
   source `platform`).
2. The users' credential keys sealed for an epoch the device holds (the same answer, page by page): a wrap is taken
   when its wrapper is a platform device the verified log certifies now, the signature verifies and the key opens;
   it is stored as the user's `CK` of that epoch (scope `cred`, source `platform`, with its wrapper). A user's key from
   a membership log is no wrapper: a key one organization's log names counts only inside that organization (the user
   as wrapper needs the identity anchor of the platform log, ADR-470 section 6 b). A slot the device already holds is
   left as it is, except a slot held by a former agent's key, which the user's key from this source replaces
   (`orgs.keys`). Only a row of a certified platform device counts as sealed; any other row is sealed anew (the hub
   replaces a row whose wrapper is no active platform device any more). Before that, every `CK` the device took this
   way under a wrapper certification its verified log no longer holds valid (also after a new certification of the
   same device) is dropped (`drop`): a wrong `CK` a device sealed ends with
   its decertification and is never sealed again; the user's `CK` then comes again from a certified device's row.
   A former agent's key above the newest epoch then left from any other source is dropped with it
   (`orgs.keys.drop_former_above`).
3. Catch-up: the newest epoch the device holds that is **usable** (the verified log reaches the certificate's `seq`,
   has no `device_decertify` after it, and the epoch is one more than the number of device decertifications in the
   log, as the operator derives it) is wrapped for every platform device the hub lists as `missing` that the
   verified log certifies now (its X25519 key from the log), and every `CK` the device holds for a user from its own
   source (a wrap or a package: not for an organization, not one only a former agent made, never one it took through
   the platform key) is sealed for that epoch unless the hub listed it already. So every sealed row names a wrapper
   that holds the key itself, and dropping the keys of a decertified wrapper reaches every copy. At most
   `MAX_UPLOAD` wraps per run, each slot once per daemon (`done`); a refused request is halved until the refused wraps
   are isolated, and those wait until the verified platform log advances (as the catch-up of `catchup.reconcile`).

Refused items are logged (`runner.platform_key`), never stored. Nothing here changes a key the device already holds,
except a former agent's key (step 2).
The step never halts the reconcile run (`step`): a failure is logged and the next run tries again.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto import platformkey as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import CERTIFIED, PlatformState
from agent_runner.crypto.log.state import USER
from agent_runner.crypto.log.wraps import CRED
from agent_runner.orgs.book import OrgBook
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import (
    FORMER_AGENT,
    PLATFORM,
    drop_platform_creds,
    load_scope_key,
    platform_cred_wrappers,
    store_scope_key,
)
from agent_runner.sync.http import HubRefusal

SCOPE = "platform"
SCOPE_ID = "00000000-0000-0000-0000-000000000000"
TARGET = "/v1/device/platform-key"
UPLOAD = "/v1/device/platform-key/wraps"
MAX_PAGES = 50
MAX_UPLOAD = 200
REFUSALS = frozenset({"wrap_unauthorized", "header_invalid", "signature_invalid", "request_invalid"})
ATTRIBUTE = "platform_key_memory"

Slot = tuple[str, ...]
Held = dict[tuple[str, str, int], str]
Upload = tuple[Slot, dict[str, object]]


@dataclass
class Memory:
    """Slots uploaded by this daemon (`done`) and slots the hub refused at a verified platform head (`refused`)."""

    done: set[Slot] = field(default_factory=set)
    refused: dict[Slot, int] = field(default_factory=dict)


@dataclass
class Seen:
    """What the hub's answer of this run named: the verified certificates, the devices without the newest epoch and
    the credential keys already sealed for the platform key."""

    certs: dict[int, dict[str, object]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    sealed: set[tuple[str, int, int]] = field(default_factory=set)


def memory_for(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Memory):
        return found
    made = Memory()
    setattr(context, ATTRIBUTE, made)
    return made


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.platform_key {text}\n")
    context.log.flush()


def certificates(root: str, items: Iterable[object]) -> dict[int, dict[str, object]]:
    """`epoch -> body` of the certificates that verify under the root key (others are left out)."""
    found: dict[int, dict[str, object]] = {}
    for item in items:
        try:
            body = crypto.verify_certificate(b64u_decode(root, 32), item)
        except CryptoError:
            continue
        found[cast(int, body["epoch"])] = body
    return found


def usable(state: PlatformState, body: Mapping[str, object]) -> bool:
    """New secrets may be sealed for the epoch: the verified log reaches the certificate's `seq`, has no
    `device_decertify` after it, and the epoch is one more than the number of device decertifications (the operator
    derives the epoch from the log, ADR-470 section 2): an old epoch certified again under a later `seq` never
    counts."""
    seq = cast(int, body["seq"])
    if seq > state.seq:
        return False
    ended = [c.decertified_seq for c in state.certifications.values() if c.decertified_seq is not None]
    return all(found <= seq for found in ended) and body["epoch"] == 1 + len(ended)


def device_key(state: PlatformState, device: str, *, kem: bool = False) -> bytes | None:
    """The key of a platform device the verified log certifies now (its signing key, or its X25519 key)."""
    if state.status(device) != CERTIFIED:
        return None
    found = state.certifications[state.devices[device]]
    return b64u_decode(found.kem if kem else found.sig, 32)


def open_key_wrap(book: OrgBook, kem: Any, item: Mapping[str, Any], cert: Mapping[str, object]) -> bytes:
    """Verify and open one wrap of the platform key for this device (`CryptoError`)."""
    state = cast(PlatformState, book.platform_state)
    wrapped_by = item.get("wrapped_by")
    signer = b64u_decode(book.root, 32) if wrapped_by is None else device_key(state, str(wrapped_by))
    if signer is None:
        raise CryptoError("wrap_unauthorized")
    epoch, wrap = cast(int, cert["epoch"]), str(item.get("wrap"))
    crypto.verify_platform_wrap(
        signer, epoch=epoch, recipient=book.device_id, wrap=wrap, signature=str(item.get("sig"))
    )
    return crypto.unwrap_platform_key(
        kem, epoch=epoch, recipient=book.device_id, wrap=wrap, certified_kem=str(cert["kem"])
    )


def open_cred_wrap(book: OrgBook, platform_key: bytes, item: Mapping[str, Any]) -> bytes:
    """Verify and open one user's `CK` sealed for the platform key (`CryptoError`)."""
    state = cast(PlatformState, book.platform_state)
    user, wrapped_by, wrap = str(item.get("user_id")), str(item.get("wrapped_by")), str(item.get("wrap"))
    cred_epoch, platform_epoch = item.get("cred_epoch"), item.get("platform_epoch")
    if not isinstance(cred_epoch, int) or not isinstance(platform_epoch, int):
        raise CryptoError("header_invalid")
    # a certified platform device only: a user's key from a membership log is no anchor for every platform device
    signer = device_key(state, wrapped_by)
    if signer is None:
        raise CryptoError("wrap_unauthorized")
    crypto.verify_cred_wrap(
        signer,
        user=user,
        cred_epoch=cred_epoch,
        platform_epoch=platform_epoch,
        wrap=wrap,
        signature=str(item.get("sig")),
    )
    return crypto.unwrap_cred_key(
        platform_key, user=user, cred_epoch=cred_epoch, platform_epoch=platform_epoch, wrap=wrap
    )


async def _held(conn: Any) -> Held:
    cur = await conn.execute("SELECT scope, scope_id::text, epoch, source FROM runner.scope_key")
    return {(str(scope), str(owner), int(epoch)): str(source) for scope, owner, epoch, source in await cur.fetchall()}


async def _store(
    run: Any, conn: Any, slot: tuple[str, str, int], key: bytes, held: Held, *, wrapper: tuple[str, int] | None = None
) -> None:
    async with conn.transaction():
        await store_scope_key(conn, run.sync.storage_key, slot, key, source=PLATFORM, wrapper=wrapper)
    held[slot] = PLATFORM
    _line(run.context, f"stored scope={slot[0]} scope_id={slot[1]} epoch={slot[2]}")


async def drop(run: Any, conn: Any, held: Held) -> int:
    """Step 2 of the module docstring, first part: drop every `CK` taken through the platform key whose wrapper's
    certification the verified log no longer holds valid - also when the wrapper was certified again since, with new
    keys (a new certification never makes the old one valid again, ADR-471); the number dropped."""
    state = cast(PlatformState, run.book.platform_state)
    ended = [slot for slot, seq in (await platform_cred_wrappers(conn)).items() if not state.valid(seq)]
    async with conn.transaction():
        await drop_platform_creds(conn, ended)
    for slot in ended:
        held.pop(slot, None)
        _line(run.context, f"dropped user={slot[1]} epoch={slot[2]} code=wrapper_decertified")
    return len(ended)


async def _take_key_wraps(run: Any, conn: Any, items: Iterable[object], seen: Seen, held: Held) -> int:
    """Step 1 of the module docstring; the number of epochs stored."""
    stored, kem = 0, run.context.identity.keys.kem_key()
    for item in items:
        epoch = item.get("epoch") if isinstance(item, dict) else None
        if not isinstance(epoch, int) or epoch not in seen.certs or (SCOPE, SCOPE_ID, epoch) in held:
            continue
        try:
            key = open_key_wrap(run.book, kem, cast(dict[str, Any], item), seen.certs[epoch])
        except CryptoError as refused:
            _line(run.context, f"key_wrap_refused epoch={epoch} code={refused.code}")
            continue
        await _store(run, conn, (SCOPE, SCOPE_ID, epoch), key, held)
        stored += 1
    return stored


async def _take_cred_wraps(run: Any, conn: Any, items: Iterable[object], seen: Seen, held: Held) -> int:
    """Step 2 of the module docstring; the number of credential keys stored."""
    stored = 0
    opened: dict[int, bytes | None] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        user, cred_epoch, platform_epoch = str(item.get("user_id")), item.get("cred_epoch"), item.get("platform_epoch")
        if not isinstance(cred_epoch, int) or not isinstance(platform_epoch, int):
            continue
        if user in run.book.logs:  # an organization's key is never taken through the platform key (ADR-1892)
            _line(run.context, f"cred_wrap_refused user={user} epoch={cred_epoch} code=organization")
            continue
        state = cast(PlatformState, run.book.platform_state)
        if device_key(state, str(item.get("wrapped_by"))) is not None:  # a row of anybody else is sealed anew
            seen.sealed.add((user, cred_epoch, platform_epoch))
        taken = held.get((CRED, user, cred_epoch))  # a former agent's key is replaced (`orgs.keys`)
        if (taken is not None and taken != FORMER_AGENT) or (SCOPE, SCOPE_ID, platform_epoch) not in held:
            continue
        if platform_epoch not in opened:  # each epoch's key is opened once per page
            opened[platform_epoch] = await load_scope_key(conn, run.sync.storage_key, SCOPE, SCOPE_ID, platform_epoch)
        try:
            key = open_cred_wrap(run.book, cast(bytes, opened[platform_epoch]), item)
        except CryptoError as refused:
            _line(run.context, f"cred_wrap_refused user={user} epoch={cred_epoch} code={refused.code}")
            continue
        by = str(item.get("wrapped_by"))  # open_cred_wrap verified it under the key of its current certification
        await _store(run, conn, (CRED, user, cred_epoch), key, held, wrapper=(by, state.devices[by]))
        stored += 1
    return stored


async def sync(run: Any) -> int:
    """One run of the step (module docstring); the number of keys stored."""
    book: OrgBook = run.book
    if book.org_device or not book.certified or book.platform_state is None:
        return 0
    stored, after, seen = 0, None, Seen()
    async with session(run.pool) as conn:
        held = await _held(conn)
        await drop(run, conn, held)
        for page in range(MAX_PAGES):
            answer = await run.sync.client.request("GET", TARGET if after is None else f"{TARGET}?after={after}")
            if page == 0:
                seen.certs = certificates(book.root, answer.get("keys") or [])
                seen.missing = [str(found) for found in answer.get("missing") or []]
                stored += await _take_key_wraps(run, conn, answer.get("wraps") or [], seen, held)
            stored += await _take_cred_wraps(run, conn, answer.get("cred_wraps") or [], seen, held)
            after = answer.get("next_after")
            if not isinstance(after, str):
                break
        uploads = await plan(run, conn, seen, held)
    if stored:
        from agent_runner.operations import pipeline  # noqa: PLC0415 - as `reconcile.wraps`

        run.sync.pusher.notify()
        pipeline.keys_stored(run.context)
    if uploads:
        await upload(run, uploads)
    return stored


async def plan(run: Any, conn: Any, seen: Seen, held: Held) -> list[Upload]:
    """The wraps this device uploads in this run (module docstring, step 3)."""
    book: OrgBook = run.book
    state = cast(PlatformState, book.platform_state)
    epochs = [e for (scope, _id, e) in held if scope == SCOPE and e in seen.certs and usable(state, seen.certs[e])]
    if not epochs:
        return []
    epoch = max(epochs)
    memory = memory_for(run.context)
    skip = memory.done | {slot for slot, seq in memory.refused.items() if seq == state.seq}
    platform_key = cast(bytes, await load_scope_key(conn, run.sync.storage_key, SCOPE, SCOPE_ID, epoch))
    signing = run.context.identity.keys.signing_key()
    chosen: list[Upload] = []
    slot: Slot
    for device in sorted(set(seen.missing) - {book.device_id}):
        kem, slot = device_key(state, device, kem=True), ("key", str(epoch), device)
        if kem is None or slot in skip:
            continue
        wrap = crypto.wrap_platform_key(kem, epoch=epoch, recipient=device, platform_key=platform_key)
        sig = crypto.sign_platform_wrap(signing, epoch=epoch, recipient=device, wrap=wrap)
        chosen.append((slot, {"epoch": epoch, "device_id": device, "wrap": wrap, "sig": sig}))
    public = b64u_decode(str(seen.certs[epoch]["kem"]), 32)
    # users of a verified log only: an organization's own `cred` key (also of an org this device left) is never sealed
    users = {p.id for log in book.logs.values() for p in log.state.principals.values() if p.kind == USER}
    for (scope, owner, cred_epoch), source in sorted(held.items()):
        slot = ("cred", owner, str(cred_epoch), str(epoch))
        if scope != CRED or source in (FORMER_AGENT, PLATFORM) or owner not in users or slot in skip:
            continue
        if (owner, cred_epoch, epoch) in seen.sealed or len(chosen) >= MAX_UPLOAD:
            continue
        key = cast(bytes, await load_scope_key(conn, run.sync.storage_key, CRED, owner, cred_epoch))
        wrap = crypto.wrap_cred_key(public, user=owner, cred_epoch=cred_epoch, platform_epoch=epoch, cred_key=key)
        sig = crypto.sign_cred_wrap(signing, user=owner, cred_epoch=cred_epoch, platform_epoch=epoch, wrap=wrap)
        item: dict[str, object] = {"user_id": owner, "cred_epoch": cred_epoch, "platform_epoch": epoch}
        chosen.append((slot, {**item, "wrap": wrap, "sig": sig}))
    return chosen[:MAX_UPLOAD]


def _body(items: list[Upload]) -> dict[str, object]:
    return {
        "key_wraps": [wrap for slot, wrap in items if slot[0] == "key"],
        "cred_wraps": [wrap for slot, wrap in items if slot[0] == "cred"],
    }


async def upload(run: Any, items: list[Upload]) -> tuple[int, int]:
    """Send the wraps; halve a refused request until the refused wraps are isolated; `(done, refused)`."""
    memory = memory_for(run.context)
    try:
        answer = await run.sync.client.request("POST", UPLOAD, _body(items))
    except HubRefusal as refusal:
        if refusal.code not in REFUSALS:
            raise
        if len(items) == 1:
            memory.refused[items[0][0]] = cast(PlatformState, run.book.platform_state).seq
            _line(run.context, f"refused code={refusal.code} slot={':'.join(items[0][0])}")
            return 0, 1
        half = len(items) // 2
        first = await upload(run, items[:half])
        second = await upload(run, items[half:])
        return first[0] + second[0], first[1] + second[1]
    for slot, _wrap in items:
        memory.done.add(slot)
        memory.refused.pop(slot, None)
    _line(run.context, f"uploaded stored={answer.get('stored')} ignored={answer.get('ignored')}")
    return len(items), 0


async def step(run: Any) -> None:
    """The reconcile step: it never halts the run. A raising step stops every later step (sessions, prompts,
    credentials), so a hub without the platform key (an older release answers `404`), a transport error or a defect
    here is logged and tried again on the next run instead."""
    try:
        await sync(run)
    except Exception as error:
        code = f" code={error.code}" if isinstance(error, HubRefusal) else ""
        _line(run.context, f"skipped error={type(error).__name__}{code}")
