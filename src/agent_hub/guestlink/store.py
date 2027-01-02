"""The guest's own link to the hub (ML-06 of docs/platform/runner-host-inventory.md, first part; ADR-2020 D-2020-7 and
D-2020-9; contracts/changes/ML-06.md; migrations `20261223113814_guest_link` and
`20261223194408_guest_link_vm_indexes`).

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
   guest reports (`REPORT_S`, the hub's figure, E-76). Two sign-ins of one VM with different codes, and a sign-in and
   the VM's end, change the VM's rows one after the other under the VM's link lock (`_VM_LOCK`), never waited for: the
   one that finds it held is `429` with `Retry-After: 1`, and the guest asks again after it. Each writer reads the
   hub's clock only once it holds that lock, so a sign-in that waited never takes a code with a time from before an
   end or a supersession that came after the code had ended.
3. **Health.** The guest reports every `REPORT_S` seconds (`health`, `POST /v1/guest/health`): whether its job helper
   answers, how many of its jobs run and its uptime, signed with its key over `health_text` and numbered by `seq`.
   The hub takes a report only with a valid signature (`signature_invalid`), a time within the signature gate's
   window of its own (`agent_hub.auth.gate.TIME_WINDOW_SECONDS`, `time_skew`) and a `seq` above the last one
   (`nonce_replayed`), so a report is never taken twice; an unknown or not yet enrolled link is `key_unknown`. It
   writes under the VM's link lock as well (`429` with `Retry-After: 1` while another request holds it), so a report
   never races the end or the supersession of its link and is told `key_revoked` when its link ended meanwhile.
4. **State.** The device reads the state of its recent links (`states`, `GET /v1/device/guest-links`): `live` when the
   guest was heard within `LIVE` and its job helper answered, else `pending` (no report yet, within `LIVE` of the
   link or of its enrollment) or `silent`. The hub decides the state (E-76), and the answer names how long after the
   VM last answered the device's own ask the device may take `live` as the VM's answer (`OWN_ASK_MAX_S`); after it the
   device asks the VM itself again, and it asks every other VM itself as before, so a link that fails never hides a VM
   that does not answer. Per work VM the answer names one link: its newest enrolled
   one, else its newest one, so a code a device asked for and that is never used never hides the VM's live link;
   `enrolled` tells the device that the VM holds a link, and it asks for no new one then. A VM it names no enrolled
   link of gets a new code, also one whose guest keeps a link that ended or has not reported within `RECENT`; its
   sign-in ends that old link (`_SUPERSEDE`).
5. **End.** A link ends with its VM (D-2020-9): the device that deletes a work VM ends its live links (`end`,
   `POST /v1/device/guest-links/end`), a link that signs in ends every other live link of its VM (`_SUPERSEDE`), and a
   link older than `LINK_AGE_MAX` counts as ended. So does every link of a device that was retired (`_RETIRED`,
   ADR-5845), from the retirement's commit on and without a write to the link: its guest's report is refused and its
   code signs in no more. A report of an ended link is `401 key_revoked` and refreshes nothing;
   `states` names it no more. The row stays (E-66).

**Session VMs** (ML-06, second part, migration `20261226120245_guest_link_session`): the same link, enrollment, report
and end exist for a session VM (`vm_kind` `session`, ID `vm-<8 hex>`), whose guest's control process holds the key.
The hub links a session VM only for the device its own `hub.vm` row places it on (`_SESSION_VM`, `not_found` with
`Retry-After: UNPLACED_AFTER_S` otherwise, for that VM alone), because from the next slices on a link speaks for the
sessions the hub places on that VM; the bound of `LINKS_MAX` links in `RECENT` and the answer of `states` hold per
kind, and `states` answers the kind the device asks for (`work` unless it asks for `session`), so a device of today
never reads a session VM's link.

Each request is one short transaction of at most four statements, each a lock taken with `try` or one bounded probe of
an index (the primary key, `guest_link_enroll`, `guest_link_made`, `guest_link_seen`, `guest_link_vm_enrolled` or
`guest_link_vm_pending`, `_LIVE_OF_VM`); every writer of a VM's rows holds the VM's link lock, so no statement waits for
a row lock, and none waits for the global audit lock, and the write log's rows of the four `POST` routes take the way of
`agent_hub.audit.readwait.GUEST_LINK_ROUTES`. The hub stores no content of a VM (rule E-67): no log, no command, no
output, only the figures of the report. No row is ever deleted (E-66).
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.auth.gate import TIME_WINDOW_SECONDS
from agent_hub.clock import Clock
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
LINK_AGE_MAX = timedelta(days=7)
"""The longest life of a link: a link made longer ago counts as ended (a report is refused, `states` names it no more),
whether or not its VM still runs. A backstop of the end the device reports (`end`), never the rule: no existing rule
bounds the life of a task's work VM below its task's, so a VM older than this only loses its link and is asked by its
device itself as before (13-work-vm.md section 7) - the bound costs no VM its health, and it bounds how long a key that
was copied out of a VM whose end the hub never learned can report."""
OWN_ASK_MAX_S = 600
"""How long after a work VM last answered its device's own ask the device may take the hub's `live` as the VM's answer,
in seconds; after it the device asks the VM itself again (13-work-vm.md section 7). The hub names it in every answer of
`states` (`own_ask_max_s`, E-76: the hub decides, the device applies it), so a guest that reports while its VM hangs, or
a copied key, keeps a hung VM out of the alarm for at most this plus the alarm's delay."""
UNPLACED_AFTER_S = REPORT_S
"""When a device may ask again for the link of a session VM the hub does not place on it yet, in seconds: the
`Retry-After` of that `404` (Review 2 of #2885). The VM's `hub.vm` row comes through the device's outbox within seconds
of its start, so one report period later the hub knows it; the device holds that VM's codes alone for it (E-76: the hub
decides when and for which VM, the device applies it)."""
CODE_BYTES = 32
ENROLL_CONTEXT = "agent-guest-enroll/v1"
HEALTH_CONTEXT = "agent-guest-health/v1"

