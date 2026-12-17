"""The operation protocol at the hub: routes, pre-checks and the transfer relay (rule E-62, ADR-538 section 4b;
03-api.md section 4.16a).

The session's device of a handed-over operation and the central executor that runs it exchange content only through
the hub's transfer relay (`agent_hub.central.transfer`), which holds it in memory and never opens it. The hub keeps the
metadata it decides with in `hub.central_route` and `hub.central_transfer` (appended, never changed or deleted, E-66),
so a receiver tells "not there yet" from "lost" by the hub's answer and applies no time of its own (rule E-76):

- **Route** (`route`, `POST /v1/device/central-checks/route`, the device of the session - a platform device that
  announced `central.handover`, else `403 forbidden`): `{operation_id, session_id, type}` -> `{executor_id, seq,
  channel}`. For a type that needs a credential the hub names the online valid central executor that serves the
  session's workgroup by the rule of the routing (`agent_hub.central.store.candidates`, 03-api.md section 8.3) and
  records it with the operation's ID, the asking device and the executor's certification `seq`; the same request again
  answers the same route while the same device asks and its executor still serves the session under the same
  certification, else a new route (a new row: for the device the session moved to, which then alone sends the
  pre-check and reads its answer, and for the same executor certified again, whose new `seq` the guest seals to).
  `executor_id` null: none serves the session now (or the type needs no credential), and the device registers the
  operation as before. `channel` is the address of the executor's archive channel as it reported it last (outbox item
  `central_channel`, `agent_hub.central.channel.newest`), null while it reported none. An operation ID already routed
  for another session or type is `409 id_conflict`.
- **Pre-check request** (`check_request`, `POST /v1/device/central-checks`, the device the newest route of the
  operation named while the session runs on it, else `404 not_found`): `{operation_id, items}` - exactly one item of
  kind `params` and at most one of kind `gitstate` (04-crypto.md section 4.15g), each naming the operation and its
  session and holding one key entry for exactly the executor and certification of the route, else
  `400 params_invalid` and nothing is kept. The hub records that the items came (kind `params`) and keeps them in the
  relay for the executor, drops a pre-check answer of an earlier attempt still held, and hints `reconcile` to the
  executor.
- **Answer** (`answer`, `POST /v1/device/central-transfers/answer`): `check` from the executor of the operation's
  newest route after its pre-check request came; `gitstate`, `result` and `result_gone` from the executor the
  operation was routed to at its registration (`hub.operation.executor_id`) - else `404 not_found`. `gitstate` only for
  `github.checkout`, `github.merge_base` and `github.commit` (`400 params_invalid` otherwise). The hub records that
  the value came, keeps it in the relay for the session's device (`recipient`: the device that asked for its
  re-delivery last, else the registering device; for `check` the device of the route) and hints `reconcile` to it.
  `result_gone` holds no value.
- **Peek** (`peek`, `POST /v1/device/central-transfers/peek`, the receiver - the route's executor for `params`, the
  route's device for `check` while the session runs on it, the recipient for `gitstate` and `result`, else
  `404 not_found`): the value without taking it, or `{pending: true}`, `{lost: <code>}` or `{gone: true}` decided
  from the record (`_decide`).
- **Take** (`take`, `POST /v1/device/central-transfers/take`, as `peek`): the receiver took the value it read; the
  relay drops it and the hub records it. A repetition (nothing held) changes nothing.
- **Re-delivery** (`redeliver`, `POST /v1/device/central-transfers/redeliver`, the device the session of a handed-over
  operation that ended runs on now, else `404 not_found`): `{operation_id, boot_key, boot_sig}`. The hub records the
  request with the requesting device, the key and the signature (it only hands `boot_sig` on: the executor verifies
  it), drops the values of the operation still held for an earlier key and hints `reconcile` to the executor. From
  then the result and the git metadata go to the requesting device.
- **The end of an operation** (`ended`, the signal `operation.finished` after the commit, `agent_hub.central.signals`):
  the relay drops the operation's pre-check items and pre-check answer; its result and git metadata answer stay for
  their delivery and re-delivery, until taken or `agent_hub.central.transfer.KEEP` after they came.

"Handed over" means an operation routed to a central executor at its registration that has a route of this protocol.

**The bound of a value** (`VALUE_CHARS`): measured on the value as it travels, its encoded text in the body - an item's
`content`, a seal, a key item. A value above it is refused with `params_invalid` and its pointer; a result, a git
metadata answer and a `gitstate` item get the reason `chunked_form`, since they take the chunked form over the archive
channel (04-crypto.md section 4.15f), while a pre-check answer and a `params` item have no chunked path yet
(`CHUNKED_KINDS`). So a value holds at most 196608 bytes (192 KiB) of sealed content; a larger result or git metadata
answer takes the chunked form, a larger pre-check answer or `params` item is refused.

**The format** of the items, seals, key items and signatures is the one of `agent_runner.central.handover` (04-crypto.md
sections 4.15f and 4.15g, pull request #1357): an item is `{fields, content, keys}` with exactly one key entry and
always a `content` (a large `gitstate` item seals only its transfer envelope); every value of the executor is a seal
with its `central-answer-sig`, and a key item of a data key travels next to its seal as `key: {sealed, sig}`, `sig`
its own `central-answer-sig` of the kind `key`. The hub checks only sizes, presence and kinds and opens nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.central import channel, store
from agent_hub.central.transfer import RELAY
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.operations.steps import FINISHED_STATES
from agent_hub.platformjoin.store import certified_seq

Connection = psycopg.Connection[Any]
PARAMS, CHECK, GITSTATE, RESULT, RESULT_GONE = "params", "check", "gitstate", "result", "result_gone"
CAME, TAKEN, REDELIVER = "came", "taken", "redeliver"
VALUE_CHARS = 256 * 1024
"""The bound of one value of the relay, measured on its encoded text as it travels in the body (module docstring)."""
KEY_CHARS = 1024
"""The bound of a key entry or key item: one data key sealed to one recipient (04-crypto.md section 4.15f)."""
CHUNKED = "chunked_form"
"""The reason of a refusal of a value above `VALUE_CHARS` of a kind that takes the chunked form (`CHUNKED_KINDS`)."""
CHUNKED_KINDS = frozenset({"gitstate", "result"})
"""The kinds with a chunked path over the archive channel: a result and a git metadata answer down, a `gitstate` item
up; a pre-check answer and a `params` item have none yet (the pull request of the pre-check decides it)."""
GONE_AFTER = timedelta(minutes=30)
"""A re-delivery no executor answered within this time is `gone` (03-api.md section 4.16a): the executor keeps its
own copy at least 30 minutes after the operation ended."""
GITSTATE_TYPES = frozenset({"github.checkout", "github.merge_base", "github.commit"})
"""The operations that change a session's git state: only they get a git metadata answer (ADR-538 section 4b
point 4)."""
LOST = {PARAMS: "params_lost", CHECK: "check_lost", GITSTATE: "gitstate_lost", RESULT: "result_lost"}
SENDERS = {PARAMS: "guest", GITSTATE: "runner"}
"""The sender each item kind names in its fields (04-crypto.md section 4.15g)."""

ROUTE_NEWEST = (
    "SELECT session_id, device_id, type, executor_id, executor_seq FROM hub.central_route"
    " WHERE operation_id = %s ORDER BY id DESC LIMIT 1"
)
RECORD = "SELECT id, step, kind, device_id, at FROM hub.central_transfer WHERE operation_id = %s ORDER BY id"
ASKING = (
    "SELECT s.device_id, s.wg_id, coalesce(d.kind = 'platform' AND %s = ANY(d.features), false)"
    " FROM hub.session s LEFT JOIN hub.device d ON d.id = %s WHERE s.id = %s"
)
"""The session of a route with its device and workgroup, and whether the asking device is a platform device that
announced `central.handover` (`route`): one statement, not three (ADR-1191)."""
INSERT = (
    "INSERT INTO hub.central_transfer (operation_id, session_id, step, kind, device_id, executor_id, boot_key,"
    " boot_sig, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


@dataclass(frozen=True)
class Presence:
    """What tells whether an executor still serves: the hub's root key, its time and the presence window
    (`AGENT_HUB_DEVICE_ONLINE_SECONDS`)."""

    root_key: bytes
    now: datetime
    online_seconds: int


@dataclass(frozen=True)
class Route:
    """The newest route of an operation."""

    session_id: UUID
    device_id: UUID
    type: str
    executor_id: UUID
    executor_seq: int


@dataclass(frozen=True)
class Routed:
    """A handed-over operation as its registration stored it."""

    session_id: UUID
    device_id: UUID
    type: str
    state: str
    executor_id: UUID


@dataclass(frozen=True)
class Row:
    """One row of an operation's record."""

    id: int
    step: str
    kind: str | None
    device_id: UUID
    at: datetime


