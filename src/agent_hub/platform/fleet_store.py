"""The stored answer of `GET /v1/platform/fleet` (ADR-1191 sections 4 and 7, migration `20261226085904_fleet_answer`).

The answer of the platform overview is the same for every platform admin; at a large fleet no request reads and writes
it within 100 ms. The hub builds it outside the request and stores it in the one row of `hub.fleet_answer` with the hub
time it was built for (`built_at`); a request reads the stored answer with the right in one statement (`READ_SQL`,
`read`) and never waits for a build, so a reader sees what the database holds.

**Read once per process.** Each stored answer has a number (`seq`) and the hub time it was built for (`built_at`); the
two together name it, since the number starts again at 0 when the row is deleted and written anew. A process keeps the
bytes of the answer it read last (`Copies`); a request sends the number and the `built_at` of that copy, and the
statement returns the answer's bytes only when the stored number or `built_at` differs, else the right, the two and the
reader's orgs alone. The builder keeps the answer it stored as that copy (`Builds._built`), so no request of its process
reads the bytes of its builds, the first one after a build neither; only an answer another process stored is read once.
So a request holds its pooled connection for a read of one small row and decodes nothing large while no other process
stored an answer, and the database still decides every time which answer is current. What an operator changed since the
build stands beside the answer (`moved`) and comes with every read; it is null while nothing changed.

**Pages read only their rows.** The build also prepares the index of the answer - where each row begins, every order and
what the filters compare (`fleet_pages.prepared`) - and stores it in the same statement (`pages`, migration
`20261227124027_fleet_answer_pages`). A request with `limit` or `part` cuts nothing and sorts no list itself.

**Built at the start.** A hub that runs its jobs asks its builder once for one build when it starts serving
(`Builds.start`, from `agent_hub.app`, outside every request and without holding the start up): the row holds an answer
before the first reader comes, and an answer an earlier release stored is replaced. A start build that fails is logged
and changes nothing else; until an answer is stored a reader gets `503 unavailable` with `Retry-After: 1`.

**Only of its own form.** The row names the form of the stored answer (`form`, `FORM`, migration
`20261227182414_fleet_answer_form`). A hub reads only an answer of its own form: one a release with other
fields stored counts as none, before the start build ends and when it fails.

**Kept current for readers.** A request asks its app's builder for the next build (`Builds.ask`: in memory, no
statement in the request). The builder's task writes the sign `wanted` into the row (`SIGN_SQL`), so the builders of
every hub process see it, and builds while a sign stands. After each read the builder keeps the answer current for
`KEEP_SECONDS` (one poll of the web page every 15 s, and a margin): it renews the sign every `REFRESH_SECONDS`
(`RENEW_SQL`), but only when the newest build of any process began at least `REFRESH_SECONDS` before by the database's
clock, so the renewals of several hub processes never add up. A platform admin who polls every 15 s therefore gets an
answer built at most `REFRESH_SECONDS` and one build before the request (`OUTDATED_SECONDS` is larger), never
`outdated`. After the span without a reader the builder ends: without a reader the hub builds nothing (beside the one
build of its start). After a pause in reading, the first read gets the answer stored last, `outdated` with its old
`built_at`, and asks for a build at once; a read after that build gets the current answer.

**One build at a time, at most one a second.** A builder claims the sign (`CLAIM_SQL`) only while it holds the session
advisory lock `LOCK_KEY` on its connection, as the job `release.overview` holds its own (`pg_try_advisory_lock`): never
two builds at once, also across hub processes, and never a wait for the lock - the process that holds it sees the sign
and builds. The claim takes the sign only when the newest build began at least `TICK_SECONDS` before by the database's
clock (else it names how long to wait), so the builds of all processes begin at most once a second. After it gave the
lock back, a builder reads the sign once more (`WANTED_SQL`), so a sign written while it held the lock is never lost.

**Fresh.** A build reads in one snapshot that begins after its claim (`REPEATABLE READ`), so it holds everything
committed before the sign it took. A change is in the answer a reader gets once the build that began after the change
is stored: when a build is running as the change commits, after that build and the next one at the latest.

**A change of a device at once.** What an operator changes through the hub - a device's pause, class and retirement -
the hub lays over the stored answer before it answers the change (`lay`, called by its routes after the commit): the
changed rows and every number they move, counted once and stored in the row (`moved`, migration
`20261229201500_fleet_answer_moved`, `fleet_pages.moved`). So whoever made the change sees it in the very next answer,
and no request counts it (KONZEPT E-101). The same is done after the commit of a release's pause and reopening
(`agent_hub.release.cli`) and of a certification or decertification in the platform log
(`agent_hub.platform.routes.append_log`). `lay` and the store of a build take the lock of the row first and compare the
`fleet.Marks` of the devices after it, in a statement of its own (`CHANGED_SQL`), so of a build and a change that meet
the later one finds the other: none is lost.

**A reported change at once.** When a device reported another state of a VM or another set of goldens
(`agent_hub.outbox.handlers_vm.CHANGED`), the builder builds while a reader's span lasts as soon as the newest build
began `CHANGE_TICK_SECONDS` before, not only with its next renewal (`changed`, `Builds.hurry`), and tells every platform
admin with the empty frame `FRAME` once a build that began after the change is stored: an open page then reads the
answer again (rule E-105). However many devices report at once, the builds stay that far apart, one frame each. Without
a reader nothing is built and nobody is told. The hub that takes the report is the one that serves the readers (one hub
process per database); beside it the page's own poll stays as the safety net.

**Never a value known to be wrong.** `lay` runs after the commit, so it can fail while the change stands, and it lays
nothing for the class a device gets with the first hardware name it ever reports (`agent_hub.device.name_hint`: once in
the life of a device, inside its connection), for a replay of the platform log and for a hub of an earlier release. So
every read compares what the listed devices hold now with what the stored answer shows of them, in its one statement
(`READ_SQL`: by the devices' primary keys, no count), and names those that differ. What shows such a device or a number
it moves (`fleet_pages.misses`) is then no answer: the reader gets `503 unavailable` with `Retry-After: 1` and has asked
for the next build, whose store holds the change; every other part answers. The change stays successful, whatever
becomes of the answer.

Why no job of `agent_hub.jobs.JobRunner`: a job runs every interval in every hub, read or not; a build every second
without a reader took the device's writes beside it over 100 ms (`test_metrics_push_timing`). The builder runs only
while readers read (and once at the start), under the owner `task fleet_answer`, on a connection of the general pool
and on one worker thread of its own (`Builds`, as `agent_hub.scheduler.signals` has its own), so a build never takes a
thread of the requests' general lane (`agent_hub.http.timing.TimedExecutor`); between two steps it holds no connection
and no thread is busy, and its stop ends a wait at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import Any, Literal
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub import collector
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.platform import fleet, fleet_pages
from agent_hub.stream.publish import Audience, publish

LOG = logging.getLogger("agent_hub.platform")

LOCK_KEY = 1191_0001
"""The session advisory lock a builder holds while it claims and builds (module docstring)."""
UNLOCK_SQL = "SELECT pg_advisory_unlock(%s)"
"""Gives `LOCK_KEY` back through `agent_hub.db.advisory.unlock`: a failed unlock closes the connection."""
OWNER = "platform.fleet_answer"
"""The owner of `LOCK_KEY` in the log line of a failed unlock."""
TICK_SECONDS = 1.0
"""The builds begin at most once per second, by the database's clock (`CLAIM_SQL`)."""
CHANGE_TICK_SECONDS = 0.25
"""The same for a build a device's report asks for while somebody reads (`Builds.hurry`): short enough that the report,
the build and the page's read end within a second."""
FRAME = "platform_fleet"
"""The empty frame that tells the platform admins to read the answer again (module docstring)."""
READERS_SQL = (
    "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL ORDER BY user_id"
)
"""Everybody who may read the answer, as `READ_SQL` checks it."""
OUTDATED_SECONDS = 5.0
"""An answer built for a time more than this before the request's is `outdated` in the answer, and logged."""
KEEP_SECONDS = 20.0
"""How long after a read the builder keeps the answer current (module docstring): the web page polls every 15 s."""
REFRESH_SECONDS = 3.0
"""While it keeps the answer current, a new build begins once the newest one is this old by the database's clock: an
answer a reader gets is at most this and one build old, below `OUTDATED_SECONDS`."""