_INSERT = (
    "INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, created_at, seen_at)"
    " VALUES (%(id)s, %(device)s, %(kind)s, %(vm)s, %(hash)s, %(expires)s, %(now)s, %(now)s)"
)
_LOCK = "SELECT pg_try_advisory_xact_lock(hashtextextended('guest_link:' || %s::text, 0))"
"""The device's issuance lock, taken with `try`: two links of one device are made one after the other, so the count and
the insert of `issue` hold together; a request that finds it held is answered `429` at once and never waits."""
_RECENT_COUNT = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.guest_link WHERE device_id = %s AND vm_kind = %s AND created_at > %s"
    " LIMIT %s) AS recent"
)
"""The device's links of one kind made within `RECENT`, by `guest_link_made`: the probe reads the device's rows of both
kinds made then, at most `LINKS_MAX` of each, since each kind is bounded by this count."""
_SESSION_VM = "SELECT 1 FROM hub.vm WHERE id = %s AND device_id = %s AND state <> 'deleted'"
"""A session VM the hub places on the device (primary key of `hub.vm`)."""
_RETIRED = "EXISTS (SELECT 1 FROM hub.device d WHERE d.id = guest_link.device_id AND d.retired_at IS NOT NULL)"
"""Whether the link's device was retired (primary key of `hub.device`): its links count as ended (module docstring,
point 5)."""
_CODE = f"SELECT device_id, vm_id FROM hub.guest_link WHERE enroll_hash = %s AND NOT {_RETIRED}"
"""The device and the VM of a code (unique index `guest_link_enroll`), read before the VM's lock is taken; none for a
retired device."""
_VM_LOCK = "SELECT pg_try_advisory_xact_lock(hashtextextended('guest_vm:' || %s::text || ':' || %s, 0))"
"""The VM's link lock, taken with `try` by `enroll`, `end` and `health` before any of them changes a row of the VM:
every writer of the VM's rows holds it, so two of them change its rows one after the other, none waits for a row another
holds (no deadlock), and a report never races the end or the supersession of its link; a request that finds it held is
answered `429` with `Retry-After: 1` at once and never waits."""
_ENROLL = (
    "UPDATE hub.guest_link SET public_key = %(key)s, enrolled_at = %(now)s, seen_at = %(now)s"
    " WHERE enroll_hash = %(hash)s AND enrolled_at IS NULL AND enroll_expires_at > %(now)s AND ended_at IS NULL"
    " RETURNING id, device_id, vm_id"
)
_LIVE_OF_VM = (
    "SELECT id FROM hub.guest_link WHERE device_id = %(device)s AND vm_id = %(vm)s AND ended_at IS NULL"
    " AND enrolled_at IS NOT NULL"
    " UNION ALL SELECT id FROM hub.guest_link WHERE device_id = %(device)s AND vm_id = %(vm)s AND ended_at IS NULL"
    " AND enrolled_at IS NULL AND enroll_expires_at > %(now)s"
)
"""The really live links of one VM, the rows `_SUPERSEDE` and `_END` end (Review 2 of #2235 at 94bde651): its enrolled
link that has not ended (index `guest_link_vm_enrolled`; at most one, as every sign-in ends the others under the VM's
link lock, and an enrolled link older than `LINK_AGE_MAX` that never ended is still that one) and its codes that may
still sign in (index `guest_link_vm_pending`, read from `now` on: at most the `LINKS_MAX` links its device made within
`ENROLL_TTL`, which is not longer than `RECENT`). A code that lapsed unused is never read again, however many lapsed
over the VM's life, and is never written, so it fires no history row."""
_SUPERSEDE = (
    "UPDATE hub.guest_link SET ended_at = %(now)s, end_reason = 'superseded'"
    f" WHERE id IN ({_LIVE_OF_VM}) AND id <> %(id)s"
)
"""A link that signed in ends every other live link of its VM (`_LIVE_OF_VM`)."""
_END = f"UPDATE hub.guest_link SET ended_at = %(now)s, end_reason = 'deleted' WHERE id IN ({_LIVE_OF_VM}) RETURNING id"
"""The device deleted the VM: its live links end (`_LIVE_OF_VM`)."""
_KEY = (
    f"SELECT public_key, ended_at IS NOT NULL OR created_at <= %s OR {_RETIRED}, device_id, vm_id FROM hub.guest_link"
    " WHERE id = %s"
)
"""A report's link by its primary key: its key, whether it ended (or is older than `LINK_AGE_MAX`, or its device was
retired), and its device and VM, whose link lock the report takes before it writes (`health`)."""
_HEALTH = (
    "UPDATE hub.guest_link SET seq = %(seq)s, heard_at = %(now)s, seen_at = %(now)s, uptime_s = %(uptime)s,"
    " jobs_running = %(jobs)s, helper_ok = %(helper)s WHERE id = %(id)s AND public_key IS NOT NULL AND seq < %(seq)s"
    " AND ended_at IS NULL AND created_at > %(oldest)s RETURNING id"
)
_STATES = (
    "SELECT id, vm_id, created_at, enrolled_at, heard_at, helper_ok FROM ("
    " SELECT DISTINCT ON (vm_id) id, vm_id, created_at, enrolled_at, heard_at, helper_ok FROM hub.guest_link"
    " WHERE device_id = %(device)s AND seen_at > %(recent)s AND ended_at IS NULL AND created_at > %(oldest)s"
    " AND vm_kind = %(kind)s"
    " ORDER BY vm_id, enrolled_at IS NOT NULL DESC, created_at DESC, id DESC) AS per_vm"
    " ORDER BY created_at DESC, id DESC LIMIT %(limit)s"
)
"""One link per VM of the kind asked for - its newest live enrolled link, else its newest live link - chosen in the
statement before the limit, over the device's rows of `guest_link_seen` within `RECENT`: at most the `LINKS_MAX` links
of each kind it made then and one reporting link per VM it runs, so the read is bounded by the issuance bound and the
device's VMs."""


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


