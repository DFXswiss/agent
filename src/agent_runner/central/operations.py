"""The central executor's part of the operation protocol (rule E-62, ADR-538 section 4b, step P4 part 3; 03-api.md
section 4.16a; 04-crypto.md sections 4.15f and 4.15g; the formats `agent_runner.central.handover`, the hub side
`agent_hub.central.transfers`).

A session whose operations are handed over sends its credential operations to the one central executor the hub named
for each of them. This module is that executor's side of the hub's transfer relay:

- **Pre-checks** (`Executor.checks`, the list `central.checks` of the desired state, `central.api` 3): for each open
  pre-check request the hub named this executor for, it reads the sealed items (`Relay.read`, the hub's route `peek`,
  kind `params`), opens each
  with its own device key and checks that it names this operation, session, executor and certification
  (`handover.open_item`), keeps the items as they came - sealed to itself - for the execution (`Kept.keep_params`),
  seals its answer `{"data", "outcome"}` to the device key of the session's runner from its own verified platform log,
  signs it (`central-answer-sig`, kind `check`), posts it (`answer`) and only then takes the items (`take`), so a
  failure in between leaves them for the next round. A `lost` items answer is a pre-check `rejected` with `params_lost`
  (nothing ran, retryable); an item that does not open or names something else is `rejected` with `params_invalid`.
- **Results** (`Executor.deliver`, called by the execution of a handed-over operation): it verifies the registration's
  `boot_sig` against the key of the registering device in its own verified platform log (`handover.verify_boot`), seals
  the whole result to the session's boot key and a copy to its own device key, seals the git metadata answer for
  `github.checkout`, `github.merge_base` and `github.commit` to the device key of the session's runner and a copy to its
  own, keeps both copies (`Kept.keep`) and posts the git metadata answer before the result, each signed. When the
  post fails, the copy stays marked due (`Copy.due`), and every later round posts it again from the copy, the git
  metadata answer first (`Executor.post_due`), until the hub took it or the copy ends: the hub answers the session's
  device `pending` meanwhile and takes a re-delivery only for an operation that ended, so nobody else asks for it.
- **Re-deliveries** (`Executor.redeliveries`, the list `central.redeliveries`): it verifies the request's `boot_sig`
  against the key of the device the entry names, opens its own copies and seals them anew - the result to the session's
  current boot key, the git metadata to that device's key - and posts them; without a copy, or with a `boot_sig` that
  does not verify, it answers `result_gone` (the hub then answers the session's device `gone`). A request for
  re-delivery replaces a due post of the same operation, whose key it supersedes.

A malformed answer of the hub, a refusal or a transport error ends only the entry it concerns; the round goes on with
the next one, and the entry is tried again with the next round.

**What this part does not do yet** (named in the pull request; each is a later part of P4):

- It pre-checks no type yet (`PRECHECKS`): until a type has a pre-check here, its pre-check is answered `rejected`
  with `upstream_error` (`UNSUPPORTED`), so no session's pre-check waits for an answer that never comes. The execution
  of an operation the hub routed to this executor is `agent_runner.central.execution` (part 6), which runs no type yet
  either and ends each such operation visibly with its result event and step.
- The archive channel (D-538-6) is not built: an item that names an upward transfer (`transfer`) is answered `rejected`
  with `upstream_error` (`NO_CHANNEL`), and `deliver` refuses a result or git metadata answer above the relay's bound
  with `size_exceeded` instead of the chunked form.
- The items of a pre-check (`Kept.keep_params`) are kept `KEEP_S` from the moment they came, the time the hub's relay
  keeps them too; the protocol asks only that they last for the execution. An operation registered so late that its
  execution starts more than 30 minutes after its pre-check finds them gone and is failed `params_lost`, retryable
  (`agent_runner.central.execution`): a declared deviation until the execution of a type, which sees the
  registration, keeps them until the execution ended.

**Wiring.** The reconcile step `central_operations` (`agent_runner.central.reconcile`) runs one round of this protocol
and then of the execution (`agent_runner.central.execution.run`) - only while this installation acts as a central
executor (`executor_for`, `role.acting`: a valid central certificate its own verified platform log confirms) and the
hub lists the protocol (`takes`). Everywhere else the step makes no call and writes nothing.

**What it keeps** (`Kept`): its copies and the items of its pre-checks are rows of this installation's store
(`runner.central_kept_copy`, `runner.central_kept_params`, runner migration `20261216230556_central_kept`), so a
restart of the daemon loses none of them: the next round posts a due copy again and serves a re-delivery from it. Every
value stays as it came or as it was sealed - the copies sealed to this executor's own device key, the items sealed to it
by the session's guest -, never in the clear (rule E-62). A copy is written before its first post, and whether its post
is still due is written after each post, so a restart between the two posts it again. A copy goes `KEEP_S` after the
first round that found its operation no longer listed, the items of a pre-check `KEEP_S` after they came (`Kept.prune`):
the runner store keeps a row only as long as its protocol needs it (rule E-66 binds the hub). The requests this daemon
answered (`Memory`) stay in memory: after a restart it answers again a request the hub still lists. A failure of the
store ends the round, not only its entry; the next round goes on from what the store committed.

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
from psycopg.types.json import Jsonb

from agent_runner.central import handover, role
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import x25519_public_raw
from agent_runner.crypto.log.platform import CERTIFIED
from agent_runner.operations import records
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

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
"""How long this executor keeps a copy of a result after its operation ended (ADR-538 section 4b point 3, 03-api.md
section 4.16a). The hub decides the end (rule E-76): the operation ended once the hub no longer lists it in
`central.operations`, and the 30 minutes count from the first round that found it absent (`Kept.mark`); while it is
listed, the copy is kept, also while its post is still due. The items of a pre-check are kept this time from the moment
they came (module docstring, "What this part does not do yet"). Both count on this executor's clock (`Executor.wall`),
which the store keeps as the rows' times."""
OPERATIONS_PAGE = 500
"""The most entries the hub lists in `central.operations` (`maxItems` of the contract): a list this long may be cut, so
an operation missing from it is not taken as ended."""
ATTRIBUTE = "central_operations"
ENTRY_ERRORS = (HubRefusal, HubTransportError, wire.ResponseInvalid, CryptoError, handover.ItemRefused)
"""What ends one entry of a round, never the round."""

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
    """The answer of `peek`: a `value` (`{items}` for `params`, `{sealed, sig, key?}` for every other kind),
    `pending`, `lost` with its code, or `gone`."""

    state: Literal["value", "pending", "lost", "gone"]
    value: dict[str, Any] | None = None
    code: str | None = None