FORM = 7
"""The form of the answer this release builds. Raise it with every change of the fields of the shared answer that
the contract of an answer stored before does not allow (contracts/api/platform-fleet.response.json): a hub never serves
an answer of another form (`READ_SQL`). 0 is an answer from before the forms were counted; 1 has no counter of VM slots
(contracts/changes/VM-SLOTS.md); 2 names failed starts as no reason of a state any more and adds the summary's
`capacity_low` and `test_vms_total` (contracts/changes/FLEET-STATE-STARTS.md, FLEET-SUMMARY-TOTALS.md): an answer of
form 1 may hold the reason `start_failures`, which the contract no longer allows; 3 numbers the devices of one name
(`name_number`) and stores the sections of its index that `part=overview` and `part=device` read (`fleet_pages`). A hub
of form 2 also fails on the summary's `usable` once a device changed (contracts/changes/FLEET-FREE-CAPACITY.md); 4
stores the numbers the pages show with the index (KONZEPT E-101, `fleet_pages.prepared`), its answer has the fields of
3; 5 also stores the number of the list of one device and, in `moved`, what an operator changed since the build: a hub
of form 4 writes no `moved`, so its answer beside an older one would show changes of another build; 6 adds the waiting
operations of a device (`operations_waiting`, contracts/changes/DEVICE-OPERATIONS-WAITING.md); 7 adds what keeps a VM on
its device (`stand`) and the goldens of a device (contracts/changes/VM-STAND.md)."""

