"""The guest's own link to the hub (ML-06 of docs/platform/runner-host-inventory.md, first part; ADR-2020 D-2020-7 and
D-2020-9; contracts/changes/ML-06.md; migration `20261223113814_guest_link`).

The guest of a work VM speaks to the hub itself instead of being asked by its device through `limactl shell`:

1. **Link.** The device that started a work VM asks for its link (`issue`, `POST /v1/device/guest-links`). The hub
   draws a single-use enrollment code of 32 random bytes, keeps only its SHA-256 (`enroll_hash`) and answers the code
   once, with the hub's address and the time the code ends (`ENROLL_TTL` after the link was made). The device hands
   the code to the VM once and keeps nothing of it; under the launcher the code is part of the VM's boot data
   (D-2020-9, ML-09). A device makes at most `LINKS_MAX` links in `RECENT`, counted by when they were made, whether
   their guests report or not (`rate_limited` beyond), so no device can grow the table faster than it starts VMs.
2. **Enrollment.** The VM creates its own Ed25519 key at its first sign-in and never lets it leave the VM. It signs in
   once with the code and its public key (`enroll`, `POST /v1/guest/enroll`), proving that it holds the key with a
   signature over `enroll_text`. The code signs in only once and only before it ends; a wrong, used or ended code is
   `404 not_found`, so the answer tells nobody which of the three it was. The answer names the link and how often the
   guest reports (`REPORT_S`, the hub's figure, E-76).
3. **Health.** The guest reports every `REPORT_S` seconds (`health`, `POST /v1/guest/health`): whether its job helper
   answers, how many of its jobs run and its uptime, signed with its key over `health_text` and numbered by `seq`.
   The hub takes a report only with a valid signature (`signature_invalid`), a time within `TIME_WINDOW` of its own
   (`time_skew`) and a `seq` above the last one (`nonce_replayed`), so a report is never taken twice; an unknown or not
   yet enrolled link is `key_unknown`.
4. **State.** The device reads the state of its recent links (`states`, `GET /v1/device/guest-links`): `live` when the
   guest was heard within `LIVE` and its job helper answered, else `pending` (no report yet, within `LIVE` of the
   link or of its enrollment) or `silent`. The hub decides the state (E-76); the device takes `live` as the VM's
   answer between its own asks of the VM every `manager.LIVE_ASK_SECONDS` and asks every other VM itself as before, so
   a link that fails never hides a VM that does not answer. Per work VM the answer names one link: its newest enrolled
   one, else its newest one, so a code a restarted device asked for again and that is never used (a VM that holds a
   link signs in no more) never hides the VM's live link; `enrolled` tells the device that the VM holds a link, and it
   asks for no new one then.

Each request is one short transaction of at most three statements, each one probe of an index (the primary key,
`guest_link_enroll`, `guest_link_made` or `guest_link_seen`); no statement waits for the global audit lock, and the
write log's rows of the three `POST` routes take the way of `agent_hub.audit.readwait.GUEST_LINK_ROUTES`. The hub
stores no content of a VM (rule E-67): no log, no command, no output, only the figures of the report. No row is ever
deleted (E-66).
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import b64u_decode, b64u_encode, format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_verify
from agent_hub.errors import HubError

from .models import EnrollRequest, HealthRequest, LinkRequest

Connection = psycopg.Connection[Any]

ENROLL_TTL = timedelta(minutes=10)
"""How long an enrollment code signs in after its link was made: minutes, enough for a VM that boots slowly
(D-2020-9)."""
REPORT_S = 30
"""How often the guest reports, in seconds: the period of the device's health poll it replaces (HOT-45)."""
LIVE = timedelta(seconds=2 * REPORT_S + 15)
"""A guest heard within this is `live`: one missed report and a margin for the network."""
RECENT = timedelta(minutes=10)
"""The links `states` answers: those made or heard within this; an older one is no VM's answer any more."""
LINKS_MAX = 128
"""Links `states` answers and a device makes within `RECENT` at most: more than the work VMs of the largest class
table (E-84) start in that time."""
TIME_WINDOW = timedelta(seconds=120)
"""How far a report's `sent_at` may be from the hub's time: the window of the signature gate (03-api.md section 1)."""
CODE_BYTES = 32
ENROLL_CONTEXT = "agent-guest-enroll/v1"
HEALTH_CONTEXT = "agent-guest-health/v1"

_INSERT = (
    "INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, created_at, seen_at)"
    " VALUES (%(id)s, %(device)s, %(kind)s, %(vm)s, %(hash)s, %(expires)s, %(now)s, %(now)s)"
)
_RECENT_COUNT = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.guest_link WHERE device_id = %s AND created_at > %s LIMIT %s)"
    " AS recent"
)
_ENROLL = (
    "UPDATE hub.guest_link SET public_key = %(key)s, enrolled_at = %(now)s, seen_at = %(now)s"
    " WHERE enroll_hash = %(hash)s AND enrolled_at IS NULL AND enroll_expires_at > %(now)s RETURNING id"
)
_KEY = "SELECT public_key FROM hub.guest_link WHERE id = %s"
_HEALTH = (
    "UPDATE hub.guest_link SET seq = %(seq)s, heard_at = %(now)s, seen_at = %(now)s, uptime_s = %(uptime)s,"
    " jobs_running = %(jobs)s, helper_ok = %(helper)s WHERE id = %(id)s AND public_key IS NOT NULL AND seq < %(seq)s"
    " RETURNING id"
)
_STATES = (
    "SELECT id, vm_id, created_at, enrolled_at, heard_at, helper_ok FROM hub.guest_link"
    " WHERE device_id = %s AND seen_at > %s ORDER BY seen_at DESC, id DESC LIMIT %s"
)


