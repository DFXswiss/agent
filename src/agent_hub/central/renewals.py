"""Pending renewals a runner device hands to the central executor (rule E-62, ADR-538 section 6, step P2; 03-api.md
section 4.16a, 04-crypto.md section 4.15c).

A renewal of a further subscription holds the provider's new refresh token until the hub confirmed the record's next
version (ADR-092 section 2); the device that asked the provider keeps it in a table of its own store until then
(`runner.subscription_renewal` or `runner.program_renewal`, by the kind of the subscription).
Once the measurement of the owner is central (`agent_hub.usage.polling.central_for`), the hub accepts that write only
from the measuring device (`agent_hub.subscriptions.routes`), which is a central executor. So the runner device hands
every such row over: sealed to the device key of each central executor ("sealed to the central executor" of ADR-538
section 1 before step P5) and signed with its own device key. The hub stores ciphertext and metadata only and never
holds a key; it checks the signature with the sender's public key.

- **Hand over** (`hand_over`, `POST /v1/device/renewal-handovers`, any active platform device that may read the
  owner's records): `{subscription_id, owner_id, base_version, generation, items: [{device, seq, sealed, sig,
  generation_sig}]}` -> `{handed, confirmed, outcome}`, `seq` the certification of the executor (its
  `device_certify` in the platform log) whose keys the sender sealed to. `handed` false: the measurement of this owner
  is not central (no central executor that takes the measurement is eligible for the owner), or the record is gone,
  primary or another owner's - nothing is stored and the device writes the renewal itself, as before. A record of
  another kind than `records.SUBSCRIPTION`, or of an unknown one (below), goes only to an executor that announced
  `central.program_renewal`: an older runner knows no such row, so without one the answer is `handed` false as well
  and nothing is stored, unless the renewal was opened again (below), which waits. Otherwise every item for
  a central
  executor of the owner whose `seq` is that executor's valid certification and whose signatures verify is stored once
  per sender, record, replaced version, generation (below), executor and certification (`executor_seq`; the same again
  changes nothing; an item for any other device or for an older certification is passed over). So an executor certified
  again under the same device ID with new keys gets a new copy beside the one sealed to its old keys, which it could
  only refuse. A request without any such item is `400 params_invalid` (the sender reads the central certificates and
  the platform log again).
  `confirmed` (`_settled`): a central executor confirmed this renewal with `written`, `gone` or `superseded` (that
  `outcome`), or the newest copy of every executor (its highest `executor_seq`) is refused (`refused`) and every
  executor that may get the renewal has one sealed to its valid certification: a request names at most `MAX_ITEMS`, and
  the one that opens it may be among the others, or was certified again since its copy was refused. Null until then,
  also while one copy is refused and another - of another executor or of the same executor's newer certification - is
  still open: the sender deletes its row only when confirmed. Audit
  `renewal_handover.put {subscription, base_version, executors}` for a request that stored a copy.
- **The generation** of a renewal is the digest of the signature of the record it replaces (`crypto.renewal_generation`,
  signed by the sender). A record deleted and created again under its ID reaches its old versions again, so the ID and
  the version alone name renewals of two logins: every copy, every confirmation and every answer is of one generation.
  A **request without one** comes from a runner of an older release. Its copies are kept apart (`generation` null) and
  it is told how they ended only while no record of this ID was ever removed (`records.removed`): then a version of it
  exists once, and so does its renewal. Once one was removed, nobody can tell which login the request means, and it is
  never told `confirmed`: the device keeps its row, perhaps the only copy of a refresh token, until its runner is
  updated and names the generation. A copy that is there already is not stored again. `generation` and the
  `generation_sig` of every item come together or not at all: anything else is `400 params_invalid` at `/generation`,
  whoever the renewal is for.
- **For the executor** (`listed`, the field `central.renewals` of `GET /v1/device/state`): the hand-overs addressed to
  it and sealed to its valid certification that nobody confirmed, oldest first, at most `PAGE`. A copy keeps the kind
  its record had when it was handed over (`kind`), whatever became of the record or its ID.
- **The kind** (`_kind`) is known before anything is stored, because it decides who gets the renewal. It is the present
  record's when the generation is that record's, and else the one an earlier copy of the generation was stored with.
  Without either it is the present record's as well, unless a removed record of the same ID was of another kind: then
  the renewal may be of that one and the kind is unknown (null). Such a copy goes only to an executor that takes every
  kind. A copy stored without a kind gets it with the next hand-over that knows it; a copy that has one is not
  locked, and one that another transaction holds is left to the hand-over after that (`_name_kind`).
- **Confirm** (`confirm`, `POST /v1/device/renewal-handovers/confirm`, the executor that holds the copy - addressed to
  it and sealed to its valid certification, else `404 not_found`):
  `{handover_id, outcome}` with `written` (the hub holds the renewed version), `gone` (the record no longer exists),
  `superseded` (a newer login replaced the renewal) or `refused` (the hand-over does not verify or open on the
  executor at the hub's platform-log head: its sender is decertified, the signature or the seal fails, or the sealed
  records are not the ones the fields name). `written`, `gone` and `superseded` confirm every open hand-over of the
  same sender, record, replaced version and generation, so no other executor writes it again. Without a generation they
  confirm only the executor's own copy once a record of the ID was removed: another copy may be of the next login
  (`_SAME_LOGIN`). `refused` confirms only
  the executor's own copy, so one executor whose copy does not open never closes a copy another one can still write. The
  sender is told to reconcile. Audit `renewal_handover.confirm {subscription,
  base_version, sender, outcome}`; a confirmation again changes nothing.
- **The proof of a confirmation** (`confirmed_generation`, migration `20261229090300_renewal_proof`): a confirmation
  names the generation it ends, and the trigger `renewal_handover_proof` skips one that does not on a row with a
  generation. The hub code of before confirms by sender, record and version alone, so while it runs beside this one or
  after a rollback its late confirmation of one login would end the renewal of the next.
- **A renewal that ended** (`written`, `gone`, `superseded`) gets no further copy, whoever asks: an executor that was
  certified or joined since would write a renewal that is settled. `hand_over` answers with its end, also while nobody
  would get it, and the trigger `renewal_handover_reopened` stores no copy of it, whichever hub code
  asks. A request without a generation after a removal of the ID is the one exception: nobody knows which login it
  means, so its copy is stored as before. `refused` ends no renewal: another executor may still open its copy.
- **A new copy and the end of its renewal never miss each other** (migration `20261229170000_renewal_settled`): the
  database serialises them by a lock of the transaction on sender, record and replaced version, whichever hub code
  asks. The trigger of a new copy takes it before it looks for the end; the trigger `renewal_handover_settled` takes it
  after a confirmation that ends a renewal and then ends every open copy that confirmation did not see.
- **A renewal opened again** (`reopened`, migration `20261229123000_renewal_reopened`): its confirmation may have meant
  another login, so it is open although it holds one, for every function here (`_OPEN`). Its record may hold a later
  renewal of the same refresh token by now, so only an executor that announced `central.renewal_freshness` is listed it
  or gets a new copy: an older one does not compare and would write the older access token over the newer one.
  `reopened_at` (migration `20261229133000_renewal_reopened_at`) keeps that origin on every copy for good, while
  `reopened` ends with the confirmation, so the rule holds as well after a copy was refused. While
  the owner has executors that take the measurement but none of them takes the kind and compares, the answer is
  `handed` true and not confirmed, for both kinds alike, and nothing is
  stored: the row waits, and the sender keeps its own; so it does when there is no executor and the sender itself does
  not compare. The confirmation of the executor takes the place of the former one,
  which `hub.row_history` keeps. The hub code of before reads `confirmed_at` alone, so to it the row is confirmed: it
  lists it to nobody, and the row is still there for this code. The trigger `renewal_handover_reopened` marks every
  new copy of such a renewal, whichever hub code stores it. While it waits and a copy of it can be opened or may still
  come (`may_hand_over`), nobody gets a claim on its record (`agent_hub.credentials.claims.reopened_waits`).
- **Who asks** (`features.asking`): what a runner may be listed, or told to write itself, follows the abilities the
  request names (header `Agent-Renewal-Features`), never the last announcement of its live channel alone: after a
  rollback the older runner of the same certificate asks before its channel is back. The announcement decides only for
  whom a copy is stored; a copy is of no use to a runner that is not listed it.
- **One order of the locks**: the confirmations that end one renewal run one after the other (`_SETTLING`), lock its
  copies by their ID (`_LOCKED`) and then take the lock of the triggers. A hand-over takes that lock with its first new
  copy and waits for no row after it. So none of them waits for the other in a circle, and the hub code of before,
  which locks its rows and then meets the trigger, keeps the same order.

Nothing is ever deleted (E-66): a confirmed hand-over keeps its row; the hub inserts a row, sets its confirmation once
(once more for a renewal opened again) and gives a row without a kind its kind once, nothing else, and the writer has
no DELETE.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.central import store
from agent_hub.credentials import records
from agent_hub.credentials.eligibility import holds, writes_for
from agent_hub.crypto import central as crypto
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.device import features
from agent_hub.errors import HubError
from agent_hub.platformjoin.store import certified_seq

Connection = psycopg.Connection[Any]
PAGE = 8
MAX_ITEMS = 8
REFUSED = "refused"
ENDS = ("written", "gone", "superseded")
"""The outcomes that end a renewal for every executor."""
OUTCOMES = (*ENDS, REFUSED)
OPEN: dict[str, bool | str | None] = {"confirmed": False, "outcome": None}
NOT_CENTRAL: dict[str, bool | str | None] = {"handed": False, **OPEN}
NOBODY: Mapping[UUID, int | None] = {}
_OPEN = "(confirmed_at IS NULL OR reopened)"
"""A copy nobody confirmed, or one that was opened again (module docstring)."""
_OTHER_KIND = (
    "SELECT EXISTS (SELECT 1 FROM hub.row_history WHERE table_name = 'credential' AND op = 'delete'"
    " AND row_key ->> 'id' = %s AND old_values ->> 'kind' <> %s)"
)
"""Whether a record of an ID was removed that was of another kind: one probe of the partial index over the removed
credential records (`records.removed`)."""
_LOCKED = (
    "WITH own AS (SELECT id FROM hub.renewal_handover"
    " WHERE device_id = %s AND subscription_id = %s AND base_version = %s AND {rows} ORDER BY id FOR UPDATE{free}) "
)
"""The copies of one hand-over a statement changes, locked by their ID; `free` ` SKIP LOCKED` leaves out those another
transaction holds."""
_SAME_LOGIN = (
    "(generation IS NOT NULL OR id = %s OR NOT EXISTS (SELECT 1 FROM hub.row_history d"
    " WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = %s))"
)
"""The copies a confirmation may end with its own: without a generation none once a record of the ID was removed, the
exception of the trigger `renewal_handover_settled`. It stands in the statement that finds the copies: one that sees a
copy of the next login sees the removal before it as well."""
_SETTLING = "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 1))"
"""The confirmations that end one renewal, one after the other: two of them, each with a copy the other did not see,
would wait for each other's rows. It is no lock of the triggers (`20261229170000_renewal_settled`, seed 0), which a
confirmation takes only after its rows."""


def _kind(
    connection: Connection,
    device: UUID,
    found: records.Identity,
    base_version: int,
    generation: str | None,
) -> str | None:
    """The kind of the renewal of the record ID of `found`, None when nobody can tell it (module docstring)."""
    if generation is not None:
        if generation == crypto.renewal_generation({"sig": b64u_encode(found.sig)}):
            return found.kind
        row = connection.execute(
            "SELECT kind FROM hub.renewal_handover WHERE device_id = %s AND subscription_id = %s AND base_version = %s"
            " AND generation = %s AND kind IS NOT NULL LIMIT 1",
            (device, found.id, base_version, generation),
        ).fetchone()
        if row is not None:
            return str(row[0])
    ambiguous = connection.execute(_OTHER_KIND, (str(found.id), found.kind)).fetchone()
    return None if cast(tuple[bool], ambiguous)[0] else found.kind


def _recipients(
    connection: Connection,
    owner: UUID,
    kind: str | None,
    root_key: bytes,
    renewal: tuple[UUID, UUID, int, str | None],
    *,
    named: frozenset[str] | None,
) -> list[UUID] | None:
    """The central executors that take the measurement and are eligible for the owner (a user's `CK`, or an
    organization's key for the subscriptions it owns, ADR-1892: `writes_for`), without the sender; for a record of
    another kind than `records.SUBSCRIPTION`, or of an unknown one, only those that announced
    `features.PROGRAM_RENEWAL`, and for a `renewal` (sender, record, replaced version, generation) that was ever opened
    again only those that announced `features.RENEWAL_FRESHNESS` (module docstring), the conditions of `listed`. None
    when it was opened again and none of the executors of the owner did, or there is none at all and the sender, which
    would write it itself, does not compare either (`named`, `features.asking`): it waits."""
    measuring = [
        executor
        for executor in store.measuring(connection, root_key)
        if executor != renewal[0] and writes_for(connection, executor, owner, root_key)
    ]
    able = measuring if kind == records.SUBSCRIPTION else store.taking(connection, measuring, features.PROGRAM_RENEWAL)
    if renewal[3] is None:
        return able
    reopened = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.renewal_handover WHERE device_id = %s AND subscription_id = %s"
        " AND base_version = %s AND generation = %s AND reopened_at IS NOT NULL)",
        renewal,
    ).fetchone()
    if not cast(tuple[bool], reopened)[0]:
        return able
    if not measuring and features.RENEWAL_FRESHNESS in features.asking(connection, renewal[0], named):
        return []
    return store.taking(connection, able, features.RENEWAL_FRESHNESS) or None


def _verify(sender_key: bytes, item: Mapping[str, Any], generation: str | None, **names: Any) -> None:
    """The sender's signatures of one item for the renewal `names` tells (`crypto.renewal_fields`): of the sealed
    renewal and of the generation, where it names one."""
    try:
        fields = crypto.renewal_fields(**names)
        crypto.verify_renewal(sender_key, fields, sealed=item["sealed"], sig=item["sig"])
        if generation is not None:
            crypto.verify_generation(sender_key, fields, generation, sealed=item["sealed"], sig=item["generation_sig"])
    except CryptoError as error:
        raise HubError(error.code) from None


def _name_kind(
    connection: Connection,
    renewal: tuple[UUID, UUID, int, str | None],
    there: Sequence[tuple[UUID, int]],
    kind: str | None,
) -> int:
    """Give `kind` to the copies of `renewal` (sender, record, replaced version, generation) that were stored before
    without one, of the executors and certifications `there`; how many got it. The hand-over holds the lock of the
    triggers by now, for which a confirmation waits with its rows: a copy it holds is left out, never waited for."""
    if not there or kind is None:
        return 0
    own = _LOCKED.format(
        rows="generation IS NOT DISTINCT FROM %s AND kind IS NULL"
        " AND (executor_id, executor_seq) IN (SELECT * FROM unnest(%s::uuid[], %s::bigint[]))",
        free=" SKIP LOCKED",
    )
    return connection.execute(
        own + "UPDATE hub.renewal_handover h SET kind = %s FROM own WHERE h.id = own.id",
        (*renewal, [recipient for recipient, _seq in there], [seq for _recipient, seq in there], kind),
    ).rowcount


def may_hand_over(connection: Connection, device: UUID, owner: UUID, root_key: bytes) -> bool:
    """The device may hand renewals of the owner's subscriptions over: an active platform device that may read the
    owner's records."""
    return store.is_platform_device(connection, device) and holds(connection, device, owner, root_key)


def hand_over(
    connection: Connection,
    *,
    device: UUID,
    root_key: bytes,
    subscription: UUID,
    owner: UUID,
    base_version: int,
    generation: str | None = None,
    items: Sequence[Mapping[str, Any]],
    now: datetime,
    named: frozenset[str] | None = None,
) -> dict[str, bool | str | None]:
    """`POST /v1/device/renewal-handovers` (module docstring)."""
    if any((item.get("generation_sig") is None) != (generation is None) for item in items):
        raise HubError("params_invalid", detail={"pointers": ["/generation"]})
    if not may_hand_over(connection, device, owner, root_key):
        raise HubError("forbidden")
    found = records.load_subscription(connection, subscription)
    if found is None or found.owner.id != owner or found.primary:
        recorder.unchanged()
        return dict(NOT_CENTRAL)
    settled = _told(connection, device, found, base_version, generation)
    if settled["outcome"] in ENDS:
        recorder.unchanged()
        return {"handed": True, **settled}  # no further copy of a renewal that ended
    kind = _kind(connection, device, found, base_version, generation)
    renewal = (device, subscription, base_version, generation)
    recipients = _recipients(connection, owner, kind, root_key, renewal, named=named)
    if not recipients:
        recorder.unchanged()
        return {"handed": recipients is None, **OPEN}
    valid = {recipient: certified_seq(connection, recipient, root_key) for recipient in recipients}
    sender_key = records.device_key(connection, device)
    taken = added = 0
    there: list[tuple[UUID, int]] = []  # the copies stored before, by executor and certification
    for item in sorted(items, key=lambda item: str(item["device"])):  # one order for two requests at once
        recipient = UUID(item["device"])
        seq = valid.get(recipient)
        if seq is None or item["seq"] != seq:
            continue  # another device, or sealed to another certification of this executor than its valid one
        _verify(
            sender_key,
            item,
            generation,
            sender=str(device),
            recipient=str(recipient),
            subscription=str(subscription),
            owner=str(owner),
            base_version=base_version,
        )
        inserted = connection.execute(
            "INSERT INTO hub.renewal_handover (id, device_id, executor_id, executor_seq, subscription_id, owner_id,"
            " base_version, sealed, sig, created_at, kind, generation, generation_sig)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (device_id, subscription_id, base_version, generation, executor_id, executor_seq)"
            " DO NOTHING RETURNING id",
            (
                uuid7(),
                device,
                recipient,
                seq,
                subscription,
                owner,
                base_version,
                b64u_decode(item["sealed"]),
                b64u_decode(item["sig"], 64),
                now,
                kind,
                generation,
                None if generation is None else b64u_decode(item["generation_sig"], 64),
            ),
        ).fetchone()
        taken += 1
        if inserted is None:
            there.append((recipient, seq))
        else:
            added += 1
    if not taken:
        raise HubError("params_invalid")
    added += _name_kind(connection, renewal, there, kind)
    if added:
        _audit(
            connection,
            now,
            device,
            "renewal_handover.put",
            subscription=str(subscription),
            base_version=base_version,
            executors=added,
        )
    else:
        recorder.unchanged()
    return {"handed": True, **_told(connection, device, found, base_version, generation, recipients=valid)}


def _told(
    connection: Connection,
    device: UUID,
    found: records.Identity,
    base_version: int,
    generation: str | None,
    *,
    recipients: Mapping[UUID, int | None] = NOBODY,
) -> dict[str, bool | str | None]:
    """What the sender is told of the end of its renewal (`_settled`): nothing of one without a generation once a record
    of the ID was removed, because it may be the end of another login's (module docstring)."""
    settled = _settled(connection, device, found.id, base_version, generation, recipients=recipients)
    if generation is None and settled["confirmed"] and records.removed(connection, found.owner, found.id):
        return dict(OPEN)
    return settled


def _settled(
    connection: Connection,
    device: UUID,
    subscription: UUID,
    base_version: int,
    generation: str | None,
    *,
    recipients: Mapping[UUID, int | None] = NOBODY,
) -> dict[str, bool | str | None]:
    """How the copies of one hand-over, all of one generation, ended (module docstring): the first outcome that ended
    the renewal, else `refused` once the newest copy of every executor (its highest certification `executor_seq`) is
    refused and each of `recipients`, the executors with the `seq` of their valid certification, has one sealed to
    exactly that, else not confirmed - a copy one executor refused while another is open, or while a newer copy of the
    same executor (sealed to the keys of its new certification) is open or still to come, is no answer for the
    sender, which then keeps its row. The former outcome of a copy opened again is none."""
    rows = connection.execute(
        "SELECT executor_id, executor_seq, CASE WHEN reopened THEN NULL ELSE outcome END FROM hub.renewal_handover"
        " WHERE device_id = %s AND subscription_id = %s AND base_version = %s"
        " AND generation IS NOT DISTINCT FROM %s ORDER BY executor_seq, created_at, id",
        (device, subscription, base_version, generation),
    ).fetchall()
    ended = next((row[2] for row in rows if row[2] not in (None, REFUSED)), None)
    newest = {row[0]: (row[1], row[2]) for row in rows}  # the last row of an executor is its newest copy
    everywhere = newest and all(who in newest and newest[who][0] == seq for who, seq in recipients.items())
    if ended is None and everywhere and all(outcome == REFUSED for _seq, outcome in newest.values()):
        ended = REFUSED
    return {"confirmed": ended is not None, "outcome": ended}


def _audit(connection: Connection, now: datetime, device: UUID, action: str, **detail: str | int) -> None:
    row = AuditRow(
        at=now, actor_kind="device", actor_id=device, device_id=device, action=action, result="ok", detail=detail
    )
    append_audit(connection, row)


def listed(
    connection: Connection, executor: UUID, root_key: bytes, *, named: frozenset[str] | None = None
) -> list[dict[str, object]]:
    """The hand-overs addressed to `executor` and sealed to its valid certification that nobody confirmed, oldest
    first, at most `PAGE` (module docstring): a copy sealed to the keys of an older certification of the same device ID
    does not open there and is not listed, and neither is a copy stored with another kind than `records.SUBSCRIPTION`,
    or with none, while the asking runner has no `features.PROGRAM_RENEWAL` (it went back to an older release), nor one
    that was ever opened again while it has no `features.RENEWAL_FRESHNESS` (`named`, `features.asking`)."""
    abilities = features.asking(connection, executor, named)
    seq = certified_seq(connection, executor, root_key)
    rows = connection.execute(
        "SELECT h.id, h.device_id, h.subscription_id, h.owner_id, h.base_version, h.sealed, h.sig,"
        " h.generation, h.generation_sig"
        " FROM hub.renewal_handover h"
        f" WHERE h.executor_id = %s AND h.executor_seq = %s AND {_OPEN}"
        " AND (h.kind = %s OR %s) AND (h.reopened_at IS NULL OR %s)"
        " ORDER BY h.created_at, h.id LIMIT %s",
        (
            executor,
            seq,
            records.SUBSCRIPTION,
            features.PROGRAM_RENEWAL in abilities,
            features.RENEWAL_FRESHNESS in abilities,
            PAGE,
        ),
    ).fetchall()
    return [
        {
            "handover_id": str(row[0]),
            "device_id": str(row[1]),
            "subscription_id": str(row[2]),
            "owner_id": str(row[3]),
            "base_version": int(row[4]),
            "sealed": b64u_encode(bytes(row[5])),
            "sig": b64u_encode(bytes(row[6])),
            **({} if row[7] is None else {"generation": row[7], "generation_sig": b64u_encode(bytes(row[8]))}),
        }
        for row in rows
    ]


def confirm(
    connection: Connection, *, executor: UUID, root_key: bytes, handover: UUID, outcome: str, now: datetime
) -> UUID:
    """`POST /v1/device/renewal-handovers/confirm` (module docstring): the device that handed the renewal over;
    `404 not_found` for a copy the confirming executor does not hold: one addressed to another device, or one sealed to
    an older certification of this device ID (its keys of then)."""
    row = connection.execute(
        "SELECT device_id, subscription_id, base_version, generation FROM hub.renewal_handover"
        " WHERE id = %s AND executor_id = %s AND executor_seq = %s",
        (handover, executor, certified_seq(connection, executor, root_key)),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    sender, subscription, base_version, generation = cast(tuple[UUID, UUID, int, str | None], row)
    if outcome == REFUSED:
        # a refusal closes only the executor's own copy: another executor's copy may still open (module docstring)
        changed = connection.execute(
            "UPDATE hub.renewal_handover SET confirmed_at = %s, confirmed_by = %s, outcome = %s,"
            f" confirmed_generation = %s, reopened = false WHERE id = %s AND {_OPEN}",
            (now, executor, outcome, generation, handover),
        ).rowcount
    else:
        connection.execute(_SETTLING, (f"renewal_handover:{sender}:{subscription}:{base_version}",))
        changed = connection.execute(
            _LOCKED.format(rows=f"generation IS NOT DISTINCT FROM %s AND {_OPEN} AND {_SAME_LOGIN}", free="")
            + "UPDATE hub.renewal_handover h SET confirmed_at = %s, confirmed_by = %s, outcome = %s,"
            " confirmed_generation = %s, reopened = false FROM own WHERE h.id = own.id",
            (
                *(sender, subscription, base_version, generation, handover, str(subscription)),
                *(now, executor, outcome, generation),
            ),
        ).rowcount
    if changed:
        _audit(
            connection,
            now,
            executor,
            "renewal_handover.confirm",
            subscription=str(subscription),
            base_version=base_version,
            sender=str(sender),
            outcome=outcome,
        )
    else:
        recorder.unchanged()
    return sender