NO_DISK_WAIT = "(SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
"""The source of a statement of the builder whose commit does not wait for the disk: `synchronous_commit` off for its
transaction only (in autocommit the statement is its transaction). Nothing the builder writes has to outlive a crash of
the database: a lost sign (`wanted`) is written again by the next read or the next start of a hub, a lost claim builds
once more, and a lost answer is built again (`STORE_SQL`)."""
SIGN_SQL = (
    "INSERT INTO hub.fleet_answer AS f (id, began_at, wanted) SELECT 1, '-infinity'::timestamptz, true"
    f" FROM {NO_DISK_WAIT}"
    " ON CONFLICT (id) DO UPDATE SET wanted = true WHERE NOT f.wanted"
)
"""A reader read: the next build is due (the row is written by the first reader's builder)."""
CLAIM_SQL = (
    "WITH claimed AS (UPDATE hub.fleet_answer SET wanted = false, began_at = clock_timestamp()"
    f" FROM {NO_DISK_WAIT}"
    " WHERE id = 1 AND wanted AND began_at <= clock_timestamp() - make_interval(secs => %(tick)s)"
    " RETURNING true AS claimed, 0::float8 AS wait)"
    " SELECT claimed, wait FROM claimed UNION ALL"
    " SELECT false, greatest(extract(epoch FROM f.began_at + make_interval(secs => %(tick)s) - clock_timestamp())"
    "::float8, 0.001) FROM hub.fleet_answer f WHERE f.id = 1 AND f.wanted AND NOT EXISTS (SELECT 1 FROM claimed)"
)
"""Take the sign and note the build's beginning when the newest build began at least `tick` seconds ago: one row,
whether this build may begin and else the seconds to wait while the last one began too recently; no row when no reader
asked."""
RENEW_SQL = (
    f"WITH renewed AS (UPDATE hub.fleet_answer SET wanted = true FROM {NO_DISK_WAIT} WHERE id = 1 AND NOT wanted"
    " AND began_at <= clock_timestamp() - make_interval(secs => %(refresh)s) RETURNING 0::float8 AS wait)"
    " SELECT wait FROM renewed UNION ALL"
    " SELECT CASE WHEN f.wanted THEN 0::float8 ELSE greatest(extract(epoch FROM f.began_at"
    " + make_interval(secs => %(refresh)s) - clock_timestamp())::float8, 0.001) END"
    " FROM hub.fleet_answer f WHERE f.id = 1 AND NOT EXISTS (SELECT 1 FROM renewed)"
)
"""A renewal while the builder keeps the answer current: the sign, when the newest build of any process began at least
`refresh` seconds ago; one row, 0 when a sign stands now and else the seconds until the newest build is that old; no row
while the row does not exist."""
WANTED_SQL = "SELECT wanted FROM hub.fleet_answer WHERE id = 1"
"""Whether a reader asked since the newest build began (no row: none ever asked)."""
STORE_SQL = (
    "UPDATE hub.fleet_answer SET seq = seq + 1, built_at = %s, overview = %b, checks = %s, marks = %s::jsonb,"
    f" form = {FORM}, pages = %b, pages_of = seq + 1, moved = NULL FROM {NO_DISK_WAIT} WHERE id = 1 RETURNING seq"
)
"""The newest answer built, in the place of the one before, with the next number (`seq`), and in the same statement
`synchronous_commit` off for its transaction only (in autocommit the statement is its transaction), as
`agent_hub.http.nonces.INSERT` does: the commit does not wait for the flush of the write-ahead log, which a stall of the
disk put at 100.9 ms beside a test's `COMMIT` of 215.6 ms in the same second (run `tr-ba251e0d1578`). It is visible to
every reader at once; a crash of the database before the next flush loses only this answer, which the next build
writes again, and until then readers get the one before. The answer goes as a binary parameter (`%b`): its bytes as
they are, not the hex text of twice their size that the database would parse back. The database stores it compressed
where it can (migration `20261226202027_fleet_answer_lz4`): written whole, the answer of a large fleet filled the
write-ahead log's buffers with every store, and the statement wrote the log itself (213.9 ms in a heavy run)."""
READ_SQL = (
    "SELECT r.admin, r.orgs, f.seq, f.built_at, CASE WHEN n.newer THEN f.overview END,"
    " CASE WHEN n.newer AND f.pages_of = f.seq THEN f.pages END,"
    " CASE WHEN n.newer AND f.pages_of IS DISTINCT FROM f.seq THEN f.checks END, f.moved,"
    " (SELECT jsonb_object_agg(k.id, coalesce(d.state::text, 'removed'))"
    " FROM jsonb_each(f.marks) AS k(id, mark) LEFT JOIN hub.device d ON d.id = k.id::uuid"
    f" WHERE CASE WHEN d.id IS NULL THEN 'null'::jsonb ELSE {fleet.MARK_SQL} END"
    " <> coalesce(l.marks -> k.id, k.mark))"
    f" FROM (SELECT EXISTS (SELECT 1 FROM hub.platform_role WHERE {fleet.ADMIN_WHERE}) AS admin,"
    f" ARRAY({fleet.READER_ORGS_SQL}) AS orgs) r"
    f" LEFT JOIN hub.fleet_answer f ON r.admin AND f.id = 1 AND f.overview IS NOT NULL AND f.form = {FORM}"
    " LEFT JOIN LATERAL (SELECT (f.seq, f.built_at) IS DISTINCT FROM (%s::bigint, %s::timestamptz) AS newer) n ON true"
    " LEFT JOIN LATERAL (SELECT f.moved::jsonb -> 'marks' AS marks OFFSET 0) l ON true"
)
"""Only an answer of this release's form (`FORM`).
The right (`fleet.is_admin`), the orgs the reader is an active member of (`fleet.READER_ORGS_SQL`, for
`fleet_pages.Index.pulls`) and, only for a platform admin, the number of the stored answer (`seq`) with the hub time it
was built for; its bytes and its index only when the process holds no copy of that number and that time (the last two
parameters, NULL without a copy), and instead of the index the orgs' parts of its CI checks when a hub of an earlier
release stored the answer: it leaves the index of an older one (`pages_of`, the number of the answer it belongs to);
what changed since the build (`moved`, `lay`), and the listed devices that hold something else now than the answer with
`moved` shows, each with its state now (`removed` without a row; NULL while there is none: `fleet.MARK_SQL` against the
mark laid last, else the one of the build; `OFFSET 0`: `moved` is parsed once, not per device): one statement, one
row."""
TAKE_SQL = (
    "SELECT f.seq, f.built_at, CASE WHEN n.newer THEN f.overview END, CASE WHEN n.newer THEN f.pages END"
    f" FROM {NO_DISK_WAIT}, hub.fleet_answer f"
    " CROSS JOIN LATERAL (SELECT (f.seq, f.built_at) IS DISTINCT FROM (%s::bigint, %s::timestamptz) AS newer) n"
    f" WHERE f.id = 1 AND f.overview IS NOT NULL AND f.form = {FORM} AND f.pages_of = f.seq"
)
"""The stored answer of this release's form, with its bytes and its index only when the process holds no copy of that
number and that time, as `READ_SQL`."""
HELD_SQL = f"{TAKE_SQL} FOR UPDATE OF f"
"""`TAKE_SQL` with the row held until the transaction ends (`lay`)."""
CHANGED_SQL = (
    "SELECT k.id, d.state::text, d.placement_paused_at, d.placement_paused_by, d.placement_pause_reason::text,"
    f" d.placement_paused_release::text, d.vm_class::text, CASE WHEN d.id IS NOT NULL THEN {fleet.MARK_SQL}::text END"
    " FROM hub.fleet_answer f CROSS JOIN LATERAL jsonb_each(f.marks) AS k(id, mark)"
    " LEFT JOIN hub.device d ON d.id = k.id::uuid"
    f" WHERE f.id = 1 AND (d.id IS NULL OR {fleet.MARK_SQL} <> k.mark)"
)
"""The `fleet.Marks` now of those devices the stored answer lists that hold others than in the build's snapshot or have
no row any more (then without a `state`), compared by the database (`fleet.MARK_SQL`, by the devices' primary keys), and
as the last column that mark as JSON text (NULL without a row). It runs after the row is held, so it sees every change
committed before that."""
LAY_SQL = "UPDATE hub.fleet_answer SET moved = %s WHERE id = 1 AND moved IS DISTINCT FROM %s"
"""What an operator changed since the build, beside the stored answer (`fleet_pages.moved`)."""