def _newest_route(connection: Connection, operation: UUID) -> Route | None:
    row = connection.execute(ROUTE_NEWEST, (operation,)).fetchone()
    return None if row is None else Route(*cast(tuple[UUID, UUID, str, UUID, int], row))


def _routed(connection: Connection, operation: UUID) -> Routed | None:
    """The operation when it was routed to a central executor at its registration and has a route of this protocol."""
    row = connection.execute(
        "SELECT o.session_id, o.device_id, o.type, o.state, o.executor_id FROM hub.operation o"
        " WHERE o.id = %s AND o.executor_id IS NOT NULL"
        " AND EXISTS (SELECT 1 FROM hub.central_route r WHERE r.operation_id = o.id)",
        (operation,),
    ).fetchone()
    return None if row is None else Routed(*cast(tuple[UUID, UUID, str, str, UUID], row))


def _record(connection: Connection, operation: UUID) -> list[Row]:
    rows = connection.execute(RECORD, (operation,)).fetchall()
    return [Row(*cast(tuple[int, str, str | None, UUID, datetime], row)) for row in rows]


def _newest(record: Sequence[Row], step: str, kind: str | None = None) -> Row | None:
    found = [row for row in record if row.step == step and row.kind == kind]
    return found[-1] if found else None


def _present(connection: Connection, executor: UUID, presence: Presence) -> bool:
    """The executor still holds a valid central certificate and is online (`store.online`)."""
    return store.is_executor(connection, executor, presence.root_key) and bool(
        store.online(connection, [executor], now=presence.now, online_seconds=presence.online_seconds)
    )