def issue(connection: Connection, device: UUID, body: LinkRequest, *, clock: Clock, hub: str) -> dict[str, Any]:
    """A new link of the device's work VM or session VM with its single-use code (module docstring, point 1 and
    "Session VMs"); the count and the insert under the device's issuance lock, never waited for (`_LOCK`), at the hub's
    time read under it."""
    if body.vm_kind == "session" and connection.execute(_SESSION_VM, (body.vm_id, device)).fetchone() is None:
        raise HubError("not_found", headers={"Retry-After": str(UNPLACED_AFTER_S)})
    locked = connection.execute(_LOCK, (device,)).fetchone()
    if locked is None or not locked[0]:
        raise HubError("rate_limited", headers={"Retry-After": "1"})
    now = clock()  # under the lock: no time read before it decides anything after it
    found = connection.execute(_RECENT_COUNT, (device, body.vm_kind, now - RECENT, LINKS_MAX)).fetchone()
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


def enroll(connection: Connection, body: EnrollRequest, *, clock: Clock) -> dict[str, Any]:
    """The guest's one sign-in with its code and its own key (module docstring, point 2). The code's end is checked at
    the hub's time read after the VM's link lock is taken (Review 2 of #2336 at 5bf70206): an end or a supersession
    that committed before skipped the code only when that time had passed its end, and the time read here is later,
    so the code is refused as well - never a link after the VM's end, never one that supersedes a newer link."""
    public_key = b64u_decode(body.public_key, 32)
    if not _verified(public_key, body.proof, enroll_text(body.code, body.public_key)):
        raise HubError("signature_invalid")
    code_hash = hashlib.sha256(b64u_decode(body.code, CODE_BYTES)).digest()
    found = connection.execute(_CODE, (code_hash,)).fetchone()
    if found is None:
        raise HubError("not_found")
    _lock_vm(connection, found[0], found[1])
    now = clock()  # under the lock, the time `_LIVE_OF_VM` of the end and the supersession read under it too
    row = connection.execute(_ENROLL, {"key": public_key, "now": now, "hash": code_hash}).fetchone()
    if row is None:
        raise HubError("not_found")
    connection.execute(_SUPERSEDE, {"now": now, "device": row[1], "vm": row[2], "id": row[0]})
    return {"link": str(row[0]), "report_s": REPORT_S}