@dataclass(frozen=True)
class Copy:
    """The stored answer number `seq` built for `built_at` this process read (`Copies`), the same for every reader: its
    bytes and the index the build stored beside them (`fleet_pages.prepared`; without one it is made of `checks`, the
    orgs' own parts of the CI checks). The two name the answer together: the number alone starts again at 0 when the
    row is deleted and written anew, and could then meet the number of this copy with another answer."""

    seq: int
    built_at: datetime
    answer: bytes
    pages: bytes | None
    checks: list[dict[str, Any]] | None

    @cached_property
    def index(self) -> fleet_pages.Index:
        if self.pages is None:
            return fleet_pages.Index.made(self.answer, self.checks or ())
        return fleet_pages.Index(self.answer, self.pages)


class Copies:
    """The copy of the newest stored answer one hub process built (`Builds._built`) or read (`read`): a request reads
    only the number and the `built_at` of the stored answer with the right and takes the bytes from here while both are
    the same (a conditional read, as an HTTP client with its `ETag`), so no request transfers or decodes the answer of
    a build another request of the process read already. The database decides each time: a copy of another number or
    another `built_at` is never served. Also the answer laid over with the changes the database holds beside it
    (`moved`), for the next request that finds the same ones."""

    def __init__(self) -> None:
        self.copy: Copy | None = None
        self._view: tuple[Copy, str | None, fleet_pages.View] | None = None

    def view(self, copy: Copy, moved: str | None) -> fleet_pages.View:
        """The answer of `copy` laid over with `moved`, what an operator changed since its build."""
        found = self._view
        if found is None or found[0] is not copy or found[1] != moved:
            found = self._view = (copy, moved, fleet_pages.View(copy.index, moved))
        return found[2]


