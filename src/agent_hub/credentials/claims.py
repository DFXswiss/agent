"""The one device that may ask the provider for a renewal of a subscription login now (ADR-092 section 2).

The provider replaces the refresh token with every renewal: of two devices that send the same one, the second is refused
or ends the login. The device the hub elects for an owner (`agent_hub.usage.polling`) renews, but the election can move
while its request is under way, or between its reading and its renewal. So the device claims the renewal right before it
asks the provider (`POST /v1/device/renewal-claims`), one rule for every subscription of either agent program:

- only the elected device gets a claim, and only on the stored version it is about to renew. A device asks the provider
  only within a minute of its claim (`agent_runner.quota.claims`), and the same device may claim again: after a crash or
  a lost answer nobody else can hold the new login;
- **the version of a claim is the login it is for.** A write that keeps the login takes the claims along (`carry`): the
  rotation of a credential key, an edit whose client says that the login stayed (`same_login`), and what a device wrote
  without a request (a re-seal, a renewal, the mark of a refused one) for the claims of the other devices. Every other
  write leaves the claims behind, so they end by themselves: a login or a logout of a person, a login on a device -
  also one the platform made itself, which has no request and names the account's address -, a new owner, and an edit of
  an older client, of which the hub cannot tell whether the login stayed. The first
  write of the claiming device leaves its own claim behind as well. **A stored renewal ends the older claims of other
  devices**: the device says that the provider gave it the new login (`renewed`), for the refresh token those devices
  sent before it - within a minute of their claims -, so none of them got one. The hub cannot tell it from the write
  alone: the mark of a refused renewal looks the same, and there an older claimant may hold the only valid login;
- the device of a claim that did not end may write its renewal after the election moved, until `FINISH` (`may_finish`,
  read by `renewal.may_renew`). The routes ask for the device's right on the owner before, at every write;
- no other device gets a claim on the record while one is younger than `CLAIM_S`, whatever became of it, nor while one
  that did not end is younger than `UNANSWERED`: its device may hold a renewal it could not write yet, and the refresh
  token is not sent a second time meanwhile. A device whose request ended without a new login says so (`give_back`), and
  the next one may ask at once. **A return ends exactly the claim it names**: every claim has an identifier of its own
  (`take`), which `carry` leaves as it is and the device's next claim replaces, so a delayed return never ends a newer
  claim of the same device, whose request may be under way. The identifier carries the time of its claim, and a return
  counts only while the row still has that time: a hub set back to a release from before the identifiers grants the
  next claim with a new time and leaves the former identifier in the row, which names no claim from then on. A runner
  from before names none, and its return ends the claim it holds. After `UNANSWERED` the elected device takes over, so
  a device that never comes back leaves no login dead; a person can log in at any time;
- **nobody gets a claim on a record while a renewal of it that was opened again waits** (`reopened_waits`,
  `agent_hub.central.renewals`): that renewal may hold the only copy of the refresh token the provider takes. With the
  replaced one the claimant would be refused and mark the record, after which the waiting renewal ends as superseded.
  The central executor that carries the renewal out writes it without a claim, and its confirmation ends the wait. The
  wait counts for `FINISH` from the moment the renewal was opened again: after that time the hub gives up every other
  renewal that was not written as well, and no record is blocked for ever. A shorter one, as `UNANSWERED`, ends while
  such a renewal still waits for an executor that compares. A refused claim is a passing failure for the runner: it asks
  the provider for nothing and marks nothing, so a refresh token that is valid stays so, and it is renewed as soon as
  the wait ends. **Only a copy somebody can still open holds**: one sealed to the valid certification of its executor,
  or one whose sender may still hand the renewal over for the new certification, because it kept its own row. The hub
  sees that row only by what comes of it. A copy stored after the renewal was opened again shows that the sender had
  it then; any other one counts for `UNANSWERED`, the time a renewal only a device holds is waited for, from the last
  moment that gave the sender a reason to send a new copy: the reopening, an entry of the platform log on the executor
  after the copy's certification, or a central certificate of it. A newer copy for the same executor takes the place of
  the older one, and a sender that may not hand the owner's renewals over any more holds nothing.
  **A record that proves its login since is not held back**: its stored version was written by a device
  after a claim of its own, or a claim on it was given since, or a device stored a login it made there (`logged_in`).
  Such a claim on the stored version was given after the reopening, after the copy was stored and after this rule began
  (`RULE`): the hub of before gave one whatever waited, which tells nothing of the refresh token its device sent. A
  renewal handed over before the record was created is one of a login that was removed, and holds nothing back either.

A claim holds back devices, and of a person only the move of the record to another owner: a renewal its device could
still write would be lost with the move, and with it the one refresh token the provider still takes (`outstanding`,
`agent_hub.subscriptions.orgowned.put_item`). The claim of a device that may not write for the owner any more -
removed, or without the owner's credential key - holds nothing up: the hub would refuse its renewal in any case. A
renewal opened again that waits holds the move up by the condition that holds the claims back (`reopened_waits`). A
login, a logout and every edit are stored at once, also the use that takes the mark of a primary record
(`agent_hub.subscriptions.routes._released`). A renewal that waited on the device follows that record by its ID
(`agent_runner.quota.renewal`, step 8).

The caller holds the owner's lock (`records.lock_owner`), which every write of a record takes as well: of two claims,
or of a claim and a write, one is decided after the other.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7

CLAIM_S = 900
"""How long a claim keeps the other devices from the renewal whatever became of it: longer than a request to the
provider and the first tries of its write, shorter than the time a login is renewed before it expires."""
UNANSWERED = timedelta(days=1)
"""How long a claim that did not end keeps the other devices from the renewal: its device may hold the new login."""
FINISH = timedelta(days=7)
"""How long the device of a claim may write the renewal it made with it."""

_OTHER = (
    "SELECT 1 FROM hub.renewal_claim WHERE credential_id = %s AND device_id <> %s"
    " AND (claimed_at > %s OR (version = %s AND claimed_at > %s)) LIMIT 1"
)
_CLAIM = (
    "INSERT INTO hub.renewal_claim (credential_id, device_id, version, claimed_at, claim_id)"
    " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (credential_id, device_id) DO UPDATE SET version = EXCLUDED.version,"
    " claimed_at = EXCLUDED.claimed_at, claim_id = EXCLUDED.claim_id"
)
_GIVE_BACK = (
    "UPDATE hub.renewal_claim r SET claimed_at = 'epoch' FROM hub.credential c WHERE c.id = r.credential_id"
    " AND c.owner_id = %(owner)s AND r.credential_id = %(record)s AND r.device_id = %(device)s"
    " AND (%(claim)s::uuid IS NULL OR (r.claim_id = %(claim)s::uuid"
    " AND floor(extract(epoch FROM r.claimed_at) * 1000) = %(at)s::bigint))"
)
_CARRY = (
    "UPDATE hub.renewal_claim r SET version = c.version FROM hub.credential c WHERE c.id = r.credential_id"
    " AND c.id = ANY(%(records)s::uuid[]) AND r.version = c.version - 1"
    " AND r.device_id IS DISTINCT FROM %(writer)s::uuid"
    " AND NOT (%(renewed)s AND EXISTS (SELECT 1 FROM hub.renewal_claim w WHERE w.credential_id = r.credential_id"
    " AND w.device_id = %(writer)s::uuid AND w.version = r.version AND w.claimed_at > r.claimed_at))"
)
_FINISH = (
    "SELECT 1 FROM hub.renewal_claim WHERE credential_id = %s AND device_id = %s AND version = %s AND claimed_at > %s"
)
_OUTSTANDING = "SELECT device_id FROM hub.renewal_claim WHERE credential_id = %s AND version = %s AND claimed_at > %s"
RULE = 20261229133000
"""The migration `renewal_reopened_at`: with its hub code the hold on claims began (`hub.schema_version` tells when)."""
_REOPENED = (
    "SELECT DISTINCT h.device_id, COALESCE(e.state = 'active' AND e.certified_seq = h.executor_seq, false)"
    " FROM hub.renewal_handover h JOIN hub.credential c ON c.id = h.subscription_id"
    " LEFT JOIN hub.device e ON e.id = h.executor_id"
    " WHERE h.subscription_id = %(record)s AND h.reopened AND h.reopened_at > %(finish)s"
    " AND h.created_at >= c.created_at"
    " AND NOT EXISTS (SELECT 1 FROM hub.renewal_claim r WHERE r.credential_id = c.id"
    " AND ((r.version = c.version - 1 AND r.version >= h.base_version AND r.claimed_at > 'epoch'"
    " AND r.device_id::text = c.header_text::jsonb ->> 'author')"
    " OR (r.version = c.version AND ('x' || left(replace(r.claim_id::text, '-', ''), 12))::bit(48)::bigint"
    " > extract(epoch FROM greatest(h.reopened_at, h.created_at,"
    " (SELECT v.applied_at FROM hub.schema_version v WHERE v.version = %(rule)s))) * 1000)))"
    " AND ((e.state = 'active' AND e.certified_seq = h.executor_seq) OR (NOT EXISTS (SELECT 1"
    " FROM hub.renewal_handover n WHERE n.device_id = h.device_id AND n.subscription_id = h.subscription_id"
    " AND n.base_version = h.base_version AND n.generation IS NOT DISTINCT FROM h.generation"
    " AND n.executor_id = h.executor_id AND n.executor_seq > h.executor_seq)"
    " AND (h.created_at >= h.reopened_at OR %(unanswered)s < greatest(h.reopened_at,"
    " (SELECT max(p.received_at) FROM hub.platform_entry p"
    " WHERE p.subject_id = h.executor_id AND p.seq > h.executor_seq),"
    " (SELECT max(k.created_at) FROM hub.central_certificate k WHERE k.device_id = h.executor_id)))))"
)
"""The senders of the copies opened again that wait for the record as it is stored now, and whether their executor can
open them (module docstring). Two exceptions prove the login: the device that claimed the replaced version wrote the
stored one, or a claim on the stored version was granted since (the milliseconds of a `claim_id`, which also a return
leaves in the row)."""
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_BELOW_THE_TIME = 80
"""The bits of a UUIDv7 below its 48 bits of milliseconds."""


def _always(_sender: UUID) -> bool:
    return True


def take(
    connection: Any,
    *,
    record: UUID,
    device: UUID,
    version: int,
    now: datetime,
    may_hand_over: Callable[[UUID], bool] = _always,
) -> UUID | None:
    """The device claims the renewal of the record at `version`, the stored one: the identifier of this claim, None
    while another device holds a claim on it or a renewal of it that was opened again waits (module docstring).
    `may_hand_over`: `reopened_waits`."""
    held = (record, device, now - timedelta(seconds=CLAIM_S), version, now - UNANSWERED)
    if connection.execute(_OTHER, held).fetchone() is not None:
        return None
    if reopened_waits(connection, record, now=now, may_hand_over=may_hand_over):
        return None
    claim = _identifier(now)
    connection.execute(_CLAIM, (record, device, version, now, claim))
    return claim


def _identifier(now: datetime) -> UUID:
    return UUID(uuid7((now - _EPOCH) // timedelta(milliseconds=1)))  # exact, as `_GIVE_BACK` compares it


def logged_in(connection: Any, record: UUID, device: UUID, *, version: int, now: datetime) -> None:
    """The device stored a login it made as `version`, no renewal: the row says so as a claim on that version that was
    given back, so it holds nobody back and allows no write, and a renewal opened again before is none of this login.
    The device's claim on the replaced version ended with the write."""
    connection.execute(_CLAIM, (record, device, version, _EPOCH, _identifier(now)))