def enroll_text(code: str, public_key: str) -> bytes:
    """What the guest signs to prove that it holds the key it enrolls: the context, the code and the key, each on a
    line of its own, as sent (b64u)."""
    return f"{ENROLL_CONTEXT}\n{code}\n{public_key}".encode("ascii")


def health_text(body: HealthRequest) -> bytes:
    """What the guest signs for a report: the context and every field of the report but the signature, each on a line
    of its own, in the order of the contract (`helper_ok` as `true` or `false`)."""
    helper = "true" if body.helper_ok else "false"
    lines = (HEALTH_CONTEXT, body.link, str(body.seq), body.sent_at, str(body.uptime_s), helper, str(body.jobs_running))
    return "\n".join(lines).encode("ascii")


def _verified(public_key: bytes, signature: str, text: bytes) -> bool:
    """Whether `signature` (b64u) is the Ed25519 signature of `text` by `public_key` (`crypto.keys.ed25519_verify`:
    small-order keys and non-canonical signatures refused)."""
    try:
        ed25519_verify(public_key, b64u_decode(signature, 64), text)
    except CryptoError:  # every refusal of the check is the same answer, `signature_invalid`
        return False
    return True


def issue(connection: Connection, device: UUID, body: LinkRequest, *, now: datetime, hub: str) -> dict[str, Any]:
    """A new link of the device's work VM with its single-use code (module docstring, point 1)."""
    found = connection.execute(_RECENT_COUNT, (device, now - RECENT, LINKS_MAX)).fetchone()
    if found is not None and int(found[0]) >= LINKS_MAX:
        raise HubError("rate_limited", headers={"Retry-After": str(int(RECENT.total_seconds()))})
    code = secrets.token_bytes(CODE_BYTES)
    link, expires = uuid7(), now + ENROLL_TTL
    connection.execute(
        _INSERT,
        {
            "id": UUID(link),
            "device": device,
            "kind": body.vm_kind,
            "vm": body.vm_id,
            "hash": hashlib.sha256(code).digest(),
            "expires": expires,
            "now": now,
        },
    )
    return {"link": link, "code": b64u_encode(code), "expires_at": format_time(expires), "hub": hub}


def enroll(connection: Connection, body: EnrollRequest, *, now: datetime) -> dict[str, Any]:
    """The guest's one sign-in with its code and its own key (module docstring, point 2)."""
    public_key = b64u_decode(body.public_key, 32)
    if not _verified(public_key, body.proof, enroll_text(body.code, body.public_key)):
        raise HubError("signature_invalid")
    code_hash = hashlib.sha256(b64u_decode(body.code, CODE_BYTES)).digest()
    row = connection.execute(_ENROLL, {"key": public_key, "now": now, "hash": code_hash}).fetchone()
    if row is None:
        raise HubError("not_found")
    return {"link": str(row[0]), "report_s": REPORT_S}


def health(connection: Connection, body: HealthRequest, *, now: datetime) -> dict[str, Any]:
    """The guest's signed health report (module docstring, point 3)."""
    link = UUID(body.link)
    row = connection.execute(_KEY, (link,)).fetchone()
    if row is None or row[0] is None:
        raise HubError("key_unknown")
    if not _verified(bytes(row[0]), body.sig, health_text(body)):
        raise HubError("signature_invalid")
    if abs(parse_time(body.sent_at) - now) > TIME_WINDOW:
        raise HubError("time_skew")
    taken = connection.execute(
        _HEALTH,
        {
            "seq": body.seq,
            "now": now,
            "uptime": body.uptime_s,
            "jobs": body.jobs_running,
            "helper": body.helper_ok,
            "id": link,
        },
    ).fetchone()
    if taken is None:
        raise HubError("nonce_replayed")
    return {"report_s": REPORT_S}


@dataclass(frozen=True)
class LinkState:
    """One link as `states` reads it."""

    link: UUID
    vm_id: str
    created_at: datetime
    enrolled_at: datetime | None
    heard_at: datetime | None
    helper_ok: bool | None

    @property
    def rank(self) -> tuple[bool, datetime]:
        """The order of the links of one VM in `states`: an enrolled one before any other, then the newest."""
        return (self.enrolled_at is not None, self.created_at)

    def state(self, now: datetime) -> str:
        """`live`, `pending` or `silent` (module docstring, point 4)."""
        if self.heard_at is not None and now - self.heard_at <= LIVE and self.helper_ok:
            return "live"
        since = self.enrolled_at or self.created_at
        if self.heard_at is None and now - since <= LIVE:
            return "pending"
        return "silent"


def states(connection: Connection, device: UUID, *, now: datetime) -> dict[str, Any]:
    """The device's links made or heard within `RECENT`, newest first, one per work VM: its newest enrolled link, else
    its newest link (module docstring, point 4)."""
    rows = connection.execute(_STATES, (device, now - RECENT, LINKS_MAX)).fetchall()
    newest: dict[str, LinkState] = {}
    for row in rows:
        found = LinkState(*row)
        kept = newest.get(found.vm_id)
        if kept is None or found.rank > kept.rank:
            newest[found.vm_id] = found
    links = sorted(newest.values(), key=lambda item: (item.created_at, item.link), reverse=True)
    return {
        "links": [
            {
                "vm_id": item.vm_id,
                "link": str(item.link),
                "state": item.state(now),
                "enrolled": item.enrolled_at is not None,
            }
            for item in links
        ],
        "report_s": REPORT_S,
    }
