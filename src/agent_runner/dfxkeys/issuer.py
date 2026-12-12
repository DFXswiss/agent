"""The DFX key issuer of a platform device (ADR-081 section 7; contract sheet of KOR-50).

Everything here is sent only to a hub whose device state carries `model_fallback: {api: 1}` or higher (an older hub
knows none of the items and lists no requests).

- **Announcement** (`observe`, reconcile step `dfx_keys`): the item `dfx_key_state {issuer}`; `issuer` is true while
  the management key file is configured and usable. `true` is sent once per daemon and whenever it becomes true,
  `false` only when it ends a `true` this device announced (the last announcement is kept in `sync_state`
  `dfx_key_issuer`, so a restart without the key file still withdraws it); a device that never was an issuer sends
  nothing. The hub elects the online issuer with the smallest device ID and lists the work in that device's state
  only.
- **Requests** (`dfx_keys.requests: [{request_id, org_id, device_id, device_kem, headroom_usd}]`, task `dfx_keys`):
  `runner.dfx_key_issued` keeps every key this device issued until it deleted it. A request answered already is
  skipped while the hub lists it. A request is refused (logged once, nothing created) while `min(headroom_usd, cap)`
  is 0 (`no_headroom`; never a key without room), while its device already has a live key the hub does not list with
  `revoke` (`device_has_key`), when its organization has `AGENT_RUNNER_DFX_KEY_MAX_PER_ORG` (default 50) live keys
  that are not being revoked (`org_limit`), when this issuer holds `AGENT_RUNNER_DFX_KEY_MAX_KEYS` (default 1000) keys
  in total, those being revoked included until they are deleted, by it or at the provider (see **Sweep**)
  (`issuer_limit`) and while the room of the day is used up (`day_limit`, see **Room of the day**): a compromised
  hub cannot make the issuer create keys without bound.
  Otherwise the issuer deletes every key named for the request (a crash between creating a key and committing its
  item left it behind), creates one key named `dfx-<request_id>` with the limit `min(headroom_usd, cap)` (at most the
  room left of the day), seals it to `device_kem`
  (`model.dfxkey.seal_envelope`, signed with this device's signing key), forgets the plaintext and writes the row and
  the item `dfx_key_issued {request_id, org_id, device_id, key_ref, envelope}` in one transaction. The whole request
  ID names the key: its first 8 characters are the time part of a UUIDv7 and are shared by requests made within about
  a minute, so a shorter name would let the cleanup of one request delete another request's key.
- **Keys** (`dfx_keys.keys: [{key_ref, org_id, device_id, headroom_usd, disabled, revoke}]`, task `dfx_keys`): each
  key is read every `POLL_S` (at once when its entry changes). Its cumulative spend (`usage`) is reported as
  `dfx_key_usage {key_ref, org_id, device_id, spent_micro_usd, at}` when it differs from the last report of this
  daemon (the hub books only the difference to the highest figure it booked). Then:
  - `revoke`: the final spend is read and reported (always, with `at` = now, so after the revocation) and the key is
    deleted. The hub closes the key once it processed a report with `at` at or after the revocation; while it still
    lists the key, the issuer repeats the last known cumulative spend every `POLL_S` with a fresh `at` and calls the
    provider no more (a repeated figure books nothing). A revoked key the provider no longer knows (deleted before a
    restart, `404`) is reported the same way with the last known spend of this daemon, else 0;
  - `disabled`: the key is switched off at the provider (`PATCH disabled: true`);
  - otherwise the key is switched on and its limit set to `spent + min(headroom_usd, cap)`, with `cap` =
    `AGENT_RUNNER_DFX_KEY_MAX_HEADROOM_USD` (default 5 USD): a compromised hub cannot raise a limit beyond it. A
    raise takes at most the room left of the day; a lower limit is set as it is.
  A malformed entry is skipped (logged); a malformed headroom counts as 0. A key the provider does not know is logged
  once per daemon (`key_missing`), not at every poll. **Only keys named `dfx-...` are touched**: the name is read
  first (`GET`), and a listed key with another name (the platform key, say - the management key can manage every key
  of the account) is refused once per daemon (`key_refused reason=foreign`): no report, no change, no delete.
- **Sweep** (every `POLL_S`, only while the hub lists `dfx_keys` for this device, i.e. it is the elected issuer): a key
  named `dfx-...` that is neither listed in `keys` nor named for a listed request for `SWEEP_AFTER_S` (10 min) was
  never delivered or was left by another issuer after a failover; nothing of it was booked, so it is deleted
  (logged once per key) and its row dropped. The row of an issued key the provider no longer has (deleted by another
  issuer after a failover or by hand; confirmed by a `GET` that answers `404`) is dropped as well
  (`issued_dropped`), so it counts no more against `AGENT_RUNNER_DFX_KEY_MAX_KEYS`.
- **Room of the day**: the limit of a new key and every raise of a limit count against
  `AGENT_RUNNER_DFX_KEY_MAX_USD_PER_DAY` (default 500 USD) per UTC day of this issuer, kept in `sync_state`
  `dfx_key_granted` (`<day> <micro-USD>`), so a restart does not reset it. This sum bounds the room granted to all
  keys of this issuer together per day, whatever the hub lists, so their spend up to a day is at most the room granted
  up to that day (room of an earlier day left unspent may be spent later; each platform device with the management
  key is an issuer with its own sum).
  A new key counts its limit with its row; a raise counts before the change, only above the highest limit this
  daemon counted for the key, its limit at creation included (a key never spends more than its highest limit, so a
  lower limit, a raise back to it and a repeated raise count nothing). That highest limit is known per daemon: after a
  restart a raise counts above the key's limit at the provider. When the room of the day is used up, a new request is
  refused (`day_limit`) and the limits stay where they are until the next day (logged once per day,
  `day_limit day=<day>`); a raise takes only what is left. A record this code did not write grants nothing until it
  is removed.

Log lines `runner.dfxkeys ...` carry IDs, key references (the provider's key hash, not a secret), closed reasons and
amounts, never a key, the management key or an envelope.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.config import DEFAULT_DFX_KEY_MAX_HEADROOM_MICRO_USD
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import RAW_KEY_BYTES
from agent_runner.dfxkeys.openrouter import MICRO, KeyMeta, Management, ManagementError, to_micro, to_usd
from agent_runner.model.dfxkey import KEY_REF_RE, UUID_RE, EnvelopeRefused, seal_envelope
from agent_runner.orgs.db import session
from agent_runner.relay import keys
from agent_runner.quota.subscription import ClientFactory, default_client
from agent_runner.sessions.records import time_text
from agent_runner.sync.outbox import get_state, set_state
from agent_runner.sync.runtime import runtime

POLL_S = 60.0
SWEEP_AFTER_S = 600.0
DEFAULT_MAX_PER_ORG = 50
DEFAULT_MAX_KEYS = 1000
DEFAULT_MAX_USD_PER_DAY = 500
MAX_LOGGED = 10_000
STATE_KEY = "dfx_key_issuer"
GRANTED_KEY = "dfx_key_granted"
GRANTED_RE = re.compile(r"(?P<day>[0-9]{4}-[0-9]{2}-[0-9]{2}) (?P<micro>[0-9]{1,18})")
DEFAULT_UPSTREAM = "https://openrouter.ai/api"
NAME_PREFIX = "dfx-"
ATTRIBUTE = "dfx_key_issuer"
REQUEST_KEYS = frozenset({"request_id", "org_id", "device_id", "device_kem"})
KEY_KEYS = frozenset({"key_ref", "org_id", "device_id", "headroom_usd", "disabled", "revoke"})


def fallback_api(desired: Mapping[str, Any] | None) -> bool:
    """The hub accepts the items of ADR-081 (`model_fallback.api >= 1`)."""
    section = None if desired is None else desired.get("model_fallback")
    value = section.get("api") if isinstance(section, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


@dataclass(frozen=True)
class Request:
    request_id: str
    org_id: str
    device_id: str
    device_kem: str
    headroom_micro: int


@dataclass(frozen=True)
class Directive:
    key_ref: str
    org_id: str
    device_id: str
    headroom_micro: int
    disabled: bool
    revoke: bool


def _uuids(raw: Mapping[str, Any], *names: str) -> bool:
    return all(isinstance(raw[name], str) and UUID_RE.fullmatch(raw[name]) for name in names)


def parse_request(raw: object) -> Request | None:
    """A request entry (`headroom_usd` is the initial room; an older hub without it grants none), None when
    malformed."""
    if not isinstance(raw, Mapping) or not REQUEST_KEYS <= set(raw) <= REQUEST_KEYS | {"headroom_usd"}:
        return None
    if not _uuids(raw, "request_id", "org_id", "device_id"):
        return None
    try:
        b64u_decode(raw["device_kem"], RAW_KEY_BYTES)
    except CryptoError:
        return None
    headroom = to_micro(raw.get("headroom_usd", 0)) or 0
    return Request(raw["request_id"], raw["org_id"], raw["device_id"], raw["device_kem"], headroom)


def parse_directive(raw: object) -> Directive | None:
    """A key entry, None when malformed (a malformed `headroom_usd` is 0: fail closed)."""
    if not isinstance(raw, Mapping) or set(raw) != KEY_KEYS or not _uuids(raw, "org_id", "device_id"):
        return None
    key_ref, disabled, revoke = raw["key_ref"], raw["disabled"], raw["revoke"]
    if not isinstance(key_ref, str) or not KEY_REF_RE.fullmatch(key_ref):
        return None
    if not isinstance(disabled, bool) or not isinstance(revoke, bool):
        return None
    headroom = to_micro(raw["headroom_usd"]) or 0
    return Directive(key_ref, raw["org_id"], raw["device_id"], headroom, disabled, revoke)


def _entries(section: Mapping[str, Any], name: str) -> list[Any]:
    found = section.get(name)
    return found if isinstance(found, list) else []


@dataclass
class KeyState:
    next_at: float = 0.0
    directive: Directive | None = None
    reported: int | None = None
    revoked: bool = False
    missing: bool = False
    foreign: bool = False


@dataclass
class Issuer:
    context: Any
    device_id: str
    signer: Ed25519PrivateKey
    management: Management
    cap_micro: int
    wall: Callable[[], float] = time.time
    max_per_org: int = DEFAULT_MAX_PER_ORG
    max_keys: int = DEFAULT_MAX_KEYS
    day_micro: int = DEFAULT_MAX_USD_PER_DAY * MICRO
    api: bool = False
    elected: bool = False
    logged: set[tuple[str, ...]] = field(default_factory=set)
    unlisted: dict[str, float] = field(default_factory=dict)
    """Keys named `dfx-...` the hub does not list: when the sweep first saw them."""
    sweep_at: float = 0.0
    section: Mapping[str, Any] = field(default_factory=dict)
    announced: bool | None = None
    keys: dict[str, KeyState] = field(default_factory=dict)
    counted: dict[str, int] = field(default_factory=dict)
    """The highest limit this daemon counted for each key against the room of the day (micro-USD): the limit of a key
    it issued, then every raise. Kept apart from `keys`, whose state goes when the hub stops listing a key; an entry
    goes with the key's row (`forget`)."""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.dfxkeys {text}\n")
        self.context.log.flush()

    def once(self, key: tuple[str, ...], text: str) -> None:
        """Log `text` once per daemon for `key` (the memory is bounded)."""
        if key in self.logged:
            return
        if len(self.logged) >= MAX_LOGGED:
            self.logged.clear()
        self.logged.add(key)
        self.line(text)

    async def enqueue(self, conn: Any, kind: str, body: Mapping[str, object]) -> None:
        sync = runtime(self.context)
        assert sync is not None
        await sync.enqueue(conn, kind, body)

    def notify(self) -> None:
        sync = runtime(self.context)
        assert sync is not None
        sync.pusher.notify()

    # --- the device state ------------------------------------------------------------------------------------------

    async def observe(self, desired: Mapping[str, Any]) -> None:
        """Take the issuer's part of a desired state and announce this device (module docstring)."""
        self.api = fallback_api(desired)
        found = desired.get("dfx_keys")
        self.elected = isinstance(found, Mapping) and self.api
        self.section = found if isinstance(found, Mapping) and self.api else {}
        if not self.api:
            return
        issuer = self.management.key() is not None
        known = self.announced
        if known is None and not issuer:
            async with session(self.context.pool) as conn:
                known = await get_state(conn, STATE_KEY) == "1"
        if issuer == known:
            self.announced = issuer
            return
        async with session(self.context.pool) as conn, conn.transaction():
            await self.enqueue(conn, "dfx_key_state", {"issuer": issuer})
            await set_state(conn, STATE_KEY, "1" if issuer else "0")
        self.notify()
        self.announced = issuer
        self.line(f"announced issuer={str(issuer).lower()}")

    # --- the work with the provider -------------------------------------------------------------------------------

    async def tick(self, now: float) -> None:
        """Answer the listed requests and poll the listed keys that are due."""
        async with self.lock:
            if not self.api or self.announced is not True:
                return
            directives = self.directives()
            await self.requests(now, directives)
            await self.poll_keys(now, directives)
            await self.sweep(now, directives)

    def listed_requests(self) -> list[Request]:
        return [found for found in map(parse_request, _entries(self.section, "requests")) if found is not None]

    def directives(self) -> list[Directive]:
        listed = [found for found in map(parse_directive, _entries(self.section, "keys")) if found is not None]
        skipped = len(_entries(self.section, "keys")) - len(listed)
        if skipped:
            self.line(f"keys_invalid count={skipped}")
        return listed

    async def requests(self, now: float, directives: list[Directive]) -> None:
        listed = self.listed_requests()
        skipped = len(_entries(self.section, "requests")) - len(listed)
        if skipped:
            self.line(f"requests_invalid count={skipped}")
        async with session(self.context.pool) as conn:
            cursor = await conn.execute(
                "SELECT request_id::text, org_id::text, device_id::text, key_ref FROM runner.dfx_key_issued"
            )
            rows = [(str(a), str(b), str(c), str(d)) for a, b, c, d in await cursor.fetchall()]
        answered = {row[0] for row in rows}
        revoking = {directive.key_ref for directive in directives if directive.revoke}
        live = [(org, device) for _, org, device, key_ref in rows if key_ref not in revoking]
        # every key not yet deleted at the provider, also one the hub lists with `revoke`
        held = len(rows)
        for request in listed:
            if request.request_id in answered:
                continue
            reason = self.refusal(request, live, held)
            room = 0
            if reason is None:
                room = min(request.headroom_micro, self.cap_micro, await self.day_left(now))
                reason = None if room else "day_limit"
            if reason is not None:
                self.once(
                    ("refused", request.request_id, reason),
                    f"request_refused request_id={request.request_id} reason={reason}",
                )
                continue
            if await self.issue(request, now, room):
                live.append((request.org_id, request.device_id))
                held += 1

    def refusal(self, request: Request, live: list[tuple[str, str]], held: int) -> str | None:
        """Why a request gets no key now (module docstring; the room of the day is checked by the caller), None when
        it may. `held` counts every key of this issuer not yet deleted, also those being revoked."""
        if min(request.headroom_micro, self.cap_micro) == 0:
            return "no_headroom"
        if (request.org_id, request.device_id) in live:
            return "device_has_key"
        if sum(1 for org, _ in live if org == request.org_id) >= self.max_per_org:
            return "org_limit"
        if held >= self.max_keys:
            return "issuer_limit"
        return None

    async def granted(self, conn: Any, now: float) -> int:
        """The room granted on the UTC day of `now` (module docstring, **Room of the day**); a record this code did
        not write counts as the whole room of the day (fail closed)."""
        found = await get_state(conn, GRANTED_KEY)
        if found is None:
            return 0
        match = GRANTED_RE.fullmatch(found)
        if match is None:
            return self.day_micro
        return int(match["micro"]) if match["day"] == time_text(now)[:10] else 0

    async def day_left(self, now: float) -> int:
        """The room still to be granted on the UTC day of `now`."""
        async with session(self.context.pool) as conn:
            return max(self.day_micro - await self.granted(conn, now), 0)

    async def count(self, conn: Any, now: float, room: int) -> None:
        """Add a granted room to the day's sum (in the caller's transaction)."""
        await set_state(conn, GRANTED_KEY, f"{time_text(now)[:10]} {await self.granted(conn, now) + room}")

    async def forget(self, key_ref: str) -> None:
        """The key is deleted at the provider: it is no longer live."""
        async with session(self.context.pool) as conn:
            await conn.execute("DELETE FROM runner.dfx_key_issued WHERE key_ref = %s", (key_ref,))
        self.counted.pop(key_ref, None)

    async def issue(self, request: Request, now: float, room: int) -> bool:
        """Create, seal and send one key with the limit `room` (counted for the day with its row); True when it was
        issued."""
        name = NAME_PREFIX + request.request_id
        try:
            for orphan in await self.management.named(name):
                await self.management.delete(orphan.hash)
                self.line(f"orphan_deleted request_id={request.request_id} key_ref={orphan.hash}")
            meta, secret = await self.management.create(name, room)
        except ManagementError as exc:
            self.line(f"issue_failed request_id={request.request_id} reason={exc.reason}")
            return False
        header = {
            "request_id": request.request_id,
            "org_id": request.org_id,
            "device_id": request.device_id,
            "device_kem": request.device_kem,
            "key_ref": meta.hash,
            "issued_at": time_text(now),
            "issuer_device_id": self.device_id,
        }
        try:
            envelope = seal_envelope(header, secret, self.signer)
        except (EnvelopeRefused, CryptoError):
            # an unusable KEM key (a small-order point) or a key that is no printable token (at most 4096
            # characters, so the envelope stays below `MAX_ENVELOPE`)
            envelope = ""
        del secret
        if not envelope:
            await self.discard(meta.hash, request.request_id)
            return False
        body = {
            "request_id": request.request_id,
            "org_id": request.org_id,
            "device_id": request.device_id,
            "key_ref": meta.hash,
            "envelope": envelope,
        }
        async with session(self.context.pool) as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO runner.dfx_key_issued (request_id, org_id, device_id, key_ref) VALUES (%s, %s, %s, %s)",
                (request.request_id, request.org_id, request.device_id, meta.hash),
            )
            await self.count(conn, now, room)
            await self.enqueue(conn, "dfx_key_issued", body)
        self.counted[meta.hash] = room
        self.notify()
        self.line(f"issued request_id={request.request_id} key_ref={meta.hash} device_id={request.device_id}")
        return True

    async def discard(self, key_ref: str, request_id: str) -> None:
        """A created key that cannot be sealed (an unusable KEM key or key) is deleted again."""
        self.line(f"issue_failed request_id={request_id} reason=seal")
        try:
            await self.management.delete(key_ref)
        except ManagementError as exc:
            self.line(f"delete_failed key_ref={key_ref} reason={exc.reason}")

    async def poll_keys(self, now: float, listed: list[Directive]) -> None:
        for key_ref in set(self.keys) - {directive.key_ref for directive in listed}:
            del self.keys[key_ref]
        for directive in listed:
            state = self.keys.setdefault(directive.key_ref, KeyState())
            if state.foreign or (now < state.next_at and (state.revoked or state.directive == directive)):
                continue
            state.next_at = now + POLL_S
            if state.revoked:
                await self.report(directive, state.reported or 0, now)
                continue
            state.directive = directive
            await self.poll(directive, state, now)

    async def poll(self, directive: Directive, state: KeyState, now: float) -> None:
        key_ref = directive.key_ref
        try:
            meta = await self.management.get(key_ref)
        except ManagementError as exc:
            self.line(f"poll_failed key_ref={key_ref} reason={exc.reason}")
            return
        if meta is None:
            if not state.missing:
                self.line(f"key_missing key_ref={key_ref}")
            state.missing = True
            if directive.revoke:
                await self.report(directive, state.reported or 0, now)
                state.revoked = True
                await self.forget(key_ref)
            return
        state.missing = False
        if not meta.name.startswith(NAME_PREFIX):
            state.foreign = True
            self.once(("foreign", key_ref), f"key_refused key_ref={key_ref} reason=foreign")
            return
        if meta.usage_micro != state.reported or directive.revoke:
            await self.report(directive, meta.usage_micro, now)
            state.reported = meta.usage_micro
        try:
            if directive.revoke:
                await self.management.delete(key_ref)
                state.revoked = True
                await self.forget(key_ref)
                self.line(f"revoked key_ref={key_ref} spent_micro_usd={meta.usage_micro}")
                return
            await self.adjust(directive, meta, now)
        except ManagementError as exc:
            self.line(f"update_failed key_ref={key_ref} reason={exc.reason}")

    async def adjust(self, directive: Directive, meta: KeyMeta, now: float) -> None:
        changes: dict[str, Any] = {}
        if meta.disabled != directive.disabled:
            changes["disabled"] = directive.disabled
        limit = meta.usage_micro + min(directive.headroom_micro, self.cap_micro)
        if not directive.disabled and meta.limit_micro != limit:
            # the highest limit of this key that counts already: its limit at the provider (a key without one has no
            # room above its spend yet), or the limit this daemon issued it with or a raise it counted (the provider
            # may not have applied the raise, and the key may have been lowered since)
            counted = max(
                meta.usage_micro if meta.limit_micro is None else meta.limit_micro,
                self.counted.get(directive.key_ref, 0),
            )
            if limit > counted:
                extra = min(limit - counted, await self.day_left(now))
                if extra < limit - counted:
                    day = time_text(now)[:10]
                    self.once(("day_limit", day), f"day_limit day={day}")
                limit = counted + extra
                if extra:
                    async with session(self.context.pool) as conn, conn.transaction():
                        await self.count(conn, now, extra)
                    self.counted[directive.key_ref] = limit
            if meta.limit_micro != limit:
                changes["limit"] = to_usd(limit)
        if not changes:
            return
        await self.management.patch(directive.key_ref, changes)
        shown = " ".join(f"{name}={str(value).lower()}" for name, value in sorted(changes.items()))
        self.line(f"updated key_ref={directive.key_ref} {shown}")

    async def sweep(self, now: float, directives: list[Directive]) -> None:
        """Delete the `dfx-...` keys nobody lists any more (module docstring)."""
        if not self.elected or now < self.sweep_at:
            return
        self.sweep_at = now + POLL_S
        try:
            known = await self.management.listing()
        except ManagementError as exc:
            self.once(("sweep_failed", exc.reason), f"sweep_failed reason={exc.reason}")
            return
        keys = [meta for meta in known if meta.name.startswith(NAME_PREFIX)]
        listed = {directive.key_ref for directive in directives}
        requested = {NAME_PREFIX + request.request_id for request in self.listed_requests()}
        candidates = {meta.hash for meta in keys if meta.hash not in listed and meta.name not in requested}
        self.unlisted = {key_ref: self.unlisted.get(key_ref, now) for key_ref in sorted(candidates)}
        for key_ref, since in list(self.unlisted.items()):
            if now - since < SWEEP_AFTER_S:
                continue
            try:
                await self.management.delete(key_ref)
            except ManagementError as exc:
                self.once(("sweep_delete", key_ref), f"delete_failed key_ref={key_ref} reason={exc.reason}")
                continue
            del self.unlisted[key_ref]
            await self.forget(key_ref)
            self.once(("swept", key_ref), f"orphan_swept key_ref={key_ref}")
        await self.prune({meta.hash for meta in known})

    async def prune(self, known: set[str]) -> None:
        """Drop the row of an issued key the provider no longer has (deleted by another issuer after a failover or by
        hand): it no longer counts as held or live. A key missing from the listing (`known`, which ends after
        `MAX_PAGES` pages) is read once more; its row goes only when the provider does not know the key."""
        async with session(self.context.pool) as conn:
            cursor = await conn.execute("SELECT key_ref FROM runner.dfx_key_issued")
            refs = [str(row[0]) for row in await cursor.fetchall()]
        for key_ref in refs:
            if key_ref in known:
                continue
            try:
                meta = await self.management.get(key_ref)
            except ManagementError as exc:
                self.once(("prune_failed", key_ref), f"prune_failed key_ref={key_ref} reason={exc.reason}")
                continue
            if meta is None:
                await self.forget(key_ref)
                self.line(f"issued_dropped key_ref={key_ref}")

    async def report(self, directive: Directive, spent: int, now: float) -> None:
        body = {
            "key_ref": directive.key_ref,
            "org_id": directive.org_id,
            "device_id": directive.device_id,
            "spent_micro_usd": spent,
            "at": time_text(now),
        }
        async with session(self.context.pool) as conn, conn.transaction():
            await self.enqueue(conn, "dfx_key_usage", body)
        self.notify()


