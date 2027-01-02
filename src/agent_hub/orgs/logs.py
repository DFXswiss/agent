"""The hub's own verified view of a membership log and of the platform log (04-crypto.md sections 6.1, 6.2).

The hub stores only entries it verified, but it never trusts its tables blindly: every rights decision that needs the
log (appends, wraps, catch-up) replays the stored log with `agent_hub.log.verify` against the pinned founder key (the
registered identity of the creator, L3) and the platform log against the configured platform root key. A verified log
is cached per process, one per org at its head (`OrgLogs`): the hash chain fixes every entry up to the head, so a cached
log can never disagree with the stored one (also not for an append that was rolled back). Certifications in the
platform log never disappear, so a cached membership log stays valid while the platform log grows. The hub verifies the
stored membership logs once before it serves, the longest first and within limits of time and memory (`warm_org_logs`).
A log these limits left out is verified outside the requests once one needs it; that request is refused with
`503 unavailable` and `Retry-After: 1`, and its client may send it again (`LaterLogs`).

The verified platform state is cached per process at the newest heads (`PlatformStates`). A request whose stored head
is further on verifies only the entries after the newest kept state before it, each on top of that state with every
check of the whole verification (P1-P4 and the type rules): the first new entry must name the kept head as `prev`, so
the hash chain fixes the verified prefix and the result is the state of the stored log, at a cost per new entry and not
per log length (ADR-1300). Only when the entries do not extend a kept state (another database, a rolled-back append)
is the whole stored log verified again. The hub verifies the whole log once before it serves
(`warm_platform_state`, called by the lifespan of `agent_hub.app`), and `POST /v1/platform/log` keeps the state it
verified once its transaction committed, so neither the first request after a start nor the first after a new entry
verifies the whole log.

A stored log that does not verify (tampered tables) raises `StoredLogInvalid`; the request then fails with
`503 unavailable` and never acts on it. A stored platform entry whose text is no JSON, or whose JSON is no
well-formed entry, does not verify either, in the incremental path as in the whole one; the start of the hub leaves
such a log to the requests.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import chain, compress, repeat
from operator import is_not
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.config import LIMITS
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.errors import CryptoError, fail
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.errors import busy
from agent_hub.http import timing
from agent_hub.log.platform import PlatformState, apply_platform
from agent_hub.log.state import Invite, OrgState, Principal
from agent_hub.log.verify import VerifiedLog, apply, verify_log

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[Connection]
LOG = logging.getLogger("agent_hub.orgs")
CACHE_SIZE = 256
PLATFORM_KEPT = 4
"""Verified platform states kept per process: the newest heads, so that a request that read the head before an append
committed still finds its own head."""
WARM_SECONDS = 5.0
"""How long the verification of the membership logs may hold the start of the hub up (`warm_org_logs`), checked before
every log and after every entry."""
WARM_ORGS = 5000
"""The organizations whose logs it verifies at most, those with the longest."""
WARM_BYTES = 200 * 2**20
"""The memory of the logs it verifies at most, so that a start never fills it: a verified log keeps the state after each
entry, and each state its own copy of every mapping the entry changed. How large those are depends on the members, the
workgroups and the key epochs, not on the number of entries alone, so it is counted entry by entry (`_grown`)."""
WARM_PER_TEXT = 5
"""The memory of a decoded entry per byte of its text, rounded up."""
WARM_PER_STATE = 1000
"""The bytes of one state without its mappings, rounded up."""
WARM_PER_ITEM = 200
"""The bytes of one more key of a mapping and its value (a pair of IDs, a number), rounded up."""
WARM_PER_OBJECT = 500
"""The bytes of one new principal or invitation without its own mapping or anchors, rounded up."""
WARM_ENTRY_BYTES = 64 * 1024
"""The longest text of an entry it reads. Decoded text can take far more than `WARM_PER_TEXT` when it is no
well-formed entry (empty objects in a list: about 25 times its length), so the length is checked in the database,
before a text of the log is read: decoding one entry then takes at most about 2 MiB."""
ENTRY_BYTES = LIMITS["event_batch_bytes"]
"""The longest text of an entry the hub can have stored: a request with a longer one is refused by its size."""
HASH_CHARS = 43
"""The length of the hash of an entry (`agent_hub.log.entries.entry_hash`)."""
WARM_FETCH = 100
"""The entries it reads at a time, so that the text of a long log is never in the memory as a whole."""
WARM_LIMITS: LiteralString = "SET LOCAL lock_timeout = '10ms'; SET LOCAL statement_timeout = '90ms'"
"""The longest one of its statements waits for a lock and runs (as `agent_hub.device.rehearsal`), so that the database
never holds the start of the hub up beyond `WARM_SECONDS`; both end with the transaction."""
LATER_LIMITS: LiteralString = "SET LOCAL lock_timeout = '50ms'; SET LOCAL statement_timeout = '5s'"
"""The same for the verification outside the requests (`LaterLogs`), so that a lock never holds the stop of the hub
up. More room than at the start, as no request waits for them: a log given up here would never be answered."""
LATER_POOL_SECONDS = 5.0
"""How long that verification waits for a connection of the pool."""
LATER_TRIES = 3
"""The failed attempts to verify one log there after which a step of a person no longer waits for it
(`LaterLogs.require_known`)."""
monotonic = time.monotonic
"""The clock of its limit (the tests set their own)."""


class StoredLogInvalid(RuntimeError):
    """A stored log does not verify (or its founder identity is missing); the message never holds log content."""


class OrgLogs:
    """The verified membership logs of this process: one entry per org, the log of its newest head seen here, replaced
    when a log of another head is verified or appended (thread-safe).

    Not an LRU of a fixed size: `GET /v1/device/state` (`agent_hub.device.access.device_view`) and the pull of a device
    verify the log of every org the device is a member of, in the order of their IDs, and an LRU smaller than the orgs
    such sweeps go through - those of one platform device, or of all devices together, since they share the cache -
    evicts each log right before the next sweep needs it, so every sweep verified every log again (256 entries until
    2026-12-10, the likely cause of the state request taking about 10 s on the two largest platform devices and 2 s
    on a small one; read from the code, the orgs per device were not counted on production). Per org the cache holds
    one log, so it grows with the orgs of the hub's own tables only and a log is verified again only after its head
    moved. Only committed heads reach it (a stored log, or `remember` after the commit), so a log of an older head
    than the cached one (a request that read the org row before an append committed) is returned to its caller but
    does not replace the newer one; a hit always matches the asked head exactly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[UUID, VerifiedLog] = {}

    def get(self, org_id: UUID, seq: int, entry_hash: str) -> VerifiedLog | None:
        """The cached log of the org at exactly this head, else None."""
        with self._lock:
            found = self._items.get(org_id)
        if found is None or (found.head.seq, found.head.hash) != (seq, entry_hash):
            return None
        return found

    def put(self, org_id: UUID, log: VerifiedLog) -> None:
        """Keep `log` for the org unless the cached one has a newer head."""
        with self._lock:
            found = self._items.get(org_id)
            if found is None or found.head.seq <= log.head.seq:
                self._items[org_id] = log

    def upto(self, org_id: UUID, seq: int, entry_hash: str) -> VerifiedLog | None:
        """The cached log of the org at exactly this head, or cut to it when the cached one goes on after it, else
        None: a request may have read its row before an append that the kept log has already."""
        with self._lock:
            found = self._items.get(org_id)
        if found is None or found.head.seq < seq or found.states[seq].head != entry_hash:
            return None
        if found.head.seq == seq:
            return found
        return VerifiedLog(found.entries[: seq + 1], found.states[: seq + 1])

    def known(self, org_id: UUID) -> bool:
        """Whether a log of the org is kept, at any head."""
        with self._lock:
            return org_id in self._items

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


