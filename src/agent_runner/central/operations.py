"""The central executor's part of the operation protocol (rule E-62, ADR-538 section 4b, step P4 part 3; 03-api.md
section 4.16a; 04-crypto.md sections 4.15f and 4.15g; the formats `agent_runner.central.handover`, the hub side
`agent_hub.central.transfers`).

A session whose operations are handed over sends its credential operations to the one central executor the hub named
for each of them. This module is that executor's side of the hub's transfer relay:

- **Pre-checks** (`Executor.checks`, the list `central.checks` of the desired state, `central.api` 3): for each open
  pre-check request the hub named this executor for, it reads the sealed items with `peek` (kind `params`), opens each
  with its own device key and checks that it names this operation, session, executor and certification
  (`handover.open_item`), keeps the items as they came - sealed to itself - for the execution (`Kept.params`), seals
  its answer `{"data", "outcome"}` to the device key of the session's runner from its own verified platform log, signs
  it (`central-answer-sig`, kind `check`), posts it (`answer`) and only then takes the items (`take`), so a failure in
  between leaves them for the next round. A `lost` items answer is a pre-check `rejected` with `params_lost` (nothing
  ran, retryable); an item that does not open or names something else is `rejected` with `params_invalid`.
- **Results** (`Executor.deliver`, called by the execution of a handed-over operation): it verifies the registration's
  `boot_sig` against the key of the registering device in its own verified platform log (`handover.verify_boot`), seals
  the whole result to the session's boot key and a copy to its own device key, seals the git metadata answer for
  `github.checkout`, `github.merge_base` and `github.commit` to the device key of the session's runner and a copy to its
  own, keeps both copies (`Kept.copies`) and posts the git metadata answer before the result, each signed.
- **Re-deliveries** (`Executor.redeliveries`, the list `central.redeliveries`): it verifies the request's `boot_sig`
  against the key of the device the entry names, opens its own copies and seals them anew - the result to the session's
  current boot key, the git metadata to that device's key - and posts them; without a copy, or with a `boot_sig` that
  does not verify, it answers `result_gone` (the hub then answers the session's device `gone`).

**What this part does not do yet** (named in the pull request; each is a later part of P4):

- It executes nothing: the pre-check of each type (`PRECHECKS`) and the execution of a handed-over operation with its
  result event are the next part. Until a type has a pre-check here, its pre-check is answered `rejected` with
  `upstream_error` (`UNSUPPORTED`), so no session's pre-check waits for an answer that never comes.
- The archive channel (D-538-6) is not built: an item that names an upward transfer (`transfer`) is answered `rejected`
  with `upstream_error` (`NO_CHANNEL`), and `deliver` refuses a result or git metadata answer above the relay's bound
  with `size_exceeded` instead of the chunked form.
- Its copies live in the memory of this daemon (`Kept`), bounded by `KEPT_MAX`, for `KEEP_S` after they were kept; a
  restart loses them, and a re-delivery then answers `result_gone`, which the session's device reports `answer_lost`
  (it ran; its effect is checked before it is asked again). A table of its own follows with the execution.
- The step is not registered in `central/reconcile.py` and `ENABLED` is off: `run` does nothing. Switching it on needs
  the hand-over of a registration and the lists of `central.api` 3 at the hub (pull requests #1371 and #1384) and the
  execution above.

Nothing here decides: the hub names the executor and the operations, the root's certificate makes this installation an
executor, and the keys of every other device come from its own verified platform log (rule E-76, ADR-820 section 3).
Only IDs, kinds and codes are logged, never a value.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.central import handover, role
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import x25519_public_raw
from agent_runner.crypto.log.platform import CERTIFIED
from agent_runner.orgs.book import book_for
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

ENABLED = False
"""The switch of this part (module docstring): off until the hand-over and the execution are built."""
API = 3
"""The `central.api` from which the hub lists `checks` and `redeliveries` (03-api.md section 6.1)."""
PEEK = "/v1/device/central-transfers/peek"
TAKE = "/v1/device/central-transfers/take"
ANSWER = "/v1/device/central-transfers/answer"
PARAMS, CHECK, GITSTATE, RESULT, RESULT_GONE = "params", "check", "gitstate", "result", "result_gone"
GITSTATE_TYPES = frozenset({"github.checkout", "github.merge_base", "github.commit"})
"""The operations that change a session's git state: only they get a git metadata answer (ADR-538 section 4b
point 4)."""
LOST_CODES = frozenset({"params_lost", "check_lost", "gitstate_lost", "result_lost"})
KEEP_S = 30 * 60
"""How long this executor keeps the items of a pre-check and its copy of a result: at least 30 minutes after the
operation ended (ADR-538 section 4b point 3), counted here from the moment it kept them."""
KEPT_MAX = 2000
"""The most pre-checks and copies this daemon keeps in memory at once; beyond it the oldest are dropped first (a
re-delivery of a dropped copy is answered `result_gone`)."""
ATTRIBUTE = "central_operations"

Outcome = Literal["passed", "rejected", "held"]
Request = Callable[[str, str, object], Awaitable[dict[str, object]]]
"""A signed device request to the hub: `(method, target, body)` -> the verified JSON object of a 2xx answer, else
`HubRefusal` or `HubTransportError` (`agent_runner.sync.http`)."""


# -- the values of the protocol --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Verdict:
    """A pre-check answer `{"data", "outcome"}` (04-crypto.md section 4.15f): `passed` with the GitHub identity, the
    dedupe fields and the facts of the registration in `data`, or `rejected` / `held` with `data.error` `{code,
    message}`."""

    outcome: Outcome
    data: dict[str, Any]

    def body(self) -> dict[str, object]:
        return {"data": self.data, "outcome": self.outcome}


def refused(code: str, message: str) -> Verdict:
    """A pre-check answer `rejected` with its error code and message."""
    return Verdict("rejected", {"error": {"code": code, "message": message}})


UNSUPPORTED = "This operation is not executed centrally yet; ask for it again."
NO_CHANNEL = "The archive channel to the central executor is not built yet; ask for it again."
PARAMS_LOST = "The hub lost the parameters of the pre-check; nothing ran, ask for it again."
PARAMS_INVALID = "The sealed parameters do not belong to this operation."
ANSWER_TOO_LARGE = "The answer of the pre-check is larger than the transfer relay carries."


@dataclass(frozen=True)
class Check:
    """One entry of `central.checks`: an open pre-check request the hub named this executor for."""

    operation: str
    session: str
    device: str
    type: str
    at: str


@dataclass(frozen=True)
class Redelivery:
    """One entry of `central.redeliveries`: the session's current device asks for a result again."""

    operation: str
    session: str
    device: str
    boot_key: str
    boot_sig: str
    at: str