@dataclass
class IssuerOptions:
    """Test injection of the provider's HTTP client."""

    client: ClientFactory = default_client


def issuer_for(context: Any) -> Issuer | None:
    """The issuer of an enrolled platform device (built once per daemon), else None. A configuration without the
    issuer's settings (an embedding with a partial configuration) counts as not configured."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Issuer):
        return found
    identity = getattr(context, "identity", None)
    if identity is None or identity.device.kind != "platform":
        return None
    sync = runtime(context)
    assert sync is not None  # enrolled
    config = context.config
    options = getattr(context, "dfx_key_options", None)
    path = getattr(config, "openrouter_management_key_file", None)
    created = Issuer(
        context=context,
        device_id=identity.device.device_id,
        signer=identity.keys.signing_key(),
        management=Management(
            upstream=getattr(config, "model_upstream_openrouter", DEFAULT_UPSTREAM),
            # on the central executor the operator's central secret; a runner device stops once the hub says the
            # secrets are central (ADR-538 section 7 item 4, `relay.keys`)
            key=lambda: keys.management_key(context, path),
            client=options.client if isinstance(options, IssuerOptions) else default_client,
        ),
        cap_micro=getattr(config, "dfx_key_max_headroom_micro_usd", DEFAULT_DFX_KEY_MAX_HEADROOM_MICRO_USD),
        max_per_org=getattr(config, "dfx_key_max_per_org", DEFAULT_MAX_PER_ORG),
        max_keys=getattr(config, "dfx_key_max_keys", DEFAULT_MAX_KEYS),
        day_micro=getattr(config, "dfx_key_max_usd_per_day", DEFAULT_MAX_USD_PER_DAY) * MICRO,
        wall=sync.wall,
    )
    setattr(context, ATTRIBUTE, created)
    return created