class LogCache:
    """A small thread-safe LRU cache."""

    def __init__(self, size: int = CACHE_SIZE) -> None:
        self._size = size
        self._lock = threading.Lock()
        self._items: OrderedDict[Hashable, object] = OrderedDict()

    def get(self, key: Hashable) -> object | None:
        with self._lock:
            found = self._items.get(key)
            if found is not None:
                self._items.move_to_end(key)
            return found

    def put(self, key: Hashable, value: object) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


class PlatformStates:
    """The verified platform states of this process at their heads, at most `kept` of them; when one more is put, the
    state of the oldest head goes (thread-safe). Each is keyed by its root key and its head, so a hit needs the stored
    head to equal a kept head exactly."""

    def __init__(self, kept: int = PLATFORM_KEPT) -> None:
        self._kept = kept
        self._lock = threading.Lock()
        self._items: dict[tuple[str, int, str], PlatformState] = {}

    def get(self, root: str, seq: int, entry_hash: str) -> PlatformState | None:
        """The kept state of the log of `root` at exactly this head, else None."""
        with self._lock:
            return self._items.get((root, seq, entry_hash))

    def before(self, root: str, seq: int) -> PlatformState | None:
        """The kept state of the log of `root` with the newest head before `seq`, None without one."""
        with self._lock:
            found = [state for key, state in self._items.items() if key[0] == root and key[1] < seq]
        return max(found, key=lambda state: state.seq, default=None)

    def put(self, state: PlatformState) -> None:
        """Keep a verified state at its head."""
        with self._lock:
            self._items[(state.root, state.seq, state.head)] = state
            while len(self._items) > self._kept:
                del self._items[min(self._items, key=lambda key: key[1])]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