@dataclass(frozen=True)
class Routed:
    """One entry of `central.operations` with its hand-over (`central.api` 3): an open operation routed to this executor
    at its registration, the device that registered it, the session's boot key and that device's `boot_sig`."""

    operation: str
    session: str
    device: str
    type: str
    boot_key: str
    boot_sig: str


@dataclass(frozen=True)
class Peeked:
    """The answer of `peek`: a `value` (`{items}` or `{sealed, sig, key?}`), `pending`, `lost` with its code, or
    `gone`."""

    state: Literal["value", "pending", "lost", "gone"]
    value: dict[str, Any] | None = None
    code: str | None = None


# -- the transfer relay of the hub -----------------------------------------------------------------------------------


class Relay:
    """The executor's calls of the hub's transfer relay (03-api.md section 4.16a); every answer is checked for its form
    (`wire.ResponseInvalid`)."""

    def __init__(self, request: Request) -> None:
        self._request = request

    async def peek(self, operation: str, kind: str) -> Peeked:
        answer = await self._request("POST", PEEK, {"operation_id": operation, "kind": kind})
        return _peeked(answer)

    async def take(self, operation: str, kind: str) -> None:
        await self._request("POST", TAKE, {"operation_id": operation, "kind": kind})

    async def answer(
        self,
        operation: str,
        kind: str,
        *,
        sealed: bytes | None = None,
        sig: str | None = None,
        key: Mapping[str, str] | None = None,
    ) -> None:
        body: dict[str, object] = {"operation_id": operation, "kind": kind}
        if sealed is not None:
            body["sealed"] = b64u_encode(sealed)
        if sig is not None:
            body["sig"] = sig
        if key is not None:
            body["key"] = dict(key)
        await self._request("POST", ANSWER, body)