def _write(
    connection: Connection,
    operation: UUID,
    session: UUID,
    step: str,
    kind: str | None,
    *,
    device: UUID,
    executor: UUID,
    at: datetime,
    boot: tuple[bytes, bytes] | None = None,
) -> None:
    key, sig = (None, None) if boot is None else boot
    connection.execute(INSERT, (operation, session, step, kind, device, executor, key, sig, at))


def _decoded(value: str, pointer: str, limit: int = VALUE_CHARS, *, chunked: bool = False) -> bytes:
    """A b64u value of the relay at `pointer`, at most `limit` encoded characters as it travels (module docstring):
    above it `400 params_invalid`, with the reason `chunked_form` for a value of a kind that takes the chunked form
    (`chunked`); a value that is not canonical base64url or empty `400 params_invalid`."""
    if len(value) > limit:
        detail: dict[str, Any] = {"pointers": [pointer]}
        if chunked:
            detail["reason"] = CHUNKED
        raise HubError("params_invalid", detail=detail)
    try:
        raw = b64u_decode(value)
    except CryptoError:
        raise HubError("params_invalid", detail={"pointers": [pointer]}) from None
    if not raw:
        raise HubError("params_invalid", detail={"pointers": [pointer]})
    return raw


# -- the route ----------------------------------------------------------------------------------------------------


def _keeps(connection: Connection, newest: Route, device: UUID, found: Sequence[UUID], root_key: bytes) -> bool:
    """The route still holds for `device`: it names that device, its executor is among the executors that may take the
    operation now (`found`, `store.candidates`) and still has the certification the guest sealed to."""
    return (
        newest.device_id == device
        and newest.executor_id in found
        and newest.executor_seq == certified_seq(connection, newest.executor_id, root_key)
    )