ORG_LOGS = OrgLogs()
PLATFORM_LOGS = PlatformStates()


@dataclass(frozen=True)
class OrgRow:
    """One row of `hub.org`."""

    id: UUID
    private: bool
    platform_access: bool
    default_wg: UUID
    created_by: UUID
    created_at: datetime
    head_seq: int
    head_hash: str
    rotation_pending: tuple[tuple[str, str], ...]


_ORG_COLUMNS = (
    "id, private, platform_access, default_wg, created_by, created_at, log_head_seq, log_head_hash, rotation_pending"
)
_LONGEST_FIRST = (
    "SELECT "
    + _ORG_COLUMNS.replace("rotation_pending", "'[]'::jsonb")
    + f" FROM hub.org WHERE octet_length(log_head_hash) = {HASH_CHARS} ORDER BY log_head_seq DESC, id LIMIT %s"
)
"""The organizations with the longest logs (`warm_org_logs`), without their owed rotations, which it does not need, and
without a row whose head is no hash: its log cannot verify, and a request that needs it says so."""


def _org(record: Sequence[Any]) -> OrgRow:
    pending = tuple((str(item["scope"]), str(item["scope_id"])) for item in record[8])
    return OrgRow(
        id=record[0],
        private=record[1],
        platform_access=record[2],
        default_wg=record[3],
        created_by=record[4],
        created_at=record[5],
        head_seq=record[6],
        head_hash=record[7],
        rotation_pending=pending,
    )


def org_row(connection: Connection, org_id: UUID, *, lock: bool = False, share: bool = False) -> OrgRow | None:
    """The org row (`SELECT ... FOR UPDATE` with `lock`: appends to one org are serialised, 02-data-model.md 2.2;
    `FOR SHARE` with `share`: a writer of data that depends on the log waits for a running append)."""
    suffix = " FOR UPDATE" if lock else " FOR SHARE" if share else ""
    record = connection.execute(f"SELECT {_ORG_COLUMNS} FROM hub.org WHERE id = %s{suffix}", (org_id,)).fetchone()
    return None if record is None else _org(record)


def lock_orgs(connection: Connection, org_ids: Iterable[UUID]) -> None:
    """The rows of these organizations locked as `org_row` does with `lock`, in the order of their IDs: for a
    transaction that appends to several logs or takes the global audit lock before its first append, called before that
    lock (`append_batch` takes the row first as well). No statement without an ID."""
    wanted = sorted({str(org) for org in org_ids})
    if wanted:
        connection.execute(
            "SELECT 1 FROM hub.org WHERE id = ANY(%s::uuid[]) ORDER BY id FOR UPDATE", (uuid_array(wanted),)
        ).fetchall()


def org_row_shared(connection: Connection, org_id: UUID) -> Callable[[], OrgRow | None]:
    """The org row `FOR KEY SHARE`, its answer read by the returned call, for a statement that goes out in a pipeline:
    the lock of every stored event. An append to the organization's log (`lock`) waits for it and it for the append, as
    with `share`; a write of the organization's credentials (`agent_hub.credentials.records.lock_owner`), which decides
    nothing about an event, does not."""
    asked = connection.execute(f"SELECT {_ORG_COLUMNS} FROM hub.org WHERE id = %s FOR KEY SHARE", (org_id,))

    def read() -> OrgRow | None:
        record = asked.fetchone()
        return None if record is None else _org(record)

    return read


def org_rows(connection: Connection, org_ids: Iterable[UUID | str], *, lock_free: bool = False) -> list[OrgRow]:
    """The rows of those of `org_ids` that are organizations, by ID, in one statement and without a lock; with
    `lock_free` those another transaction holds no lock on, locked as `org_row` does with `lock`, without a wait."""
    wanted = sorted({str(org) for org in org_ids})
    if not wanted:
        return []
    suffix = " FOR UPDATE SKIP LOCKED" if lock_free else ""
    rows = connection.execute(
        f"SELECT {_ORG_COLUMNS} FROM hub.org WHERE id = ANY(%s::uuid[]) ORDER BY id{suffix}", (uuid_array(wanted),)
    ).fetchall()
    return [_org(record) for record in rows]


def replace_head(org: OrgRow, seq: int, entry_hash: str) -> OrgRow:
    """The org row with another head (the rebuild derives the head from the stored entries)."""
    return replace(org, head_seq=seq, head_hash=entry_hash)


def identity_keys(connection: Connection, user_id: UUID | str) -> tuple[str, str] | None:
    """The registered identity `(kem, sig)` (b64u) of a user, None for an unknown user."""
    record = connection.execute(
        "SELECT kem_pub, sig_pub FROM hub.user_identity WHERE user_id = %s", (user_id,)
    ).fetchone()
    return None if record is None else (b64u_encode(bytes(record[0])), b64u_encode(bytes(record[1])))