@dataclass(frozen=True)
class Stored:
    """The stored answer as one reader may see it: the hub time it was built for, the shared answer with what an
    operator changed since (`moved`, laid over it by `view`; `answer` is its JSON) and the orgs of the reader, whose
    `ci_pulls` it gets."""

    built_at: datetime
    copy: Copy
    copies: Copies
    moved: str | None
    orgs: frozenset[str]

    @property
    def view(self) -> fleet_pages.View:
        return self.copies.view(self.copy, self.moved)

    @property
    def answer(self) -> bytes:
        return self.copy.answer if self.moved is None else self.view.whole()

    @property
    def pulls(self) -> bytes:
        """`ci_pulls` of the reader as JSON."""
        return self.copy.index.pulls(self.orgs)


def read(pool: Any, user: UUID, copies: Copies, asked: fleet_pages.Asked | None = None) -> Stored | None:
    """`403 forbidden` unless the user is a platform admin; else the stored answer for this reader (`READ_SQL`), None
    while none of this release's form (`FORM`) was built, and while what the request `asked` for shows a listed device,
    or a number it moves, that changed since without the change laid over the answer (module docstring,
    `fleet_pages.misses`): that is then known to be wrong, and the next build has it.
    One statement in autocommit on a pooled connection, handed back as it was lent - no `BEGIN`,
    no `COMMIT` beside the request (as `agent_hub.http.nonces.insert_nonce`); the answer's bytes only when `copies`
    holds none of its number and `built_at` (then kept there)."""
    known = kept = copies.copy
    seq, built_at = (None, None) if known is None else (known.seq, known.built_at)
    with pool.connection() as connection:
        connection.autocommit = True
        try:
            row = connection.execute(
                READ_SQL, (user, list(fleet.ADMIN_ROLES), user, seq, built_at), binary=True
            ).fetchone()
        finally:
            if not connection.closed:  # a broken connection is closed, and the pool discards it
                connection.autocommit = False
    if row is None or not row[0]:
        raise HubError("forbidden")
    if row[2] is None:
        return None
    if row[4] is not None:  # another answer than the copy: the database sent its bytes
        answer, pages = (None if value is None else bytes(value) for value in (row[4], row[5]))
        assert answer is not None  # checked above
        known = Copy(int(row[2]), row[3], answer, pages, row[6])
        if copies.copy is kept:  # else the builder stored a newer one meanwhile
            copies.copy = known
    # the database sends the bytes whenever the number or the time built for differs
    if known is None or (known.seq, known.built_at) != (row[2], row[3]):
        raise RuntimeError("fleet: the stored answer came without its bytes")
    if fleet_pages.misses(asked, row[8] or {}):
        return None
    return Stored(row[3], known, copies, row[7], frozenset(str(org) for org in row[1]))


