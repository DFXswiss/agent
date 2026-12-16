"""The session device's part of the operation protocol (rule E-62, ADR-538 section 4b, step P4 part 4; 05-runner.md
section 12.5; 03-api.md sections 4.16a and 7.1; the formats `agent_runner.central.handover`, the hub side
`agent_hub.central.transfers`, the central executor's side `agent_runner.central.operations`).

The session device is the runner device the session's guest runs on. For a handed-over operation it carries values
between the guest and the hub's transfer relay, checks the central executor's key and signatures against its own
verified platform log, and opens only what is sealed to its own device key:

- **Route** (`SessionDevice.route`, `POST /v1/device/central-checks/route`): the one executor the hub names for the
  operation and its certification `seq`, or none - then the operation goes down the pipeline of 05-runner.md section 12
  without hand-over. The device takes the named executor only when its own check of the central certificates confirms
  it at exactly that `seq` (`named`, `agent_runner.central.role.confirmed`); else the pre-check fails retryable
  (`EXECUTOR_UNVERIFIED`), since nothing ran.
- **Pre-check request** (`SessionDevice.request_check`): it hands the checked executor's device key to the guest
  (`PUT .../handover/{operation_id}`), takes the `params` item the guest sealed to it (`POST .../params`), seals its own
  `gitstate` item when the caller gives one (04-crypto.md section 4.15g, sender `runner`) and sends both
  (`POST /v1/device/central-checks`).
- **Pre-check answer** (`SessionDevice.check_answer`): it reads the answer (`peek`, kind `check`), verifies the
  executor's `central-answer-sig`, opens it with its own device key and takes it (`take`). `pending` is no loss; a
  `lost` of the hub - and a value whose signature does not verify or that does not open - fails the pre-check
  retryable, since nothing ran.
- **Registration** (`SessionDevice.registration`): the fields of step 5 of 05-runner.md section 12 for a handed-over
  operation, `handover: true`, the session's boot key and the device's `boot_sig` over it (label `handover-boot`).
- **Delivery** (`SessionDevice.deliver`): for `github.checkout`, `github.merge_base` and `github.commit` it first reads
  the git metadata answer (kind `gitstate`), verifies and opens it and holds it unapplied; then it reads the result
  (kind `result`), verifies its signature, hands the guest the executor again (the guest holds it only in memory, so a
  restarted guest or a moved session has none) and then the sealed result (`POST .../result`). Only once the
  guest opened it does it take both values and give the caller the result and the held git metadata, which the caller
  writes into its store. A `lost` of the hub, a value that does not verify, and a result the guest's current boot key
  cannot open (`stale`) are asked for again (`POST /v1/device/central-transfers/redeliver`, with the session's current
  boot key and its `boot_sig`): the operation ran, so it is never failed retryable. Only the hub's `gone` ends it:
  the caller fails the operation `answer_lost` (`ANSWER_LOST`) and, for the three types above, marks the repository's
  merge state in the session unknown (`Delivery.merge_unknown`).

The device decides nothing (rule E-76): the hub names the executor and tells "not there yet", "lost" and "gone"; the
device applies no time and counts no attempts of its own - it asks again exactly when the hub's answer says so. A
refusal of the hub, a transport error, a malformed answer or a refusal of the guest raises (`ENTRY_ERRORS`, the
classes of `agent_runner.guestlink.errors`) and changes nothing, so the caller's next round asks the same again.
Only IDs, kinds and states are logged, never a value.

**What this part does not do yet** (named in the pull request; each is a later part of P4):

- It is not wired: nothing calls it. The wiring into the pipeline of 05-runner.md section 12 - which session is handed
  over (`runner.session.boot_key`, the guest change, `limits.api` 6, `central.handover`), the registration at the hub
  (pull request #1371), the reading at the hint `reconcile` from `central.transfers` (pull request #1384), the guest's
  export and the checks of step 3 on its metadata, and the writing of the held git metadata into the store - follows.
- The archive channel (D-538-6) is not built: a result or git metadata answer in the chunked form (`archive`,
  `large`) is reported as `transfer` and nothing is taken, so the part that builds the channel carries it on.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.central import handover
from agent_runner.central.operations import CHECK, GITSTATE, GITSTATE_TYPES, RESULT, Peeked, Relay, Request, Verdict
from agent_runner.central.role import Executor
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink.errors import GuestError
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError

ROUTE = "/v1/device/central-checks/route"
CHECKS = "/v1/device/central-checks"
REDELIVER = "/v1/device/central-transfers/redeliver"
OUTCOMES = frozenset({"passed", "rejected", "held"})
"""The outcomes of a pre-check answer (04-crypto.md section 4.15f)."""
ENTRY_ERRORS = (HubRefusal, HubTransportError, wire.ResponseInvalid, GuestError)
"""What a step raises and changes nothing by: the caller's next round asks the same again."""