def platform_state(connection: Connection, root_key: bytes) -> PlatformState | None:
    """The verified platform-log state at the stored head, None while the platform log is empty (module docstring:
    a kept state, the newest kept state before the head extended by the entries after it, or the whole log verified)."""
    return platform_state_at(connection, root_key, platform_head(connection))


def platform_head(connection: Connection) -> tuple[int, str] | None:
    """The stored head of the platform log (`seq`, `entry_hash`), None while it is empty; one read per snapshot of the
    device state (`agent_hub.db.kept`)."""
    return kept.once(connection, PLATFORM_HEAD, lambda: _head(connection.execute(PLATFORM_HEAD).fetchone()))


def _head(row: Sequence[Any] | None) -> tuple[int, str] | None:
    return None if row is None or row[0] is None else (int(row[0]), str(row[1]))


PLATFORM_HEAD = "SELECT seq, entry_hash FROM hub.platform_entry ORDER BY seq DESC LIMIT 1"
"""The stored head of the platform log (its primary key, one row)."""


def platform_state_at(connection: Connection, root_key: bytes, head: tuple[int, str] | None) -> PlatformState | None:
    """`platform_state` at the stored head `head` (`seq`, `entry_hash`) its caller read (`PLATFORM_HEAD`, or with the
    member organizations in one statement, `member_orgs_at_head`); None for an empty platform log."""
    if head is None:
        return None
    seq, entry_hash, root = head[0], head[1], b64u_encode(root_key)
    cached = PLATFORM_LOGS.get(root, seq, entry_hash)
    if cached is not None:
        return cached
    base = PLATFORM_LOGS.before(root, seq)
    if base is not None:
        try:
            extended = _verified_after(connection, base, root, seq)
        except CryptoError:  # the stored entries do not extend the kept state: the whole log is verified below
            extended = None
        if extended is not None and (extended.seq, extended.head) == (seq, entry_hash):
            PLATFORM_LOGS.put(extended)
            return extended
    state: PlatformState | None = None
    verified = True
    try:
        state = _verified_after(connection, None, root, seq)
    except CryptoError:  # left before the refusal below, which so carries no context
        verified = False
    if not verified:
        raise StoredLogInvalid("the stored platform log does not verify")
    if state is None or (state.seq, state.head) != (seq, entry_hash):
        raise StoredLogInvalid("the stored head of the platform log does not match its log")
    PLATFORM_LOGS.put(state)
    return state


def _verified_after(connection: Connection, base: PlatformState | None, root: str, seq: int) -> PlatformState | None:
    """The state after the stored entries that follow `base` up to `seq`, each verified on top of the state before it
    (`agent_hub.log.platform.apply_platform`; without `base` the whole log from its root entry); a refusal raises
    `CryptoError`."""
    after = -1 if base is None else base.seq
    state = base
    rows = connection.execute(
        "SELECT entry_text FROM hub.platform_entry WHERE seq > %s AND seq <= %s ORDER BY seq", (after, seq)
    )
    for row in rows:
        state = apply_platform(state, _stored_entry(row[0]), root)
    return state


def _stored_entry(text: str) -> object:
    """A stored entry decoded; text that is no JSON (or nested deeper than the decoder goes) is refused like an entry
    that does not verify (`header_invalid`). A JSON value of another form reaches `apply_platform`, whose format check
    refuses it the same way before anything else reads it. The refusal comes after the decode error was left, so it
    carries no context that holds the stored text (`agent_hub.crypto.errors.fail`)."""
    with contextlib.suppress(ValueError, RecursionError):
        return json.loads(text)
    fail("header_invalid")


def warm_platform_state(pool: Pool, root_key: bytes) -> None:
    """Verify the stored platform log once before the hub serves, so that no request verifies the whole log (the
    lifespan of `agent_hub.app`); a log that does not verify, an entry that cannot be decoded included, is left to the
    requests, which answer `503 unavailable` as before. Any other error (a database that cannot be read at this moment)
    never stops the start either: it is logged, and the first request that needs the state verifies the log, as before
    this step existed."""
    try:
        with pool.connection() as connection:
            platform_state(connection, root_key)
    except StoredLogInvalid:
        return
    except Exception:
        LOG.warning("platform log: not verified before the hub serves; the first request verifies it", exc_info=True)