def _lock_vm(connection: Connection, device: UUID, vm_id: str) -> None:
    """The VM's link lock (`_VM_LOCK`), never waited for: held by another transaction, the request is `429` with
    `Retry-After: 1` (the guest and the device send the request again after it)."""
    locked = connection.execute(_VM_LOCK, (device, vm_id)).fetchone()
    if locked is None or not locked[0]:
        raise HubError("rate_limited", headers={"Retry-After": "1"})


def end(connection: Connection, device: UUID, vm_id: str, *, clock: Clock) -> dict[str, Any]:
    """The device deleted the work VM or session VM `vm_id`: every live link of it ends (`deleted`), so a key copied out
    of the VM reports no more (D-2020-9: the key ends with the VM); the rows stay. Answers how many ended (0 for a VM
    without a live link, also on a repeat). It changes the VM's rows under the VM's link lock (`_lock_vm`), at the
    hub's time read under it."""
    _lock_vm(connection, device, vm_id)
    now = clock()  # under the lock, as `enroll` reads it
    rows = connection.execute(_END, {"now": now, "device": device, "vm": vm_id}).fetchall()
    return {"ended": len(rows)}


def health(connection: Connection, body: HealthRequest, *, clock: Clock) -> dict[str, Any]:
    """The guest's signed health report (module docstring, point 3). The write runs under the VM's link lock
    (`_lock_vm`, never waited for), which every writer of the VM's rows holds (Review 2 of #2235 at 94bde651): a report
    whose VM's lock is held is `429` with `Retry-After: 1`, and a report that writes nothing reads its link again under
    the lock, so a link that ended or was superseded after the first read is `key_revoked`, never `nonce_replayed`. The
    write and the link's age bound take the hub's time read under the lock (Review 2 of #2336 at 5bf70206)."""
    now = clock()  # the checks before the lock: the link's first read and the report's time
    link, oldest = UUID(body.link), now - LINK_AGE_MAX
    row = connection.execute(_KEY, (oldest, link)).fetchone()
    if row is None or row[0] is None:
        raise HubError("key_unknown")
    if not _verified(bytes(row[0]), body.sig, health_text(body)):
        raise HubError("signature_invalid")
    if row[1]:  # ended with its VM, superseded or too old: the key speaks for no VM any more
        raise HubError("key_revoked")
    try:
        sent_at = parse_time(body.sent_at)
    except CryptoError:  # a time of the contract's form that is no date, such as February 31
        sent_at = None
    if sent_at is None:
        raise HubError("request_invalid")
    if abs(sent_at - now) > timedelta(seconds=TIME_WINDOW_SECONDS):
        raise HubError("time_skew")
    _lock_vm(connection, row[2], row[3])
    now = clock()  # under the lock: the write and the age bound never take a time read before it
    oldest = now - LINK_AGE_MAX
    taken = connection.execute(
        _HEALTH,
        {
            "seq": body.seq,
            "now": now,
            "uptime": body.uptime_s,
            "jobs": body.jobs_running,
            "helper": body.helper_ok,
            "id": link,
            "oldest": oldest,
        },
    ).fetchone()
    if taken is None:  # under the lock nothing changes the link any more: ended meanwhile, or a number taken before
        again = connection.execute(_KEY, (oldest, link)).fetchone()
        raise HubError("key_revoked" if again is not None and again[1] else "nonce_replayed")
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

    def state(self, now: datetime) -> str:
        """`live`, `pending` or `silent` (module docstring, point 4)."""
        if self.heard_at is not None and now - self.heard_at <= LIVE and self.helper_ok:
            return "live"
        since = self.enrolled_at or self.created_at
        if self.heard_at is None and now - since <= LIVE:
            return "pending"
        return "silent"


def states(connection: Connection, device: UUID, *, now: datetime, kind: str = "work") -> dict[str, Any]:
    """The device's live links of `kind` made or heard within `RECENT`, newest first, one per VM: its newest enrolled
    link, else its newest link, chosen in the statement (`_STATES`, module docstring, point 4); with how often a guest
    reports (`REPORT_S`) and how long after a VM's own answer the device may take `live` as its answer
    (`OWN_ASK_MAX_S`)."""
    values = {"device": device, "recent": now - RECENT, "oldest": now - LINK_AGE_MAX, "limit": LINKS_MAX, "kind": kind}
    links = [LinkState(*row) for row in connection.execute(_STATES, values).fetchall()]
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
        "own_ask_max_s": OWN_ASK_MAX_S,
    }