def lay(pool: Any, copies: Copies) -> None:
    """Lay what changed of the devices since the build over the stored answer (module docstring): after the commit of
    the change, in a transaction of its own. Nothing while no answer of this release's form is stored: the next build
    reads the change itself. A process without a copy (the command of a release, `agent_hub.release.cli`) reads the
    bytes first, without the row's lock, so no operator's change waits for their transfer."""
    if copies.copy is None:
        with transaction(pool) as connection:
            if _taken(connection, TAKE_SQL, copies) is None:
                return
    with transaction(pool) as connection:
        known = _taken(connection, HELD_SQL, copies)
        if known is not None:
            _lay(connection, known)


def _taken(connection: Any, statement: str, copies: Copies) -> Copy | None:
    """The stored answer as `statement` (`TAKE_SQL`, `HELD_SQL`) gives it, kept in `copies`; None while none is
    stored."""
    known = kept = copies.copy
    seq, built_at = (None, None) if known is None else (known.seq, known.built_at)
    row = connection.execute(statement, (seq, built_at), binary=True).fetchone()
    if row is None:
        return None
    if row[2] is not None:  # another answer than the copy
        known = Copy(int(row[0]), row[1], bytes(row[2]), bytes(row[3]), None)
        if copies.copy is kept:  # else the builder stored a newer one meanwhile
            copies.copy = known
    assert known is not None  # without a copy the database sends the bytes
    return known


def _lay(connection: Any, copy: Copy) -> None:
    """Compare the devices of the stored answer `copy`, whose row the transaction holds, and store what changed with
    the marks it was made of, which the reads compare with (`READ_SQL`)."""
    rows = connection.execute(CHANGED_SQL).fetchall()
    held = {row[0]: None if row[7] is None else json.loads(row[7]) for row in rows}
    moved = fleet_pages.moved(copy.index, fleet.marks_of(rows), held) if rows else None
    connection.execute(LAY_SQL, (moved, moved))


def store(
    connection: Any, built_at: datetime, body: dict[str, Any], pulls: list[dict[str, Any]], marks: str
) -> Copy | None:
    """Store the answer `body` built for `built_at` (`fleet.overview` without `fleet.CI_PULLS`, which is `pulls`) with
    what its devices held of their `fleet.Marks` in the build's snapshot (`fleet.raw_marks`) and the index of its pages
    (`fleet_pages.prepared`, `STORE_SQL`), and in the same transaction what an operator changed since that snapshot
    (`_lay`). The stored answer as a copy of this process, None without the row."""
    answer, places = fleet.encoded(body)
    pages = fleet_pages.prepared(body, places, pulls)
    with connection.transaction():
        row = connection.execute(STORE_SQL, (built_at, answer, Jsonb(pulls), marks, pages)).fetchone()
        if row is None:
            return None
        copy = Copy(int(row[0]), built_at, answer, pages, None)
        _lay(connection, copy)
    return copy


Build = Callable[[Any, datetime], tuple[dict[str, Any], list[dict[str, Any]]]]
"""A build of the answer on a connection inside its transaction, for the hub time given: the shared answer and the
orgs' own parts of its CI checks (`agent_hub.platform.routes._fleet_build`)."""


Sign = Literal["read", "renew", "none"]
"""What a step of the builder writes first (`Builds._step`): the sign of a read or of the start (`SIGN_SQL`), a renewal
while the answer is kept current (`RENEW_SQL`), or nothing."""