# -- the transfer relay of the hub -----------------------------------------------------------------------------------


class Relay:
    """The executor's calls of the hub's transfer relay (03-api.md section 4.16a); every answer is checked for its form
    (`wire.ResponseInvalid`)."""

    def __init__(self, request: Request) -> None:
        self._request = request

    async def read(self, operation: str, kind: str) -> Peeked:
        """The value of `kind` without taking it (the hub's route `peek`)."""
        answer = await self._request("POST", PEEK, {"operation_id": operation, "kind": kind})
        return _peeked(answer, kind)

    async def take(self, operation: str, kind: str) -> None:
        await self._request("POST", TAKE, {"operation_id": operation, "kind": kind})

    async def answer(self, operation: str, kind: str, *, sealed: bytes | None = None, sig: str | None = None) -> None:
        """Post a value (`check`, `gitstate`, `result` with `sealed` and `sig`) or `result_gone` (neither); the key
        item of the chunked form comes with the archive channel."""
        body: dict[str, object] = {"operation_id": operation, "kind": kind}
        if sealed is not None:
            body["sealed"] = b64u_encode(sealed)
        if sig is not None:
            body["sig"] = sig
        await self._request("POST", ANSWER, body)


SEAL_FORMS = (frozenset({"sealed", "sig"}), frozenset({"sealed", "sig", "key"}))