def warm_org_logs(pool: Pool, root_key: bytes, *, limit: float = WARM_SECONDS) -> bool:
    """Verify the stored membership logs once before the hub serves, the longest first, so that no first request after a
    start verifies a whole one (ADR-1191; after `warm_platform_state` in the lifespan of `agent_hub.app`).

    Every log is read in a transaction of its own. The step ends after `limit` seconds, also within a log, and a log
    that takes its memory over the bound (`WARM_BYTES`), has an entry over `WARM_ENTRY_BYTES` or cannot be read in time
    (`WARM_LIMITS`) is given up and let go. A log that does not verify or cannot be decoded is left to the requests,
    which refuse it. None of them holds another log back, and any other error never stops the start: it is logged.

    Returned is whether no log was left out by a limit or an error; else the caller hands those to `LATER`."""
    end = monotonic() + limit
    complete = True
    try:
        with pool.connection(timeout=limit) as connection:
            with connection.transaction():
                connection.execute(WARM_LIMITS)
                head = platform_head(connection)
                platform = None if head is None else PLATFORM_LOGS.get(b64u_encode(root_key), *head)
                if head is not None and platform is None:  # not verified again here: that has no limit of time
                    LOG.warning("membership logs: not verified before the hub serves, as the platform log is not")
                    return False
                orgs = [_org(record) for record in connection.execute(_LONGEST_FIRST, (WARM_ORGS + 1,))]
            if len(orgs) > WARM_ORGS:
                orgs, complete = orgs[:WARM_ORGS], False
                LOG.warning("membership logs: only the %d longest are verified before the hub serves", WARM_ORGS)
            done = used = 0
            for org in orgs:
                if monotonic() >= end:
                    complete = False
                    break
                try:
                    with connection.transaction():
                        connection.execute(WARM_LIMITS)
                        used += _verified_within(connection, org, platform, WARM_BYTES - used, end)
                    done += 1
                except _LEFT_OUT:
                    complete = False
                except _NOT_VERIFIED:  # a request that needs it verifies it and refuses
                    continue
        if done < len(orgs):
            LOG.warning("membership logs: %d of %d verified before the hub serves", done, len(orgs))
    except Exception:
        LOG.warning("membership logs: not verified before the hub serves; the requests ask for them", exc_info=True)
        return False
    return complete


class _LeftOut(Exception):
    """A log that would take `warm_org_logs` over its memory or its time."""


_LEFT_OUT = (_LeftOut, psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled)
"""What leaves a log out by a limit of `warm_org_logs`, which goes on with the next."""
_NOT_VERIFIED = (StoredLogInvalid, CryptoError, ValueError, RecursionError)
"""What says that a stored log does not verify or cannot be decoded."""


def _verified_within(
    connection: Connection,
    org: OrgRow,
    platform: PlatformState | None,
    room: float,
    end: float,
    *,
    longest: int = WARM_ENTRY_BYTES,
) -> int:
    """`verified_log` entry by entry, given up (`_LeftOut`) once the log takes more than `room` bytes or the clock
    reaches `end`, and before a text is read when one is longer than `longest` bytes; the bytes it takes (0 for a log
    kept already)."""
    if ORG_LOGS.get(org.id, org.head_seq, org.head_hash) is not None:
        return 0
    founder = identity_keys(connection, org.created_by)
    if founder is None:
        raise StoredLogInvalid(NO_FOUNDER)
    # the texts are measured before one is read, so that no single entry takes more than the room either
    texts = connection.execute(_TEXTS_TO, (org.id, org.head_seq)).fetchone()
    if texts is None or int(texts[0]) * WARM_PER_TEXT > room or int(texts[1]) > longest:
        raise _LeftOut
    bodies: list[dict[str, Any]] = []
    states: list[OrgState] = []
    used = 0
    with connection.cursor(name="warm_org_log") as rows:
        rows.itersize = WARM_FETCH
        rows.execute(_ENTRIES_TO, (org.id, org.head_seq))
        for row in rows:
            before = states[-1] if states else None
            bodies.append(cast(dict[str, Any], json.loads(row[0])))
            states.append(apply(before, bodies[-1], founder=founder[1], platform=platform))
            used += len(row[0]) * WARM_PER_TEXT + _grown(before, states[-1])
            if used > room or monotonic() >= end:
                raise _LeftOut
    if not states:
        raise StoredLogInvalid("a stored membership log is empty")
    _keep(org, VerifiedLog(tuple(bodies), tuple(states)))
    return used


def _grown(before: OrgState | None, after: OrgState) -> int:
    """The bytes the state `after` takes beside the state `before`: every mapping the two do not share, its new keys,
    and every principal and invitation the entry made or changed - one entry may change many."""
    known: Mapping[str, Any] = {} if before is None else vars(before)
    used = WARM_PER_STATE
    for name, value in vars(after).items():
        old = known.get(name)
        if isinstance(value, (dict, frozenset)) and value is not old:
            used += sys.getsizeof(value) + max(0, len(value) - len(old or ())) * WARM_PER_ITEM
    principals = _made(None if before is None else before.principals, after.principals)
    invites = _made(None if before is None else before.invites, after.invites)
    used += sum(WARM_PER_OBJECT + sys.getsizeof(cast(Principal, found).anchors) for found in principals)
    return used + sum(WARM_PER_OBJECT + sys.getsizeof(cast(Invite, found).wgs) for found in invites)