def give_back(connection: Any, *, owner: UUID, record: UUID, device: UUID, claim: UUID | None) -> None:
    """The device's request ended without a new login: its claim `claim` on the record of `owner` keeps nobody from the
    renewal and allows no write. One that is no longer the device's newest changes nothing; None: a runner that names
    none returns the one it holds."""
    at = None if claim is None else claim.int >> _BELOW_THE_TIME
    connection.execute(_GIVE_BACK, {"owner": owner, "record": record, "device": device, "claim": claim, "at": at})


def carry(connection: Any, records: Sequence[UUID], *, writer: UUID | None = None, renewed: bool = False) -> None:
    """The records were just written as their next version with the login they had: the claims on the replaced version
    are claims on the stored one now, but not the one of the device `writer`, which wrote it. With `renewed` it wrote
    the login its own claim brought, so the older claims of the other devices stay behind as well (module docstring)."""
    if records:
        connection.execute(_CARRY, {"records": list(records), "writer": writer, "renewed": renewed})


def written(connection: Any, record: UUID, device: UUID, *, login: int | None, renewed: bool, now: datetime) -> None:
    """What the write of a stored further record by `device` does to the claims on it: `login`, the version it stored a
    login it made as (`logged_in`), or None for a write that keeps the login (`carry`)."""
    if login is None:
        carry(connection, [record], writer=device, renewed=renewed)
    else:
        logged_in(connection, record, device, version=login, now=now)