def _peeked(answer: Mapping[str, object], kind: str) -> Peeked:
    """The form of a `peek` answer for `kind` (03-api.md section 4.16a): the items only for `params`, a seal only for
    every other kind; any other form is `wire.ResponseInvalid`."""
    keys = frozenset(answer)
    if keys == {"pending"} and answer["pending"] is True:
        return Peeked("pending")
    if keys == {"gone"} and answer["gone"] is True:
        return Peeked("gone")
    if keys == {"lost"} and isinstance(answer["lost"], str) and answer["lost"] in LOST_CODES:
        return Peeked("lost", code=str(answer["lost"]))
    if kind == PARAMS and keys == {"items"} and isinstance(answer["items"], list):
        return Peeked("value", value=dict(answer))
    if kind != PARAMS and keys in SEAL_FORMS and isinstance(answer["sealed"], str):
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
    """This executor's own copy of a result and of its git metadata answer, sealed to its own device key, with the
    device and boot key it goes to and whether its post is still due (module docstring). `ended_at` is the first round
    that found its operation no longer listed in `central.operations` (the hub's end of it, `KEEP_S`), None while the
    hub lists it. `version` names the stored copy this value was read from or written as (`Kept.keep` counts it up
    with every newer result of the operation), so a note of its post (`Kept.settle`) changes only that copy."""

    session: str
    type: str
    result: bytes
    gitstate: bytes | None
    device: str
    boot_key: str
    due: bool = True
    ended_at: float | None = None
    version: int = 0


COPY_COLUMNS = (
    "operation_id::text, session_id::text, type, result, gitstate, device_id::text, boot_key, due,"
    " extract(epoch FROM ended_at)::float8, version"
)


def _copy_of(row: tuple[Any, ...]) -> tuple[str, Copy]:
    operation, session_id, op_type, result, gitstate, device, boot_key, due, ended_at, version = row
    copy = Copy(session_id, op_type, bytes(result), None if gitstate is None else bytes(gitstate), device, boot_key)
    copy.due, copy.ended_at, copy.version = bool(due), ended_at, int(version)
    return operation, copy


@dataclass
class Kept:
    """The pre-checks and copies this executor keeps, by operation, in its store (module docstring, "What it keeps"):
    `runner.central_kept_params` and `runner.central_kept_copy`. Every call is one committed unit."""

    pool: Any

    async def keep_params(self, operation: str, held: Params) -> None:
        """Keep the items of a pre-check as they came; a newer pre-check of the operation replaces them."""
        async with session(self.pool) as conn:
            await conn.execute(
                "INSERT INTO runner.central_kept_params (operation_id, session_id, type, items, kept_at)"
                " VALUES (%s, %s, %s, %s, to_timestamp(%s)) ON CONFLICT (operation_id) DO UPDATE SET"
                " session_id = EXCLUDED.session_id, type = EXCLUDED.type, items = EXCLUDED.items,"
                " kept_at = EXCLUDED.kept_at",
                (operation, held.session, held.type, Jsonb(held.items), held.kept_at),
            )

    async def params(self, operation: str) -> Params | None:
        """The items of the operation's pre-check, None when none are kept."""
        async with session(self.pool) as conn:
            cur = await conn.execute(
                "SELECT session_id::text, type, items, extract(epoch FROM kept_at)::float8"
                " FROM runner.central_kept_params WHERE operation_id = %s",
                (operation,),
            )
            row = await cur.fetchone()
        return None if row is None else Params(row[0], row[1], list(row[2]), row[3])

    async def keep(self, operation: str, copy: Copy, now: float) -> None:
        """Keep the copies of a result as they are (due, open); a newer result of the operation replaces them and gets
        the next `version`, which `copy` takes."""
        async with session(self.pool) as conn:
            cur = await conn.execute(
                "INSERT INTO runner.central_kept_copy (operation_id, session_id, type, result, gitstate, device_id,"
                " boot_key, due, kept_at, ended_at, version)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, to_timestamp(%s), NULL, 1) ON CONFLICT (operation_id)"
                " DO UPDATE SET session_id = EXCLUDED.session_id, type = EXCLUDED.type, result = EXCLUDED.result,"
                " gitstate = EXCLUDED.gitstate, device_id = EXCLUDED.device_id, boot_key = EXCLUDED.boot_key,"
                " due = EXCLUDED.due, kept_at = EXCLUDED.kept_at, ended_at = NULL,"
                " version = runner.central_kept_copy.version + 1 RETURNING version",
                (
                    operation,
                    copy.session,
                    copy.type,
                    copy.result,
                    copy.gitstate,
                    copy.device,
                    copy.boot_key,
                    copy.due,
                    now,
                ),
            )
            row = await cur.fetchone()
        assert row is not None  # an upsert with RETURNING always answers its row
        copy.version = int(row[0])

    async def copy(self, operation: str) -> Copy | None:
        """The copies of the operation's result, None when none are kept."""
        async with session(self.pool) as conn:
            cur = await conn.execute(
                f"SELECT {COPY_COLUMNS} FROM runner.central_kept_copy WHERE operation_id = %s", (operation,)
            )
            row = await cur.fetchone()
        return None if row is None else _copy_of(row)[1]

    async def due(self) -> list[tuple[str, Copy]]:
        """Every copy whose post is still due, in the order they were kept."""
        async with session(self.pool) as conn:
            cur = await conn.execute(
                f"SELECT {COPY_COLUMNS} FROM runner.central_kept_copy WHERE due ORDER BY kept_at, operation_id"
            )
            rows = await cur.fetchall()
        return [_copy_of(row) for row in rows]

    async def settle(self, operation: str, copy: Copy, due: bool) -> bool:
        """Note whether the post of `copy` is still due - only on the stored copy `copy` was read from or written as
        (`Copy.version`): a newer result of the operation kept meanwhile is never marked by the post of an older one.
        True when that copy was still stored."""
        async with session(self.pool) as conn:
            cur = await conn.execute(
                "UPDATE runner.central_kept_copy SET due = %s WHERE operation_id = %s AND version = %s",
                (due, operation, copy.version),
            )
        return cur.rowcount == 1

    async def mark(self, listed: frozenset[str], now: float) -> None:
        """Note the end of every copy's operation the hub no longer lists (`KEEP_S`): the first round that finds it
        absent sets `ended_at`; a listed operation has none."""
        names = sorted(listed)
        async with session(self.pool) as conn, conn.transaction():
            await conn.execute(
                "UPDATE runner.central_kept_copy SET ended_at = NULL"
                " WHERE ended_at IS NOT NULL AND operation_id::text = ANY(%s::text[])",
                (names,),
            )
            await conn.execute(
                "UPDATE runner.central_kept_copy SET ended_at = to_timestamp(%s)"
                " WHERE ended_at IS NULL AND NOT operation_id::text = ANY(%s::text[])",
                (now, names),
            )

    async def prune(self, now: float) -> int:
        """Drop the items of a pre-check that came `KEEP_S` ago or earlier and every copy whose operation ended `KEEP_S`
        ago or earlier; the number dropped."""
        async with session(self.pool) as conn, conn.transaction():
            stale = await conn.execute(
                "DELETE FROM runner.central_kept_params WHERE kept_at <= to_timestamp(%s)", (now - KEEP_S,)
            )
            ended = await conn.execute(
                "DELETE FROM runner.central_kept_copy WHERE ended_at <= to_timestamp(%s)", (now - KEEP_S,)
            )
        return stale.rowcount + ended.rowcount