def _made(before: Mapping[str, object] | None, after: Mapping[str, object]) -> Iterator[object]:
    """The values of `after` that `before` does not hold. A principal and an invitation never leave a log and a change
    keeps their place, so both mappings name them in one order, and the values are compared without a search."""
    if before is after:
        return iter(())
    values = after.values()
    return compress(values, map(is_not, values, chain(() if before is None else before.values(), repeat(None))))


_ENTRIES_TO = "SELECT entry_text FROM hub.membership_entry WHERE org_id = %s AND seq <= %s ORDER BY seq"
"""The entries of one organization up to a head (`_verified_within`)."""
_TEXTS_TO = (
    "SELECT coalesce(sum(octet_length(entry_text)), 0), coalesce(max(octet_length(entry_text)), 0)"
    " FROM hub.membership_entry WHERE org_id = %s AND seq <= %s"
)
"""The bytes of the texts of those entries and of the longest one."""


class LaterLogs:
    """Verifies, outside the requests, the membership logs the start of the hub left out (`warm_org_logs`).

    The hub hands them over at its start (`begin`), and only then: a request that needs a log this process keeps at no
    head asks for it here and is refused with `503 unavailable` and `Retry-After: 1` (`agent_hub.errors.busy`), so it
    never waits for the verification of a whole log (ADR-1191). One thread verifies what is asked for, a log after the
    other, and ends when nothing is left. Its memory has no bound of its own, as the log is needed, but a text longer
    than the hub can have stored (`ENTRY_BYTES`) is never read, and its statements wait and run within `LATER_LIMITS`.
    A log that does not verify, or has such a text, is refused at that head without reading it again (`refuses`),
    until its head changes or the hub starts again; after any other error (logged) the next request asks again. Work
    that is no request - the jobs, a stream already open - verifies the log itself.

    A step of a person that spends a single-use confirmation asks before it spends it (`require_known`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._source: tuple[Pool, bytes] | None = None
        self._asked: dict[UUID, None] = {}
        self._refused: dict[UUID, tuple[int, str]] = {}
        self._failed: dict[UUID, int] = {}
        self._worker: threading.Thread | None = None

    def begin(self, pool: Pool, root_key: bytes) -> None:
        """Verify here, from now on, what a request needs and this process does not keep."""
        with self._lock:
            self._source = (pool, root_key)
            self._refused.clear()
            self._failed.clear()

    def stop(self) -> None:
        """Take no more logs and wait for the one being verified, whose statements end in time (`LATER_LIMITS`): the
        pool may close afterwards."""
        with self._lock:
            self._source = None
            self._asked.clear()
            worker = self._worker
        if worker is not None:
            worker.join()

    def ask(self, orgs: Iterable[OrgRow]) -> bool:
        """Have the logs of these organizations verified that this process keeps at no head; whether there is one, so
        that the request is refused for now. Never for work that is no request, nor for a log that `refuses` names."""
        return bool(self._left(orgs))

    def _left(self, orgs: Iterable[OrgRow]) -> list[UUID]:
        """The organizations `ask` has verified."""
        if not self._for_a_request():
            return []
        with self._lock:
            if self._source is None:
                return []
            later = [org.id for org in orgs if not self._bad(org) and not ORG_LOGS.known(org.id)]
            self._asked.update(dict.fromkeys(later))
            if later and self._worker is None:
                worker = threading.Thread(target=self._run, args=self._source, name="org-logs", daemon=True)
                worker.start()  # it waits for the lock; one that does not start is tried again by the next request
                self._worker = worker
        return later

    def refuses(self, org: OrgRow) -> bool:
        """Whether a request is refused this log, as it was found here not to verify at this head."""
        if not self._for_a_request():
            return False
        with self._lock:
            return self._source is not None and self._bad(org)

    def require_known(self, connection: Connection, principal_id: UUID | str) -> None:
        """Refuse the request for now while a log of an organization of this principal is left to verify: called
        before the request spends what it can spend only once (`agent_hub.stepconfirm.gate.admit`). A log once kept
        stays kept, so the request is not refused for it afterwards. A log that could not be read `LATER_TRIES` times
        (a platform log that does not verify, a table that stays locked) no longer holds the step up, which may need
        no log at all; it is still asked for."""
        if self._source is None:
            return
        left = self._left(member_orgs(connection, principal_id))
        if any(self._failed.get(org_id, 0) < LATER_TRIES for org_id in left):
            raise busy()

    def _bad(self, org: OrgRow) -> bool:
        return self._refused.get(org.id) == (org.head_seq, org.head_hash)

    @staticmethod
    def _for_a_request() -> bool:
        owner = timing.CURRENT.get()
        return owner is not None and bool(owner.method) and not owner.answered

    def _run(self, pool: Pool, root_key: bytes) -> None:
        while (org_id := self._next()) is not None:
            bad: OrgRow | None = None
            failed = 0
            try:
                with timing.attributed("orgs.later_logs", "thread"):
                    bad = self._verify(pool, root_key, org_id)
            except Exception:
                failed = 1
                LOG.warning("membership logs: org_id=%s left out; the next request asks again", org_id, exc_info=True)
            with self._lock:
                self._asked.pop(org_id, None)
                self._failed[org_id] = self._failed.get(org_id, 0) + failed
                if bad is not None:
                    self._refused[org_id] = (bad.head_seq, bad.head_hash)

    @staticmethod
    def _verify(pool: Pool, root_key: bytes, org_id: UUID) -> OrgRow | None:
        """Verify and keep the log of one organization; its row when the log does not verify."""
        with pool.connection(timeout=LATER_POOL_SECONDS) as connection, connection.transaction():
            connection.execute(LATER_LIMITS)
            org = org_row(connection, org_id)
            if org is None:
                return None
            platform = platform_state(connection, root_key)
            try:
                _verified_within(connection, org, platform, math.inf, math.inf, longest=ENTRY_BYTES)
            except (*_NOT_VERIFIED, _LeftOut):
                return org
            return None

    def _next(self) -> UUID | None:
        """The log to verify next; None ends the thread."""
        with self._lock:
            found = next(iter(self._asked), None)
            if found is None:
                self._worker = None
            return found


LATER = LaterLogs()
"""The logs the start of this process left out."""


def entries(connection: Connection, org_id: UUID, after: int = -1, limit: int | None = None) -> list[dict[str, Any]]:
    """Stored entries with `seq > after` in ascending order (at most `limit`)."""
    rows = connection.execute(
        "SELECT entry_text FROM hub.membership_entry WHERE org_id = %s AND seq > %s ORDER BY seq LIMIT %s",
        (org_id, after, limit),
    )
    return [cast(dict[str, Any], json.loads(row[0])) for row in rows]


def verified_log(connection: Connection, org: OrgRow, platform: PlatformState | None) -> VerifiedLog:
    """The stored log of `org`, verified (cached per org at its head, `OrgLogs`). Only the entries up to the row's head
    are read (`seq` counts from 0): a row read without a lock may be older than an append that commits before the
    entries are read, and its log is the one at that head. A request that needs a log the start left out is refused for
    now (`LaterLogs`)."""
    cached = ORG_LOGS.get(org.id, org.head_seq, org.head_hash)
    if cached is not None:
        return cached
    later = _from_later([org]).get(org.id)
    if later is not None:
        return later
    founder = identity_keys(connection, org.created_by)
    if founder is None:
        raise StoredLogInvalid(NO_FOUNDER)
    return _verified(org, founder[1], entries(connection, org.id, limit=org.head_seq + 1), platform)


def _from_later(orgs: Sequence[OrgRow]) -> dict[UUID, VerifiedLog]:
    """The logs of these organizations, not kept a moment ago, that were verified outside the requests meanwhile. A
    request is refused for now when one is left to verify there, and refused when one was found not to verify."""
    if LATER.ask(orgs):
        raise busy()
    if any(LATER.refuses(org) for org in orgs):
        raise StoredLogInvalid("a stored membership log does not verify")
    found = {org.id: ORG_LOGS.upto(org.id, org.head_seq, org.head_hash) for org in orgs}
    return {org_id: log for org_id, log in found.items() if log is not None}


def verified_logs(
    connection: Connection, orgs: Sequence[OrgRow], platform: PlatformState | None
) -> dict[UUID, VerifiedLog]:
    """`verified_log` of many organizations by ID: the founders' keys and the entries of all logs this process does not
    keep at their head in one statement each (ADR-1191: the first device state after a start of the hub read two
    statements per organization of the device)."""
    found: dict[UUID, VerifiedLog] = {}
    missing: list[OrgRow] = []
    for org in orgs:
        cached = ORG_LOGS.get(org.id, org.head_seq, org.head_hash)
        if cached is None:
            missing.append(org)
        else:
            found[org.id] = cached
    if missing:  # all of them at once, so that the request is refused once
        found |= _from_later(missing)
        missing = [org for org in missing if org.id not in found]
    if len(missing) < 2:
        return found | {org.id: verified_log(connection, org, platform) for org in missing}
    founders = {
        row[0]: b64u_encode(bytes(row[1]))
        for row in connection.execute(_FOUNDERS, (uuid_array({org.created_by for org in missing}),)).fetchall()
    }
    stored: dict[UUID, list[dict[str, Any]]] = {org.id: [] for org in missing}
    heads = [org.head_seq for org in missing]
    for org_id, text in connection.execute(_ENTRIES_OF, (uuid_array(stored), heads)).fetchall():
        stored[org_id].append(json.loads(text))
    for org in missing:
        if org.created_by not in founders:
            raise StoredLogInvalid(NO_FOUNDER)
        found[org.id] = _verified(org, founders[org.created_by], stored[org.id], platform)
    return found


NO_FOUNDER = "the founder of a stored log has no registered identity"
_FOUNDERS = "SELECT user_id, sig_pub FROM hub.user_identity WHERE user_id = ANY(%s::uuid[])"
_ENTRIES_OF = (
    "SELECT e.org_id, e.entry_text FROM unnest(%s::uuid[], %s::integer[]) AS o(id, head)"
    " CROSS JOIN LATERAL (SELECT org_id, seq, entry_text FROM hub.membership_entry"
    " WHERE org_id = o.id AND seq <= o.head ORDER BY seq) e ORDER BY e.org_id, e.seq"
)
"""The entries of some organizations up to a head each, by the primary key (`verified_logs`)."""


def _verified(org: OrgRow, founder: str, stored: list[dict[str, Any]], platform: PlatformState | None) -> VerifiedLog:
    """The log of the entries `stored`, verified against the row's head and kept (`OrgLogs`)."""
    try:
        log = verify_log(stored, founder, platform=platform)
    except CryptoError:
        raise StoredLogInvalid("a stored membership log does not verify") from None
    return _keep(org, log)