def _peeked(answer: Mapping[str, object]) -> Peeked:
    """The form of a `peek` answer (03-api.md section 4.16a)."""
    keys = frozenset(answer)
    if keys == {"pending"} and answer["pending"] is True:
        return Peeked("pending")
    if keys == {"gone"} and answer["gone"] is True:
        return Peeked("gone")
    if keys == {"lost"} and answer["lost"] in LOST_CODES:
        return Peeked("lost", code=str(answer["lost"]))
    if keys == {"items"} and isinstance(answer["items"], list):
        return Peeked("value", value=dict(answer))
    if keys in ({"sealed", "sig"}, {"sealed", "sig", "key"}) and isinstance(answer["sealed"], str):
        return Peeked("value", value=dict(answer))
    raise wire.ResponseInvalid("central-transfers/peek")


# -- what this executor keeps ----------------------------------------------------------------------------------------


@dataclass
class Params:
    """The items of a pre-check, as they came: sealed to this executor's device key."""

    session: str
    type: str
    items: list[dict[str, Any]]
    kept_at: float


@dataclass
class Copy:
    """This executor's own copy of a result and of its git metadata answer, sealed to its own device key."""

    session: str
    type: str
    result: bytes
    gitstate: bytes | None
    kept_at: float


@dataclass
class Kept:
    """The pre-checks and copies this daemon keeps (module docstring), by operation."""

    params: dict[str, Params] = field(default_factory=dict)
    copies: dict[str, Copy] = field(default_factory=dict)

    def prune(self, now: float) -> int:
        """Drop what is older than `KEEP_S`, then the oldest beyond `KEPT_MAX`; the number dropped."""
        dropped = 0
        for table in (self.params, self.copies):
            stale = [op for op, held in table.items() if now - held.kept_at >= KEEP_S]
            for op in stale:
                del table[op]
            dropped += len(stale)
        held = sorted(
            [(found.kept_at, 0, op) for op, found in self.params.items()]
            + [(found.kept_at, 1, op) for op, found in self.copies.items()]
        )
        for _, which, op in held[: max(0, len(held) - KEPT_MAX)]:
            del (self.params if which == 0 else self.copies)[op]
            dropped += 1
        return dropped


@dataclass
class Memory:
    """What this daemon keeps between rounds: its `Kept` values and the requests it answered while the hub may still
    list them (by operation and the request's time)."""

    kept: Kept = field(default_factory=Kept)
    answered: set[tuple[str, str]] = field(default_factory=set)
    redelivered: set[tuple[str, str]] = field(default_factory=set)


def memory_for(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Memory):
        return found
    made = Memory()
    setattr(context, ATTRIBUTE, made)
    return made


# -- the executor ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DeviceKeys:
    """The public keys of a device from this executor's verified platform log."""

    kem: bytes
    sig: bytes


class Precheck(Protocol):
    """The pre-check of one operation type that needs a credential (05-runner.md section 12 step 3)."""

    async def __call__(
        self, check: Check, params: Mapping[str, Any], gitstate: Mapping[str, Any] | None, /
    ) -> Verdict: ...