def may_finish(connection: Any, record: UUID, device: UUID, *, version: int, now: datetime) -> bool:
    """The device claimed a renewal of the login the record holds at `version`, the stored one, and may still write
    it."""
    return connection.execute(_FINISH, (record, device, version, now - FINISH)).fetchone() is not None


def reopened_waits(
    connection: Any, record: UUID, *, now: datetime, may_hand_over: Callable[[UUID], bool] = _always
) -> bool:
    """A renewal of the record that was opened again waits for its central executor, since less than `FINISH`, a copy of
    it can be opened or may still come, and nothing proves that the record holds a later login (module docstring): the
    one condition of the claims and of the move of the record. `may_hand_over`: the sender may hand a renewal of the
    owner over now (`agent_hub.central.renewals.may_hand_over`); without it every sender counts as one that may."""
    values = {"record": record, "finish": now - FINISH, "unanswered": now - UNANSWERED, "rule": RULE}
    waiting = connection.execute(_REOPENED, values).fetchall()
    return any(opens or may_hand_over(UUID(str(sender))) for sender, opens in waiting)


def outstanding(
    connection: Any, record: UUID, *, version: int, now: datetime, may_write: Callable[[UUID], bool]
) -> bool:
    """A device may still write a renewal of the login the record holds at `version`, the stored one (`may_finish` of
    any device): it asks the provider now, or holds new tokens it could not write yet. `may_write`: the device may write
    the owner's records now, which the routes ask for before `may_finish` as well."""
    held = connection.execute(_OUTSTANDING, (record, version, now - FINISH)).fetchall()
    return any(may_write(UUID(str(device))) for (device,) in held)