def _keep(org: OrgRow, log: VerifiedLog) -> VerifiedLog:
    """Keep a verified log whose head is the row's (`OrgLogs`)."""
    if log.head.seq != org.head_seq or log.head.hash != org.head_hash:
        raise StoredLogInvalid("the stored head of an org does not match its log")
    ORG_LOGS.put(org.id, log)
    return log


def remember(org_id: UUID, log: VerifiedLog) -> None:
    """Cache a log the hub has just verified while appending to it."""
    ORG_LOGS.put(org_id, log)


def platform_access(org_id: UUID, private: bool, platform: PlatformState | None) -> bool:
    """ADR-026 as the platform log states it: a private org, or the latest `org_platform_access` grants it."""
    return private or (platform is not None and platform.platform_access(str(org_id), private))


def member_orgs(connection: Connection, principal_id: UUID | str) -> list[OrgRow]:
    """The orgs in which the principal is an active member, ordered by org ID."""
    columns = ", ".join(f"o.{name.strip()}" for name in _ORG_COLUMNS.split(","))
    rows = connection.execute(
        f"SELECT {columns} FROM hub.org o JOIN hub.org_member m ON m.org_id = o.id"
        " WHERE m.principal_id = %s AND m.removed_seq IS NULL ORDER BY o.id",
        (principal_id,),
    )
    return [_org(record) for record in rows]