def named(
    connection: Connection,
    device: UUID,
    *,
    operation: UUID,
    session: UUID,
    operation_type: str,
    wg_id: UUID,
    presence: Presence,
) -> UUID | None:
    """The executor of a registration's hand-over (`store.route_operation`): the one the operation's newest route names,
    when that route is of `session` and `operation_type` and still holds for `device` (`_keeps`, as `route` keeps it);
    None otherwise, and the registration is then `rejected` with `params_lost`."""
    newest = _newest_route(connection, operation)
    if newest is None or (newest.session_id, newest.type) != (session, operation_type):
        return None
    found = store.candidates(
        connection,
        device=device,
        wg_id=wg_id,
        root_key=presence.root_key,
        now=presence.now,
        online_seconds=presence.online_seconds,
    )
    return newest.executor_id if _keeps(connection, newest, device, found, presence.root_key) else None


def route(
    connection: Connection, device: UUID, *, operation: UUID, session: UUID, operation_type: str, presence: Presence
) -> dict[str, Any]:
    """`POST /v1/device/central-checks/route` (module docstring)."""
    row = connection.execute(ASKING, (store.HANDOVER, device, session)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[0] != device or not row[2]:
        raise HubError("forbidden")
    none: dict[str, Any] = {"executor_id": None, "seq": None, "channel": None}
    if not store.needs_credential(operation_type):
        return none
    newest = _newest_route(connection, operation)
    if newest is not None and (newest.session_id, newest.type) != (session, operation_type):
        raise HubError("id_conflict")
    found = store.candidates(
        connection,
        device=device,
        wg_id=cast(UUID, row[1]),
        root_key=presence.root_key,
        now=presence.now,
        online_seconds=presence.online_seconds,
    )
    if newest is not None and _keeps(connection, newest, device, found, presence.root_key):
        return {
            "executor_id": str(newest.executor_id),
            "seq": newest.executor_seq,
            "channel": channel.newest(connection, newest.executor_id),
        }
    if not found:
        return none
    # the first candidate, also for the device the session moved to and for an executor certified again: a new route
    # names the asking device, which alone sends the pre-check and reads its answer, and the executor's current
    # certification, which the guest seals to (`candidates` names only validly certified executors)
    executor = found[0]
    seq = cast(int, certified_seq(connection, executor, presence.root_key))
    connection.execute(
        "INSERT INTO hub.central_route (operation_id, session_id, device_id, type, executor_id, executor_seq,"
        " routed_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (operation, session, device, operation_type, executor, seq, presence.now),
    )
    return {"executor_id": str(executor), "seq": seq, "channel": channel.newest(connection, executor)}


# -- the pre-check request ----------------------------------------------------------------------------------------


def _check_items(items: Sequence[Mapping[str, Any]], operation: UUID, route_found: Route) -> None:
    """Exactly one `params` item and at most one `gitstate` item, each naming the operation, its session and the
    sender of its kind, with one key entry for exactly the route's executor and certification, and its content within
    the bound (04-crypto.md section 4.15g; a large `gitstate` item seals only its transfer envelope, so it has a
    content as well)."""
    kinds = [item["fields"]["kind"] for item in items]
    if kinds.count(PARAMS) != 1 or kinds.count(GITSTATE) > 1:
        raise HubError("params_invalid", detail={"pointers": ["/items"]})
    for index, item in enumerate(items):
        fields = item["fields"]
        if (
            UUID(fields["operation_id"]) != operation
            or UUID(fields["session_id"]) != route_found.session_id
            or fields["sender"] != SENDERS[fields["kind"]]
        ):
            raise HubError("params_invalid", detail={"pointers": [f"/items/{index}/fields"]})
        _decoded(item["content"], f"/items/{index}/content", chunked=fields["kind"] in CHUNKED_KINDS)
        [key] = item["keys"]
        if (UUID(key["device"]), key["seq"]) != (route_found.executor_id, route_found.executor_seq):
            raise HubError("params_invalid", detail={"pointers": [f"/items/{index}/keys/0"]})
        _decoded(key["sealed"], f"/items/{index}/keys/0/sealed", KEY_CHARS)


def _runs_on(connection: Connection, session: UUID, device: UUID) -> bool:
    """The session runs on `device` now (one lookup of `hub.session` by its primary key): a device the session left
    neither sends its pre-check nor reads its answer, also before the new device asked for a route."""
    row = connection.execute("SELECT device_id FROM hub.session WHERE id = %s", (session,)).fetchone()
    return row is not None and row[0] == device


def check_request(
    connection: Connection, device: UUID, *, operation: UUID, items: Sequence[Mapping[str, Any]], now: datetime
) -> UUID:
    """`POST /v1/device/central-checks` (module docstring): the executor to tell."""
    found = _newest_route(connection, operation)
    if found is None or found.device_id != device or not _runs_on(connection, found.session_id, device):
        raise HubError("not_found")
    _check_items(items, operation, found)
    _write(connection, operation, found.session_id, CAME, PARAMS, device=device, executor=found.executor_id, at=now)
    RELAY.put((operation, PARAMS), {"items": [dict(item) for item in items]}, now)
    RELAY.take((operation, CHECK))  # an answer to an earlier attempt is no answer to this one
    return found.executor_id


# -- the values of the executor -----------------------------------------------------------------------------------


def _recipient(record: Sequence[Row], routed: Routed) -> UUID:
    """The device a result and its git metadata go to: the one that asked for their re-delivery last, else the one
    that registered the operation."""
    asked = _newest(record, REDELIVER)
    return routed.device_id if asked is None else asked.device_id


def _value(kind: str, sealed: str | None, key: Mapping[str, str] | None, sig: str | None) -> dict[str, Any]:
    """The value a kind holds, in the form of 04-crypto.md section 4.15f (`400 params_invalid` otherwise): `check` a
    seal and its signature; `gitstate` and `result` a seal and its signature, and the key item of a data key when the
    seal names the chunked form (`{"large": ...}`, `{"archive": ...}`); `result_gone` nothing."""
    sealed_shape = sealed is not None and sig is not None
    shapes = {
        CHECK: sealed_shape and key is None,
        GITSTATE: sealed_shape,
        RESULT: sealed_shape,
        RESULT_GONE: sealed is None and key is None and sig is None,
    }
    if not shapes[kind]:
        raise HubError("params_invalid", detail={"pointers": ["/kind"]})
    value: dict[str, Any] = {}
    if sealed is not None:
        _decoded(sealed, "/sealed", chunked=kind in CHUNKED_KINDS)
        value.update(sealed=sealed, sig=sig)
    if key is not None:
        _decoded(key["sealed"], "/key/sealed", KEY_CHARS)
        value["key"] = dict(key)
    return value


def answer(
    connection: Connection,
    executor: UUID,
    *,
    operation: UUID,
    kind: str,
    value: tuple[str | None, Mapping[str, str] | None, str | None],
    now: datetime,
) -> UUID:
    """`POST /v1/device/central-transfers/answer` (module docstring): the device to tell. `value` is the body's
    `(sealed, key, sig)`."""
    held = _value(kind, *value)
    if kind == CHECK:
        found = _newest_route(connection, operation)
        if found is None or found.executor_id != executor:
            raise HubError("not_found")
        record = _record(connection, operation)
        if _newest(record, CAME, PARAMS) is None:
            raise HubError("not_found")
        session, recipient = found.session_id, found.device_id
    else:
        routed = _routed(connection, operation)
        if routed is None or routed.executor_id != executor:
            raise HubError("not_found")
        if kind == GITSTATE and routed.type not in GITSTATE_TYPES:
            raise HubError("params_invalid")
        session, recipient = routed.session_id, _recipient(_record(connection, operation), routed)
    _write(connection, operation, session, CAME, kind, device=recipient, executor=executor, at=now)
    if kind != RESULT_GONE:
        RELAY.put((operation, kind), held, now)
    return recipient


# -- the receivers ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Reading:
    """What a receiver may read of an operation: the record, the executor named for the kind, the session and the
    session's device of the kind (the sender of `params`, the receiver of every other kind)."""

    record: list[Row]
    executor: UUID
    session: UUID
    device: UUID


def _reading(connection: Connection, device: UUID, operation: UUID, kind: str) -> _Reading:
    """The operation's record for its receiver of `kind` (module docstring), else `404 not_found`."""
    if kind in (PARAMS, CHECK):
        found = _newest_route(connection, operation)
        receiver = None if found is None else (found.executor_id if kind == PARAMS else found.device_id)
        if found is None or receiver != device:
            raise HubError("not_found")
        if kind == CHECK and not _runs_on(connection, found.session_id, device):
            raise HubError("not_found")  # the pre-check answer follows the session (`_runs_on`)
        record = _record(connection, operation)
        if kind == CHECK and _newest(record, CAME, PARAMS) is None:
            raise HubError("not_found")
        return _Reading(record, found.executor_id, found.session_id, found.device_id)
    routed = _routed(connection, operation)
    if routed is None:
        raise HubError("not_found")
    record = _record(connection, operation)
    if _recipient(record, routed) != device:
        raise HubError("not_found")
    return _Reading(record, routed.executor_id, routed.session_id, device)


def _redelivery(record: Sequence[Row], came: Row | None, now: datetime) -> dict[str, Any] | None:
    """The answer to a re-delivery the executor has not answered with the kind yet: `gone` once it answered
    `result_gone` or `GONE_AFTER` passed since the request, else `pending`; None without such a request."""
    asked = _newest(record, REDELIVER)
    if asked is None or (came is not None and came.id > asked.id):
        return None
    gone = _newest(record, CAME, RESULT_GONE)
    if (gone is not None and gone.id > asked.id) or now - asked.at >= GONE_AFTER:
        return {"gone": True}
    return {"pending": True}


def _decide(
    connection: Connection, reading: _Reading, operation: UUID, kind: str, presence: Presence
) -> dict[str, Any]:
    """The answer of `peek` from the hub's record (03-api.md section 4.16a)."""
    record, came = reading.record, _newest(reading.record, CAME, kind)
    asked = _redelivery(record, came, presence.now) if kind in (GITSTATE, RESULT) else None
    if asked is not None:
        return asked
    held = RELAY.peek((operation, kind), presence.now)
    if held is not None:
        return held
    if kind == CHECK:
        # an answer counts for the newest pre-check request only
        request = cast(Row, _newest(record, CAME, PARAMS))
        came = came if came is not None and came.id > request.id else None
    lost = came is not None or (kind != PARAMS and not _present(connection, reading.executor, presence))
    return {"lost": LOST[kind]} if lost else {"pending": True}


def peek(connection: Connection, device: UUID, *, operation: UUID, kind: str, presence: Presence) -> dict[str, Any]:
    """`POST /v1/device/central-transfers/peek` (module docstring)."""
    return _decide(connection, _reading(connection, device, operation, kind), operation, kind, presence)


def take(connection: Connection, device: UUID, *, operation: UUID, kind: str, now: datetime) -> bool:
    """`POST /v1/device/central-transfers/take` (module docstring): True when a value was held and is taken now."""
    reading = _reading(connection, device, operation, kind)
    if not RELAY.take((operation, kind)):
        return False
    _write(
        connection, operation, reading.session, TAKEN, kind, device=reading.device, executor=reading.executor, at=now
    )
    return True


def redeliver(
    connection: Connection, device: UUID, *, operation: UUID, boot_key: str, boot_sig: str, now: datetime
) -> UUID:
    """`POST /v1/device/central-transfers/redeliver` (module docstring): the executor to tell."""
    routed = _routed(connection, operation)
    if routed is None or routed.state not in FINISHED_STATES:
        raise HubError("not_found")
    current = connection.execute("SELECT device_id FROM hub.session WHERE id = %s", (routed.session_id,)).fetchone()
    if current is None or current[0] != device:
        raise HubError("not_found")
    try:
        boot = (b64u_decode(boot_key, 32), b64u_decode(boot_sig, 64))
    except CryptoError:
        raise HubError("params_invalid") from None
    _write(
        connection,
        operation,
        routed.session_id,
        REDELIVER,
        None,
        device=device,
        executor=routed.executor_id,
        at=now,
        boot=boot,
    )
    for kind in (GITSTATE, RESULT):  # sealed to an earlier key, or kept for the device the session left
        RELAY.take((operation, kind))
    return routed.executor_id


ENDS_WITH = (PARAMS, CHECK)
"""The values an operation's end drops (module docstring): its result and git metadata answer stay for their delivery
and re-delivery."""


def ended(operation: UUID) -> None:
    """The operation reached a final state (the signal `operation.finished`, after the commit): the relay drops its
    pre-check items and pre-check answer."""
    for kind in ENDS_WITH:
        RELAY.take((operation, kind))