PRECHECKS: Mapping[str, Precheck] = {}
"""The types this executor pre-checks; empty in this part (module docstring)."""


@dataclass
class Executor:
    """This central executor with its own keys, the device keys of its verified platform log and the hub's relay."""

    device: str
    seq: int
    kem: X25519PrivateKey
    signing: Ed25519PrivateKey
    devices: Callable[[str], DeviceKeys | None]
    relay: Relay
    wall: Callable[[], float]
    memory: Memory
    log: Callable[[str], None]
    prechecks: Mapping[str, Precheck] = field(default_factory=lambda: PRECHECKS)

    # -- the pre-checks ----------------------------------------------------------------------------------------------

    async def checks(self, listed: list[Check]) -> None:
        """Answer every open pre-check request (module docstring)."""
        memory = self.memory
        memory.answered &= {(found.operation, found.at) for found in listed}
        for found in listed:
            if (found.operation, found.at) in memory.answered:
                continue
            if await self.check(found):
                memory.answered.add((found.operation, found.at))

    async def check(self, found: Check) -> bool:
        """Answer one pre-check request; True when it is answered (or nothing is left to answer)."""
        device = self.devices(found.device)
        if device is None:
            self.log(f"check_waiting operation={found.operation} reason=device_unknown")
            return False
        try:
            peeked = await self.relay.peek(found.operation, PARAMS)
        except (HubRefusal, HubTransportError, wire.ResponseInvalid) as exc:
            return self._failed("check_failed", found.operation, exc)
        if peeked.state == "pending":
            return False
        if peeked.state != "value":
            verdict = refused("params_lost", PARAMS_LOST)
        else:
            verdict = await self._verdict(found, cast(dict[str, Any], peeked.value))
        try:
            sealed, sig = self._sealed_answer(device, CHECK, found.operation, found.session, verdict.body())
        except CryptoError as exc:  # a pre-check answer has no chunked form: above the relay's bound it is refused
            verdict = refused(exc.code, ANSWER_TOO_LARGE)
            sealed, sig = self._sealed_answer(device, CHECK, found.operation, found.session, verdict.body())
        try:
            await self.relay.answer(found.operation, CHECK, sealed=sealed, sig=sig)
        except (HubRefusal, HubTransportError) as exc:
            return self._failed("check_failed", found.operation, exc)
        self.log(f"check_answered operation={found.operation} type={found.type} outcome={verdict.outcome}")
        if peeked.state == "value":
            try:
                await self.relay.take(found.operation, PARAMS)
            except (HubRefusal, HubTransportError) as exc:
                self._failed("take_failed", found.operation, exc)  # the hub drops them when the operation ends
        return True

    async def _verdict(self, found: Check, value: dict[str, Any]) -> Verdict:
        """Open and keep the items, then ask the type's pre-check (module docstring)."""
        try:
            opened = self._opened(found, value["items"])
        except (CryptoError, handover.ItemRefused) as exc:
            self.log(f"check_refused operation={found.operation} code={getattr(exc, 'code', 'params_invalid')}")
            return refused("params_invalid", PARAMS_INVALID)
        params, gitstate = opened
        if "transfer" in params or (gitstate is not None and "transfer" in gitstate):
            return refused("upstream_error", NO_CHANNEL)
        self.memory.kept.params[found.operation] = Params(
            found.session, found.type, [dict(item) for item in value["items"]], self.wall()
        )
        precheck = self.prechecks.get(found.type)
        if precheck is None:
            return refused("upstream_error", UNSUPPORTED)
        return await precheck(found, cast(Mapping[str, Any], params["params"]), gitstate)

    def _opened(self, found: Check, items: object) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """The body of the one `params` item and of the `gitstate` item if any (`handover.open_item`; `header_invalid`
        for another set of items)."""
        if not isinstance(items, list):
            raise CryptoError("header_invalid")
        bodies: dict[str, dict[str, Any]] = {}
        for item in items:
            kind, body = handover.open_item(
                self.kem,
                item,
                operation_id=found.operation,
                session_id=found.session,
                executor=self.device,
                seq=self.seq,
            )
            if kind in bodies:
                raise CryptoError("header_invalid")
            bodies[kind] = body
        if PARAMS not in bodies:
            raise CryptoError("header_invalid")
        return bodies[PARAMS], bodies.get(GITSTATE)

    # -- the results -------------------------------------------------------------------------------------------------

    async def deliver(self, routed: Routed, *, result: object, gitstate: dict[str, object] | None) -> str:
        """Seal, keep and post the whole result of a handed-over operation (module docstring): `delivered`, or why
        nothing was posted - `boot_invalid` (the operation fails `params_invalid`), `device_unknown`, `size_exceeded`
        (no chunked form yet), `gitstate_missing` or `post_failed` (the copy is kept; a re-delivery serves it)."""
        device = self.devices(routed.device)
        if device is None:
            return "device_unknown"
        try:
            handover.verify_boot(
                device.sig,
                boot_key=routed.boot_key,
                operation_id=routed.operation,
                session_id=routed.session,
                boot_sig=routed.boot_sig,
            )
        except CryptoError:
            self.log(f"result_refused operation={routed.operation} reason=boot_invalid")
            return "boot_invalid"
        wants_gitstate = routed.type in GITSTATE_TYPES
        if wants_gitstate != (gitstate is not None):
            return "gitstate_missing"
        try:
            copy = self._copy(routed.session, routed.type, routed.operation, result, gitstate)
            to_boot = self._sealed_result(b64u_decode(routed.boot_key, 32), routed.operation, routed.session, copy)
            down = (
                None
                if gitstate is None
                else self._sealed_answer(device, GITSTATE, routed.operation, routed.session, gitstate)
            )
        except CryptoError as exc:
            self.log(f"result_refused operation={routed.operation} code={exc.code}")
            return exc.code
        self.memory.kept.copies[routed.operation] = copy
        return await self._post(routed.operation, down, to_boot, "result")

    async def _post(self, operation: str, down: tuple[bytes, str] | None, to_boot: tuple[bytes, str], what: str) -> str:
        """Post the git metadata answer, then the result (03-api.md section 4.16a)."""
        try:
            if down is not None:
                await self.relay.answer(operation, GITSTATE, sealed=down[0], sig=down[1])
            await self.relay.answer(operation, RESULT, sealed=to_boot[0], sig=to_boot[1])
        except (HubRefusal, HubTransportError) as exc:
            self._failed(f"{what}_failed", operation, exc)
            return "post_failed"
        self.log(f"{what}_delivered operation={operation} gitstate={down is not None}")
        return "delivered"

    def _copy(
        self, session: str, op_type: str, operation: str, result: object, gitstate: dict[str, object] | None
    ) -> Copy:
        """This executor's own copies, sealed to its own device key (04-crypto.md section 4.15f)."""
        own = x25519_public_raw(self.kem)
        ids = {"executor": self.device, "operation_id": operation, "session_id": session}
        fields = handover.result_fields(**ids, recipient=self.device)
        sealed = handover.seal_result(own, fields, op_type=op_type, result=result)
        kept = None
        if gitstate is not None:
            kept = handover.seal_answer(own, GITSTATE, handover.answer_fields(**ids), gitstate)
        return Copy(session, op_type, sealed, kept, self.wall())

    def _sealed_result(self, boot_public: bytes, operation: str, session: str, copy: Copy) -> tuple[bytes, str]:
        """The result of `copy` sealed to `boot_public` and signed (`size_exceeded` above the relay's bound)."""
        ids = {"executor": self.device, "operation_id": operation, "session_id": session}
        own = handover.result_fields(**ids, recipient=self.device)
        op_type, result = handover.open_result(self.kem, own, copy.result)
        fields = handover.result_fields(**ids, recipient=handover.BOOT)
        sealed = handover.seal_result(boot_public, fields, op_type=op_type, result=result)
        if not handover.in_relay(sealed):
            raise CryptoError("size_exceeded")
        return sealed, self._sign(RESULT, operation, session, sealed)

    def _sealed_answer(
        self, device: DeviceKeys, kind: str, operation: str, session: str, body: dict[str, object]
    ) -> tuple[bytes, str]:
        """A pre-check or git metadata answer sealed to the session device's key and signed (`size_exceeded` above the
        relay's bound)."""
        ids = handover.answer_fields(executor=self.device, operation_id=operation, session_id=session)
        sealed = handover.seal_answer(device.kem, kind, ids, body)
        if not handover.in_relay(sealed):
            raise CryptoError("size_exceeded")
        return sealed, self._sign(kind, operation, session, sealed)

    def _sign(self, kind: str, operation: str, session: str, sealed: bytes) -> str:
        return handover.sign_answer(
            self.signing, executor=self.device, kind=kind, operation_id=operation, session_id=session, sealed=sealed
        )

    # -- the re-deliveries -------------------------------------------------------------------------------------------

    async def redeliveries(self, listed: list[Redelivery]) -> None:
        """Answer every open request for re-delivery (module docstring)."""
        memory = self.memory
        memory.redelivered &= {(found.operation, found.at) for found in listed}
        for found in listed:
            if (found.operation, found.at) in memory.redelivered:
                continue
            if await self.redeliver(found):
                memory.redelivered.add((found.operation, found.at))

    async def redeliver(self, found: Redelivery) -> bool:
        """Answer one request for re-delivery; True when it is answered."""
        device = self.devices(found.device)
        if device is None:
            self.log(f"redelivery_waiting operation={found.operation} reason=device_unknown")
            return False
        copy = self.memory.kept.copies.get(found.operation)
        if copy is None or copy.session != found.session:
            return await self._gone(found.operation, "no_copy")
        try:
            handover.verify_boot(
                device.sig,
                boot_key=found.boot_key,
                operation_id=found.operation,
                session_id=found.session,
                boot_sig=found.boot_sig,
            )
            to_boot = self._sealed_result(b64u_decode(found.boot_key, 32), found.operation, found.session, copy)
            down = None
            if copy.gitstate is not None:
                ids = handover.answer_fields(
                    executor=self.device, operation_id=found.operation, session_id=found.session
                )
                body = handover.open_answer(self.kem, GITSTATE, ids, copy.gitstate)
                down = self._sealed_answer(device, GITSTATE, found.operation, found.session, body)
        except CryptoError as exc:
            return await self._gone(found.operation, exc.code)
        return await self._post(found.operation, down, to_boot, "redelivery") == "delivered"

    async def _gone(self, operation: str, reason: str) -> bool:
        """Answer a re-delivery `result_gone` (no seal, no signature); True when the hub took it."""
        try:
            await self.relay.answer(operation, RESULT_GONE)
        except (HubRefusal, HubTransportError) as failed:
            return self._failed("redelivery_failed", operation, failed)
        self.log(f"redelivery_gone operation={operation} reason={reason}")
        return True

    # -- a round -----------------------------------------------------------------------------------------------------

    async def round(self, desired: Mapping[str, Any] | None) -> None:
        """One pass over the lists of the desired state."""
        dropped = self.memory.kept.prune(self.wall())
        if dropped:
            self.log(f"kept_pruned count={dropped}")
        await self.checks(_listed(desired, "checks", _check))
        await self.redeliveries(_listed(desired, "redeliveries", _redelivery))

    def _failed(self, what: str, operation: str, exc: Exception) -> bool:
        code = f" code={exc.code}" if isinstance(exc, HubRefusal) else ""
        self.log(f"{what} operation={operation} error={type(exc).__name__}{code}")
        return False