class Builds:
    """The builder of one hub app (`builds_of`, module docstring): one task at a time, started by a reader's `ask` or
    the hub's `start`, each step on the builder's own worker thread."""

    def __init__(self, pool: Any, clock: Callable[[], datetime], build: Build, copies: Copies | None = None) -> None:
        self._pool, self._clock, self._build = pool, clock, build
        self._copies = Copies() if copies is None else copies
        self._asked = False
        self._task: asyncio.Task[None] | None = None
        self._retry_at = 0.0
        self._stopped = False
        self._stepping = False
        self._kept_until = 0.0
        self._woken = asyncio.Event()
        self._hurried = asyncio.Event()
        # the reported changes so far and how many of them a stored build holds and the readers were told of
        self._changes = self._told = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        # one thread of its own, started with the first step: a build never waits for nor takes a thread of the
        # requests (`agent_hub.http.timing.TimedExecutor`), and its statements count under `task fleet_answer`
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent-hub-fleet")
        self._owned_step = timing.owned("task", "fleet_answer", self._step)
        self.began = 0.0
        """When the newest build of this builder took its sign (`time.monotonic`)."""
        self.stored = 0.0
        """The `began` of the newest build this builder stored."""
        self.logged: datetime | None = None
        """The `built_at` of the newest outdated answer logged (`agent_hub.platform.routes.get_fleet`)."""

    def ask(self) -> None:
        """A reader read: a build is due now, and the answer is kept current for `KEEP_SECONDS` from now (module
        docstring). Starts the builder's task unless it runs (on the running event loop)."""
        self._kept_until = time.monotonic() + KEEP_SECONDS
        self._signed()

    def start(self) -> None:
        """The hub starts serving: one build, and no span of renewals (module docstring)."""
        self._signed()

    def idle(self) -> None:
        """Keep the answer current no longer: the span of the last read ends now, and the builder ends after the step
        it is in, once no sign stands (a test that reads no more, `tests/platform/hub/fleet_beat.py`). Callable from
        any thread: the wait for the next renewal ends on the builder's event loop."""
        self._kept_until = 0.0
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._woken.set)

    def keeping(self) -> bool:
        """Whether the span of the last read lasts (`KEEP_SECONDS`)."""
        return time.monotonic() < self._kept_until

    def hurry(self) -> None:
        """A device reported a change, which is committed: while the span of the last read lasts, a build is due at once
        and the readers are told of it (module docstring). Callable from any thread."""
        loop = self._loop
        if self.keeping() and loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._changed)

    def _changed(self) -> None:
        self._changes += 1
        self._hurried.set()
        self._signed()

    def _owes(self) -> bool:
        """A reported change is in no stored build yet, and somebody reads."""
        return self._changes > self._told and self.keeping()

    def _signed(self) -> None:
        self._asked = True
        self._woken.set()
        if self._stopped or (self._task is not None and not self._task.done()):
            return
        self._loop = asyncio.get_running_loop()
        self._task = self._loop.create_task(
            self._run(), name="agent-hub-fleet-build", context=timing.owned_context("task", "fleet_answer")
        )

    async def stop(self) -> None:
        """End the builder (the app's stop, before its pool closes): a step that runs on its worker thread ends first,
        a wait between two steps ends at once; then its thread ends."""
        self._stopped = True
        task = self._task
        if task is not None:
            if not self._stepping:
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._worker.shutdown()  # no step runs any more: the idle thread ends at once

    async def _run(self) -> None:
        """Build while a sign stands, renew it while the span of a read lasts, then end (module docstring); every
        failure is logged with its cause, the answer stored before stays, and the next step comes `TICK_SECONDS`
        later at the earliest."""
        loop = asyncio.get_running_loop()
        while not self._stopped:
            delay = self._retry_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
                continue
            owes, changes = self._owes(), self._changes
            signed, self._asked = self._asked or owes, False
            kind: Sign = "read" if signed else "renew" if self.keeping() else "none"
            self._stepping = True
            try:
                outcome, wait = await loop.run_in_executor(self._worker, self._owned_step, kind, owes)
                if outcome == "built":  # it began after these changes, so it holds them
                    self._told = changes
            except Exception:
                LOG.error("fleet: a build of the answer failed; readers get the answer stored before", exc_info=True)
                outcome, wait = "failed", TICK_SECONDS
            finally:
                self._stepping = False
            # a stop that came during the step ends the loop here, before the next wait begins
            if outcome in ("built", "again") or self._stopped:
                continue
            if outcome == "wait":
                await self._spaced(wait, owes)
                continue
            if outcome == "fresh":
                await self._pause(wait)
                continue
            if outcome in ("busy", "failed"):
                # another process builds and sees the sign, or this build failed: again only for a newer reader, or
                # with the next renewal while the span lasts
                self._retry_at = time.monotonic() + wait
            if not self._asked and not self.keeping():  # nothing on the event loop between this check and the end
                return

    async def _spaced(self, seconds: float, owes: bool) -> None:
        """Wait `seconds` until the next build may begin; a change reported meanwhile ends the wait, since its build may
        begin earlier (`owes`: the wait is already the one of such a build)."""
        if owes:
            await asyncio.sleep(seconds)
            return
        if self._owes():  # reported while the step ran
            return
        self._hurried.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._hurried.wait(), seconds)

    async def _pause(self, seconds: float) -> None:
        """Wait `seconds` for the next renewal, at most until the span ends; a read (`ask`) or `idle` ends it early."""
        left = min(seconds, self._kept_until - time.monotonic())
        if self._asked or left <= 0:
            return
        self._woken.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._woken.wait(), left)

    def _step(self, kind: Sign, owes: bool = False) -> tuple[str, float]:
        """One step of the builder on a pooled connection (on its worker thread): the sign of a read or of the start,
        or a renewal while the span lasts, then under the lock the claim and the build, which comes sooner and tells the
        readers when it `owes` them a reported change (`hurry`); `built`, `wait` (the seconds),
        `fresh` (a renewal found the newest build younger than `REFRESH_SECONDS`: the seconds until it is that old),
        `busy` (another process holds the lock), `failed` (the unlock failed after a claim that found no row:
        `advisory.unlock` closed the connection, so the lock ended with it, and the next step comes after
        `TICK_SECONDS`), `again` (a sign came while the lock was held) or `idle` (no sign)."""
        with self._pool.connection() as connection:
            connection.autocommit = True
            try:
                if kind == "read":
                    connection.execute(SIGN_SQL)
                elif kind == "renew":
                    due = connection.execute(RENEW_SQL, {"refresh": REFRESH_SECONDS}).fetchone()
                    if due is None:  # no row: nobody signed on this database yet
                        connection.execute(SIGN_SQL)
                    elif due[0] > 0:
                        return "fresh", float(due[0])
                locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
                if locked is None or not locked[0]:
                    return "busy", TICK_SECONDS
                try:
                    tick = CHANGE_TICK_SECONDS if owes else TICK_SECONDS
                    found = connection.execute(CLAIM_SQL, {"tick": tick}).fetchone()
                    if found is not None and found[0]:
                        self._built(connection)
                        if owes:
                            _tell(connection)
                        return "built", 0.0
                    if found is not None:
                        return "wait", float(found[1])
                finally:
                    # a failed unlock closes the connection, so the lock never stays on a pooled one
                    released = advisory.unlock(connection, UNLOCK_SQL, (LOCK_KEY,), key=LOCK_KEY, owner=OWNER)
                if not released:
                    return "failed", TICK_SECONDS
                wanted = connection.execute(WANTED_SQL).fetchone()
                return ("again", 0.0) if wanted is not None and wanted[0] else ("idle", 0.0)
            finally:
                if not connection.closed:  # a broken connection is closed, and the pool discards it
                    connection.autocommit = False

    def _built(self, connection: Any) -> None:
        """Build the answer in one snapshot that begins now (`REPEATABLE READ`, read only) and store it, with the
        collector of cycles paused until it is stored (`agent_hub.collector.PAUSE`): a build of a large fleet makes
        hundreds of thousands of objects without a cycle every second, which promoted into the oldest generation
        started full collections of up to 103.4 ms beside the requests (run `tr-054389ad15bc`, task 01a2a672)."""
        began = time.monotonic()
        self.began = began
        now = self._clock()
        with collector.PAUSE:
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                body, pulls = self._build(connection, now)
                marks = fleet.raw_marks(connection, body["devices"])
            copy = store(connection, now, body, pulls, marks)
            del body, pulls  # freed by their counts before the collector runs again
            if copy is not None:
                _ = copy.index  # decoded here, not in the first request
                self._copies.copy = copy
        self.stored = began