@dataclass
class Memory:
    """What this daemon keeps between rounds in memory: the requests it answered while the hub may still list them (by
    operation and the request's time). Its copies and pre-checks are in the store (`Kept`)."""

    answered: set[tuple[str, str]] = field(default_factory=set)
    redelivered: set[tuple[str, str]] = field(default_factory=set)


def memory_for(context: Any) -> Memory:
    """The `Memory` of this daemon, made with the first call."""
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
    """This central executor with its own keys, the device keys of its verified platform log, the hub's relay and what
    it keeps in its store."""

    device: str
    seq: int
    kem: X25519PrivateKey
    signing: Ed25519PrivateKey
    devices: Callable[[str], DeviceKeys | None]
    relay: Relay
    wall: Callable[[], float]
    memory: Memory
    kept: Kept
    log: Callable[[str], None]
    prechecks: Mapping[str, Precheck] = field(default_factory=lambda: PRECHECKS)

    # -- the pre-checks ----------------------------------------------------------------------------------------------

    async def checks(self, listed: list[Check]) -> None:
        """Answer every open pre-check request (module docstring); a failure ends only its entry."""
        memory = self.memory
        memory.answered &= {(found.operation, found.at) for found in listed}
        for found in listed:
            if (found.operation, found.at) in memory.answered:
                continue
            try:
                answered = await self.check(found)
            except ENTRY_ERRORS as exc:
                answered = self._failed("check_failed", found.operation, exc)
            if answered:
                memory.answered.add((found.operation, found.at))

    async def check(self, found: Check) -> bool:
        """Answer one pre-check request; True when it is answered. A refusal, a transport error or a malformed answer
        of the hub raises (`ENTRY_ERRORS`), and the items stay for the next round; only a failed `take` after the
        answer is logged here, since the hub drops the items when the operation ends."""
        device = self.devices(found.device)
        if device is None:
            self.log(f"check_waiting operation={found.operation} reason=device_unknown")
            return False
        peeked = await self.relay.read(found.operation, PARAMS)
        if peeked.state == "pending":
            return False
        if peeked.state != "value":
            verdict = refused("params_lost", PARAMS_LOST)
        else:
            value = cast(dict[str, Any], peeked.value)
            verdict = await self._verdict(found, value["items"])
        try:
            sealed, sig = self._sealed_answer(device, CHECK, found.operation, found.session, verdict.body())
        except CryptoError as exc:  # a pre-check answer has no chunked form: above the relay's bound it is refused
            verdict = refused(exc.code, ANSWER_TOO_LARGE)
            sealed, sig = self._sealed_answer(device, CHECK, found.operation, found.session, verdict.body())
        await self.relay.answer(found.operation, CHECK, sealed=sealed, sig=sig)
        self.log(f"check_answered operation={found.operation} type={found.type} outcome={verdict.outcome}")
        if peeked.state == "value":
            try:
                await self.relay.take(found.operation, PARAMS)
            except (HubRefusal, HubTransportError) as exc:
                self._failed("take_failed", found.operation, exc)
        return True

    async def _verdict(self, found: Check, items: list[dict[str, Any]]) -> Verdict:
        """Open and keep the items, then ask the type's pre-check (module docstring)."""
        try:
            params, gitstate = self.opened(found, items)
        except (CryptoError, handover.ItemRefused) as exc:
            self.log(f"check_refused operation={found.operation} code={exc.code}")
            return refused("params_invalid", PARAMS_INVALID)
        if "transfer" in params or (gitstate is not None and "transfer" in gitstate):
            return refused("upstream_error", NO_CHANNEL)
        await self.kept.keep_params(
            found.operation, Params(found.session, found.type, [dict(item) for item in items], self.wall())
        )
        precheck = self.prechecks.get(found.type)
        if precheck is None:
            return refused("upstream_error", UNSUPPORTED)
        return await precheck(found, cast(Mapping[str, Any], params["params"]), gitstate)

    def opened(self, found: Check, items: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """The body of the one `params` item and of the `gitstate` item if any (`handover.open_item`; `header_invalid`
        for another set of items): at the pre-check and again at the execution (`agent_runner.central.execution`)."""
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
        (no chunked form yet) or `gitstate_missing` -, or `post_failed`: the copy is kept and due, and the next rounds
        post it again (`post_due`)."""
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
        if (routed.type in GITSTATE_TYPES) != (gitstate is not None):
            return "gitstate_missing"
        try:
            copy = self._copy(routed, result, gitstate)
            to_boot, down = self._sealed(copy, routed.operation, device)
        except CryptoError as exc:
            self.log(f"result_refused operation={routed.operation} code={exc.code}")
            return exc.code
        await self.kept.keep(routed.operation, copy, self.wall())  # kept due before the first post
        return await self._post(routed.operation, copy, down, to_boot, "result")

    async def post_due(self) -> None:
        """Post every copy whose post is still due, the git metadata answer first (module docstring)."""
        for operation, copy in await self.kept.due():
            device = self.devices(copy.device)
            if device is None:
                self.log(f"result_waiting operation={operation} reason=device_unknown")
                continue
            to_boot, down = self._sealed(copy, operation, device)  # sealed once already in `deliver`
            await self._post(operation, copy, down, to_boot, "result")

    async def _post(
        self, operation: str, copy: Copy, down: tuple[bytes, str] | None, to_boot: tuple[bytes, str], what: str
    ) -> str:
        """Post the git metadata answer, then the result (03-api.md section 4.16a); the copy is due until both came."""
        try:
            if down is not None:
                await self.relay.answer(operation, GITSTATE, sealed=down[0], sig=down[1])
            await self.relay.answer(operation, RESULT, sealed=to_boot[0], sig=to_boot[1])
        except (HubRefusal, HubTransportError) as exc:
            copy.due = what == "result"
            await self.kept.settle(operation, copy, copy.due)
            self._failed(f"{what}_failed", operation, exc)
            return "post_failed"
        copy.due = False  # the copy stays until `KEEP_S` after the hub no longer lists its operation (`Kept.mark`)
        await self.kept.settle(operation, copy, False)
        self.log(f"{what}_delivered operation={operation} gitstate={down is not None}")
        return "delivered"

    def _copy(self, routed: Routed, result: object, gitstate: dict[str, object] | None) -> Copy:
        """This executor's own copies, sealed to its own device key (04-crypto.md section 4.15f)."""
        own = x25519_public_raw(self.kem)
        ids = {"executor": self.device, "operation_id": routed.operation, "session_id": routed.session}
        fields = handover.result_fields(**ids, recipient=self.device)
        result = records.stripped(result) if isinstance(result, Mapping) else result  # `records.DEVICE_ONLY`
        sealed = handover.seal_result(own, fields, op_type=routed.type, result=result)
        kept = None
        if gitstate is not None:
            kept = handover.seal_answer(own, GITSTATE, handover.answer_fields(**ids), gitstate)
        return Copy(routed.session, routed.type, sealed, kept, routed.device, routed.boot_key)

    def _sealed(
        self, copy: Copy, operation: str, device: DeviceKeys
    ) -> tuple[tuple[bytes, str], tuple[bytes, str] | None]:
        """The result of `copy` sealed to its boot key and its git metadata to `device`, each signed."""
        to_boot = self._sealed_result(b64u_decode(copy.boot_key, 32), operation, copy.session, copy)
        down = None
        if copy.gitstate is not None:
            ids = handover.answer_fields(executor=self.device, operation_id=operation, session_id=copy.session)
            body = handover.open_answer(self.kem, GITSTATE, ids, copy.gitstate)
            down = self._sealed_answer(device, GITSTATE, operation, copy.session, body)
        return to_boot, down

    def _sealed_result(self, boot_public: bytes, operation: str, session: str, copy: Copy) -> tuple[bytes, str]:
        """The result of `copy` sealed to `boot_public` and signed (`size_exceeded` above the relay's bound)."""
        ids = {"executor": self.device, "operation_id": operation, "session_id": session}
        own = handover.result_fields(**ids, recipient=self.device)
        op_type, result = handover.open_result(self.kem, own, copy.result)
        result = records.stripped(result) if isinstance(result, Mapping) else result  # a copy kept before the rule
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
        """Answer every open request for re-delivery (module docstring); a failure ends only its entry."""
        memory = self.memory
        memory.redelivered &= {(found.operation, found.at) for found in listed}
        for found in listed:
            if (found.operation, found.at) in memory.redelivered:
                continue
            if await self.redeliver(found):
                memory.redelivered.add((found.operation, found.at))

    async def redeliver(self, found: Redelivery) -> bool:
        """Answer one request for re-delivery; True when it is answered. It replaces a due post of the operation."""
        copy = await self.kept.copy(found.operation)
        if copy is not None and copy.session == found.session and copy.due:
            copy.due = False  # the request supersedes the due post at once, also while its device is unknown here
            await self.kept.settle(found.operation, copy, False)
        device = self.devices(found.device)
        if device is None:
            self.log(f"redelivery_waiting operation={found.operation} reason=device_unknown")
            return False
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
        return await self._post(found.operation, copy, down, to_boot, "redelivery") == "delivered"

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
        """One pass over the lists of the desired state, then the due posts. The end of a copy's operation is the hub's:
        only a whole list `central.operations` (shorter than `OPERATIONS_PAGE`) tells which operations ended."""
        now = self.wall()
        listed = operation_ids(desired)
        if listed is not None:
            await self.kept.mark(listed, now)
        dropped = await self.kept.prune(now)
        if dropped:
            self.log(f"kept_pruned count={dropped}")
        await self.checks(_listed(desired, "checks", _check))
        await self.redeliveries(_listed(desired, "redeliveries", _redelivery))
        await self.post_due()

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


def operation_ids(desired: Mapping[str, Any] | None) -> frozenset[str] | None:
    """The IDs of the operations the hub lists open for this executor in `central.operations`, or None when the list
    does not tell which ended: no list (an older hub) or a list of `OPERATIONS_PAGE` entries or more, which may be cut.
    An entry without a text ID is skipped."""
    listed = role.section(desired).get("operations")
    if not isinstance(listed, list) or len(listed) >= OPERATIONS_PAGE:
        return None
    return frozenset(
        item["operation_id"]
        for item in listed
        if isinstance(item, Mapping) and isinstance(item.get("operation_id"), str)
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
        kept=Kept(context.pool),
        log=lambda text: _line(context, text),
    )