# -- the lists of the desired state ----------------------------------------------------------------------------------


def takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub lists the operation protocol: its `central.api` is an integer of at least `API`."""
    level = role.section(desired).get("api")
    return isinstance(level, int) and not isinstance(level, bool) and level >= API


def _text(data: Mapping[str, Any], name: str, what: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value:
        raise wire.ResponseInvalid(what)
    return value


def _check(item: object) -> Check:
    what = "central.checks"
    data = wire.obj(item, what)
    return Check(
        operation=wire.uuid_text(data.get("operation_id"), what),
        session=wire.uuid_text(data.get("session_id"), what),
        device=wire.uuid_text(data.get("device_id"), what),
        type=_text(data, "type", what),
        at=_text(data, "at", what),
    )


def _redelivery(item: object) -> Redelivery:
    what = "central.redeliveries"
    data = wire.obj(item, what)
    return Redelivery(
        operation=wire.uuid_text(data.get("operation_id"), what),
        session=wire.uuid_text(data.get("session_id"), what),
        device=wire.uuid_text(data.get("device_id"), what),
        boot_key=_text(data, "boot_key", what),
        boot_sig=_text(data, "boot_sig", what),
        at=_text(data, "at", what),
    )


def routed(item: object) -> Routed | None:
    """An entry of `central.operations` with its hand-over, None for one without (`wire.ResponseInvalid` for a
    malformed one)."""
    what = "central.operations"
    data = wire.obj(item, what)
    if data.get("handover") is not True:
        return None
    return Routed(
        operation=wire.uuid_text(data.get("operation_id"), what),
        session=wire.uuid_text(data.get("session_id"), what),
        device=wire.uuid_text(data.get("device_id"), what),
        type=_text(data, "type", what),
        boot_key=_text(data, "boot_key", what),
        boot_sig=_text(data, "boot_sig", what),
    )


def _listed[T](desired: Mapping[str, Any] | None, name: str, parse: Callable[[object], T]) -> list[T]:
    """The well-formed entries of `central.<name>`; a malformed one is skipped (and the hub's next list counts)."""
    listed = role.section(desired).get(name)
    found: list[T] = []
    for item in listed if isinstance(listed, list) else []:
        try:
            found.append(parse(item))
        except wire.ResponseInvalid:
            continue
    return found


# -- this installation -----------------------------------------------------------------------------------------------


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.central {text}\n")
    context.log.flush()


def device_keys(context: Any) -> Callable[[str], DeviceKeys | None]:
    """The keys of a device certified now in this installation's verified platform log, None for any other."""

    def keys(device: str) -> DeviceKeys | None:
        state = book_for(context).platform_state
        if state is None or device not in state.devices or state.status(device) != CERTIFIED:
            return None
        certified = state.certifications[state.devices[device]]
        return DeviceKeys(b64u_decode(certified.kem, 32), b64u_decode(certified.sig, 32))

    return keys


def executor_for(context: Any, desired: Mapping[str, Any] | None) -> Executor | None:
    """This installation as a central executor, None while it is none (`role.acting`) or not enrolled."""
    if not role.acting(context, desired):
        return None
    sync = runtime(context)
    own = role.executors(context, desired).get(context.identity.device.device_id)
    if sync is None or own is None:
        return None
    keys = context.identity.keys
    return Executor(
        device=own.device,
        seq=own.seq,
        kem=keys.kem_key(),
        signing=keys.signing_key(),
        devices=device_keys(context),
        relay=Relay(sync.client.request),
        wall=sync.wall,
        memory=memory_for(context),
        log=lambda text: _line(context, text),
    )


async def run(context: Any, desired: Mapping[str, Any] | None) -> None:
    """One round of the executor's part of the protocol while `ENABLED`, this installation acts as a central executor
    and the hub lists the protocol (`takes`)."""
    if not ENABLED or desired is None or not takes(desired):
        return
    found = executor_for(context, desired)
    if found is not None:
        await found.round(desired)