def _tell(connection: Any) -> None:
    """Tell every platform admin to read the answer again (`FRAME`); the frame names nothing."""
    for row in connection.execute(READERS_SQL, (list(fleet.ADMIN_ROLES),)).fetchall():
        publish(Audience("user", row[0]), FRAME, {})


_BUILDERS: weakref.WeakSet[Builds] = weakref.WeakSet()
"""The builders of the apps of this process (one; several only in tests), for `changed`."""
_BUILDERS_LOCK = threading.Lock()


def builds_of(state: Any, pool: Any, clock: Callable[[], datetime], build: Build) -> Builds:
    """The builder of the app whose `state` this is (`app.state`), made on first use."""
    builds = getattr(state, "fleet_builds", None)
    if builds is None:
        builds = state.fleet_builds = Builds(pool, clock, build, copies_of(state))
        with _BUILDERS_LOCK:
            _BUILDERS.add(builds)
    return builds


def changed() -> None:
    """A device reported a change the answer shows, after its commit (`agent_hub.platform.signals`): `Builds.hurry` of
    the builders of this process."""
    with _BUILDERS_LOCK:
        builders = list(_BUILDERS)
    for builder in builders:
        builder.hurry()


def copies_of(state: Any) -> Copies:
    """The copy of the stored answer the requests of the app whose `state` this is read (`read`), made on first use."""
    copies = getattr(state, "fleet_copies", None)
    if copies is None:
        copies = state.fleet_copies = Copies()
    return copies


async def stop(state: Any) -> None:
    """End the builder of the app whose `state` this is, if it has one (`Builds.stop`)."""
    builds = getattr(state, "fleet_builds", None)
    if builds is not None:
        await builds.stop()