EXECUTOR_UNVERIFIED = (
    "The central executor the hub named does not verify against this device's platform log; nothing ran, ask for it"
    " again."
)
CHECK_UNVERIFIED = "The pre-check answer of the central executor does not verify; nothing ran, ask for it again."
CHECK_LOST = "The hub lost the pre-check of the central executor; nothing ran, ask for it again."
ANSWER_LOST = (
    "The operation ran at the central executor, but its result is gone; check its effect before you ask for it again."
)


class Guest(Protocol):
    """The guest control routes of a handed-over operation (03-api.md section 7.1, `agent_runner.guestlink.client`)."""

    async def handover_executor(self, session_id: str, operation_id: str, request: Mapping[str, Any]) -> None: ...

    async def handover_params(
        self, session_id: str, operation_id: str, params: Mapping[str, Any]
    ) -> dict[str, Any]: ...

    async def handover_result(self, session_id: str, operation_id: str, sealed: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Route:
    """The executor the hub named for an operation, with its certification and the address of its archive channel."""

    executor: str
    seq: int
    channel: str | None


@dataclass(frozen=True)
class Requested:
    """The outcome of a pre-check request: `sent` to the checked `executor`, `unrouted` (no executor serves the session
    now or the type needs no credential: the pipeline of section 12 without hand-over), or `unverified` (the named
    executor does not verify here: the pre-check fails retryable, `EXECUTOR_UNVERIFIED`)."""

    state: Literal["sent", "unrouted", "unverified"]
    executor: Executor | None = None
    route: Route | None = None


@dataclass(frozen=True)
class Answered:
    """The pre-check answer as the device read it: `pending`, `lost` (the pre-check fails retryable with `code` and
    `message`) or `verdict`, the executor's answer the device holds, rejects or registers by."""

    state: Literal["pending", "lost", "verdict"]
    verdict: Verdict | None = None
    code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class Handed:
    """A handed-over operation whose result the device delivers: its IDs and type, the executor it was registered
    with (as this device's own check confirmed it) and the session's current boot key."""

    operation: str
    session: str
    type: str
    executor: Executor
    boot_key: str


@dataclass(frozen=True)
class Delivery:
    """What a round of the delivery found: `pending`, `asked` (a re-delivery was asked), `gone` (fail `answer_lost`),
    `transfer` (the chunked form, carried on by the archive channel's part) or `opened` with the result and the held
    git metadata answer."""

    state: Literal["pending", "asked", "gone", "transfer", "opened"]
    type: str
    result: object = None
    gitstate: dict[str, object] | None = None

    @property
    def merge_unknown(self) -> bool:
        """A `gone` of an operation that changes the session's git state: the caller marks the repository's merge
        state unknown, so a later `github.commit` with `merge: true` waits for a new `github.merge_base`."""
        return self.state == "gone" and self.type in GITSTATE_TYPES


def named(executors: Mapping[str, Executor], route: Route) -> Executor | None:
    """The executor of `route` when this device's own check confirms it at exactly the route's `seq`
    (`agent_runner.central.role.confirmed`), else None: its keys come from the verified platform log, never from the
    hub."""
    found = executors.get(route.executor)
    return found if found is not None and found.seq == route.seq else None


def parse_route(answer: Mapping[str, object]) -> Route | None:
    """The route of the hub's answer, None for `executor_id` and `seq` both null (`wire.ResponseInvalid` for another
    form)."""
    what = "central-checks/route"
    if set(answer) != {"executor_id", "seq", "channel"}:
        raise wire.ResponseInvalid(what)
    executor, seq, channel = answer["executor_id"], answer["seq"], answer["channel"]
    if channel is not None and not isinstance(channel, str):
        raise wire.ResponseInvalid(what)
    if executor is None and seq is None:
        return None
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise wire.ResponseInvalid(what)
    return Route(wire.uuid_text(executor, what), seq, channel)


@dataclass
class SessionDevice:
    """This runner device as the device of a handed-over operation's session: its ID and keys, the hub's signed
    requests and its log line."""

    device: str
    kem: X25519PrivateKey
    signing: Ed25519PrivateKey
    request: Request
    log: Callable[[str], None]

    @property
    def relay(self) -> Relay:
        return Relay(self.request)

    # -- the pre-check -----------------------------------------------------------------------------------------------

    async def route(self, operation: str, session: str, op_type: str) -> Route | None:
        """The executor the hub names for the operation, None for none."""
        body = {"operation_id": operation, "session_id": session, "type": op_type}
        return parse_route(await self.request("POST", ROUTE, body))

    async def request_check(
        self,
        guest: Guest,
        executors: Mapping[str, Executor],
        *,
        operation: str,
        session: str,
        op_type: str,
        params: Mapping[str, Any],
        gitstate: dict[str, object] | None = None,
    ) -> Requested:
        """Ask the route, hand the checked executor to the guest and send the guest's `params` item with this device's
        `gitstate` item if any (module docstring). `executors` are the central executors this device's own check
        confirms (`agent_runner.central.role.executors`); `gitstate` is the body of 04-crypto.md section 4.15g."""
        route = await self.route(operation, session, op_type)
        if route is None:
            self.log(f"check_unrouted operation={operation} type={op_type}")
            return Requested("unrouted")
        executor = named(executors, route)
        if executor is None:
            self.log(f"check_unverified operation={operation} executor={route.executor} seq={route.seq}")
            return Requested("unverified", route=route)
        await guest.handover_executor(session, operation, _executor_request(executor, op_type))
        sealed = await guest.handover_params(session, operation, params)
        items = [wire.obj(sealed.get("item"), "handover/params")]
        if gitstate is not None:
            fields = handover.item_fields(kind=GITSTATE, operation_id=operation, session_id=session)
            items.append(handover.seal_item(executor.kem, fields, gitstate, executor=executor.device, seq=executor.seq))
        await self.request("POST", CHECKS, {"operation_id": operation, "items": items})
        self.log(f"check_sent operation={operation} type={op_type} items={len(items)}")
        return Requested("sent", executor, route)

    async def check_answer(self, executor: Executor, *, operation: str, session: str) -> Answered:
        """Read, verify, open and take the executor's pre-check answer (module docstring)."""
        peeked = await self.relay.read(operation, CHECK)
        if peeked.state == "pending":
            return Answered("pending")
        if peeked.state != "value":
            code = peeked.code or "check_lost"
            self.log(f"check_lost operation={operation} code={code}")
            return Answered("lost", code=code, message=CHECK_LOST)
        try:
            sealed = self._verified(executor, CHECK, peeked, operation=operation, session=session)
            ids = handover.answer_fields(executor=executor.device, operation_id=operation, session_id=session)
            body = handover.open_answer(self.kem, CHECK, ids, sealed)
            verdict = _verdict(body)
        except CryptoError as exc:
            self.log(f"check_unverified operation={operation} code={exc.code}")
            return Answered("lost", code="check_lost", message=CHECK_UNVERIFIED)
        await self._take(operation, CHECK)
        self.log(f"check_answered operation={operation} outcome={verdict.outcome}")
        return Answered("verdict", verdict)

    # -- the registration --------------------------------------------------------------------------------------------

    def registration(self, *, operation: str, session: str, boot_key: str) -> dict[str, object]:
        """The hand-over fields of a registration (05-runner.md section 12.5, 04-crypto.md section 4.15f)."""
        boot_sig = handover.sign_boot(self.signing, boot_key=boot_key, operation_id=operation, session_id=session)
        return {"handover": True, "boot_key": boot_key, "boot_sig": boot_sig}

    # -- the delivery ------------------------------------------------------------------------------------------------

    async def deliver(self, guest: Guest, handed: Handed) -> Delivery:
        """One round of the delivery of a handed-over operation's result (module docstring)."""
        held: dict[str, object] | None = None
        if handed.type in GITSTATE_TYPES:
            found = await self._gitstate(handed)
            if isinstance(found, Delivery):
                return found
            held = found
        peeked = await self.relay.read(handed.operation, RESULT)
        if peeked.state != "value":
            return await self._absent(handed, RESULT, peeked)
        try:
            self._verified(handed.executor, RESULT, peeked, operation=handed.operation, session=handed.session)
        except CryptoError as exc:
            self.log(f"delivery_unverified operation={handed.operation} kind={RESULT} code={exc.code}")
            return await self._redeliver(handed, handed.boot_key)
        value = cast(dict[str, Any], peeked.value)
        # the guest keeps the executor only in its control process's memory: after a restart of the guest or a move of
        # the session it holds none, and its result route answers `409 state_conflict` - the PUT again is idempotent
        await guest.handover_executor(handed.session, handed.operation, _executor_request(handed.executor, handed.type))
        opened = await guest.handover_result(handed.session, handed.operation, value["sealed"])
        state = opened.get("state")
        if state == "stale":
            current = opened.get("boot_key")
            if not isinstance(current, str):
                raise wire.ResponseInvalid("handover/result")
            self.log(f"delivery_stale operation={handed.operation}")
            return await self._redeliver(handed, current)
        if state in ("archive", "large"):
            return self._transfer(handed, RESULT)
        if state != "opened" or opened.get("type") != handed.type:
            raise wire.ResponseInvalid("handover/result")
        await self._take(handed.operation, RESULT)
        if held is not None:
            await self._take(handed.operation, GITSTATE)
        self.log(f"delivery_opened operation={handed.operation} gitstate={held is not None}")
        return Delivery("opened", handed.type, opened.get("result"), held)

    async def _gitstate(self, handed: Handed) -> dict[str, object] | Delivery:
        """The git metadata answer, verified and opened, to hold unapplied; or what the round found instead."""
        peeked = await self.relay.read(handed.operation, GITSTATE)
        if peeked.state != "value":
            return await self._absent(handed, GITSTATE, peeked)
        try:
            sealed = self._verified(
                handed.executor, GITSTATE, peeked, operation=handed.operation, session=handed.session
            )
            ids = handover.answer_fields(
                executor=handed.executor.device, operation_id=handed.operation, session_id=handed.session
            )
            held = handover.open_answer(self.kem, GITSTATE, ids, sealed)
        except CryptoError as exc:
            self.log(f"delivery_unverified operation={handed.operation} kind={GITSTATE} code={exc.code}")
            return await self._redeliver(handed, handed.boot_key)
        if set(held) == handover.LARGE_KEYS:
            return self._transfer(handed, GITSTATE)
        return held

    async def _absent(self, handed: Handed, kind: str, peeked: Peeked) -> Delivery:
        """The hub's answer for a value it does not hold: `pending` waits, `lost` asks for a re-delivery, `gone` ends
        the operation `answer_lost`."""
        if peeked.state == "pending":
            return Delivery("pending", handed.type)
        if peeked.state == "gone":
            self.log(f"delivery_gone operation={handed.operation} kind={kind}")
            return Delivery("gone", handed.type)
        self.log(f"delivery_lost operation={handed.operation} kind={kind} code={peeked.code}")
        return await self._redeliver(handed, handed.boot_key)

    async def _redeliver(self, handed: Handed, boot_key: str) -> Delivery:
        """Ask the executor for the result and its git metadata again, for `boot_key` (03-api.md section 4.16a)."""
        boot_sig = handover.sign_boot(
            self.signing, boot_key=boot_key, operation_id=handed.operation, session_id=handed.session
        )
        body = {"operation_id": handed.operation, "boot_key": boot_key, "boot_sig": boot_sig}
        await self.request("POST", REDELIVER, body)
        self.log(f"delivery_asked operation={handed.operation}")
        return Delivery("asked", handed.type)

    def _transfer(self, handed: Handed, kind: str) -> Delivery:
        self.log(f"delivery_transfer operation={handed.operation} kind={kind}")
        return Delivery("transfer", handed.type)

    # -- the values of the relay -------------------------------------------------------------------------------------

    @staticmethod
    def _verified(executor: Executor, kind: str, peeked: Peeked, *, operation: str, session: str) -> bytes:
        """The sealed bytes of a value whose `central-answer-sig` verifies with the executor's key of the verified
        platform log (`signature_invalid`, `header_invalid` otherwise: the value counts as lost)."""
        value = cast(dict[str, Any], peeked.value)
        sealed = b64u_decode(value["sealed"])
        handover.verify_answer(
            executor.sig,
            executor=executor.device,
            kind=kind,
            operation_id=operation,
            session_id=session,
            sealed=sealed,
            sig=value["sig"],
        )
        return sealed

    async def _take(self, operation: str, kind: str) -> None:
        """Take a value that was read; a failure is only logged, since the device holds what it read and the hub drops
        the value with the operation or its relay's bound."""
        try:
            await self.relay.take(operation, kind)
        except (HubRefusal, HubTransportError) as exc:
            code = f" code={exc.code}" if isinstance(exc, HubRefusal) else ""
            self.log(f"take_failed operation={operation} kind={kind} error={type(exc).__name__}{code}")


def _executor_request(executor: Executor, op_type: str) -> dict[str, object]:
    """The body of the guest's `PUT .../handover/{operation_id}`: the checked executor and the operation's type."""
    return {"executor": executor.device, "seq": executor.seq, "kem": b64u_encode(executor.kem), "type": op_type}


def _verdict(body: Mapping[str, object]) -> Verdict:
    """The pre-check answer of an opened body (`header_invalid` for another outcome or data)."""
    outcome, data = body["outcome"], body["data"]
    if not isinstance(outcome, str) or outcome not in OUTCOMES or not isinstance(data, dict):
        raise CryptoError("header_invalid")
    return Verdict(cast(Any, outcome), data)