MEMBER_ORGS_AT_HEAD = (
    "SELECT h.seq, h.entry_hash, "
    + ", ".join(f"o.{name.strip()}" for name in _ORG_COLUMNS.split(","))
    + " FROM (SELECT 1) one"
    " LEFT JOIN LATERAL (SELECT seq, entry_hash FROM hub.platform_entry ORDER BY seq DESC LIMIT 1) h ON true"
    " LEFT JOIN (hub.org o JOIN hub.org_member m ON m.org_id = o.id) ON m.principal_id = %s AND m.removed_seq IS NULL"
    " ORDER BY o.id"
)
"""`PLATFORM_HEAD` and `member_orgs` in one statement: one row per organization in which the principal is an active
member (the member's index and the organization's primary key), each with the platform log's head, or one row without
an organization when it is a member of none; the head is null while the platform log is empty."""


def member_orgs_at_head_read(principal_id: UUID | str) -> kept.Read:
    """The read of `member_orgs_at_head`."""
    return kept.Read(MEMBER_ORGS_AT_HEAD, (principal_id,))


def member_orgs_at_head(
    connection: Connection, principal_id: UUID | str
) -> tuple[tuple[int, str] | None, list[OrgRow]]:
    """The stored head of the platform log (`PLATFORM_HEAD`) and the principal's organizations (`member_orgs`), read in
    one statement (`MEMBER_ORGS_AT_HEAD`, ADR-1191: one round trip instead of two for the device's view of a read)."""
    rows = kept.rows(connection, member_orgs_at_head_read(principal_id))
    # the head serves every later reader of the snapshot too (`platform_head`)
    head = kept.once(connection, PLATFORM_HEAD, lambda: _head(rows[0] if rows else None))
    return head, [_org(row[2:]) for row in rows if row[2] is not None]
