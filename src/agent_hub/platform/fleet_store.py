"""The stored answer of `GET /v1/platform/fleet` (ADR-1191 sections 4 and 7, migration `20261226085904_fleet_answer`).

The answer of the platform overview is the same for every platform admin; at a large fleet no request reads and writes
it within 100 ms. The hub builds it outside the request and stores it in the one row of `hub.fleet_answer` with the hub
time it was built for (`built_at`); a request reads the stored answer with the right in one statement (`READ_SQL`,
`read`) and never waits for a build, so a reader sees what the database holds and nothing the hub keeps in its memory.

**Only for readers.** A request asks its app's builder for the next build (`Builds.ask`: in memory, no statement in the
request). The builder's task writes the sign `wanted` into the row (`SIGN_SQL`), so the builders of every hub process
see it, and builds while a sign stands; a builder that finds none ends. Without a reader the hub builds nothing.

**One build at a time, at most one a second.** A builder claims the sign (`CLAIM_SQL`) only while it holds the session
advisory lock `LOCK_KEY` on its connection, as the job `release.overview` holds its own (`pg_try_advisory_lock`): never
two builds at once, also across hub processes, and never a wait for the lock - the process that holds it sees the sign
and builds. The claim takes the sign only when the newest build began at least `TICK_SECONDS` before by the database's
clock (else it names how long to wait), so the builds of all processes begin at most once a second. After it gave the
lock back, a builder reads the sign once more (`WANTED_SQL`), so a sign written while it held the lock is never lost.

**Fresh.** A build reads in one snapshot that begins after its claim (`REPEATABLE READ`), so it holds everything
committed before the sign it took. A change is in the answer a reader gets once the build that began after the change
is stored: when a build is running as the change commits, after that build and the next one at the latest. What an
operator changes through the hub - a device's pause, class and retirement - is read with every request in the statement
of the answer and laid over it (`agent_hub.platform.fleet.marked`): whoever made the change sees it in the very next
answer.

Why no job of `agent_hub.jobs.JobRunner`: a job runs every interval in every hub, read or not; a build every second
without a reader took the device's writes beside it over 100 ms (`test_metrics_push_timing`). The builder runs only
while readers read, under the owner `task fleet_answer`, on a connection of the general pool and in a worker thread only
while it builds; between two builds it holds neither.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.platform import fleet

LOG = logging.getLogger("agent_hub.platform")

LOCK_KEY = 1191_0001
"""The session advisory lock a builder holds while it claims and builds (module docstring)."""
TICK_SECONDS = 1.0
"""The builds begin at most once per second, by the database's clock (`CLAIM_SQL`)."""
OUTDATED_SECONDS = 5.0
"""An answer built for a time more than this before the request's is `outdated` in the answer, and logged."""

SIGN_SQL = (
    "INSERT INTO hub.fleet_answer AS f (id, began_at, wanted) VALUES (1, '-infinity', true)"
    " ON CONFLICT (id) DO UPDATE SET wanted = true WHERE NOT f.wanted"
)
"""A reader read: the next build is due (the row is written by the first reader's builder)."""
CLAIM_SQL = (
    "WITH claimed AS (UPDATE hub.fleet_answer SET wanted = false, began_at = clock_timestamp()"
    " WHERE id = 1 AND wanted AND began_at <= clock_timestamp() - make_interval(secs => %(tick)s)"
    " RETURNING true AS claimed, 0::float8 AS wait)"
    " SELECT claimed, wait FROM claimed UNION ALL"
    " SELECT false, greatest(extract(epoch FROM f.began_at + make_interval(secs => %(tick)s) - clock_timestamp())"
    "::float8, 0.001) FROM hub.fleet_answer f WHERE f.id = 1 AND f.wanted AND NOT EXISTS (SELECT 1 FROM claimed)"
)
"""Take the sign and note the build's beginning when the newest build began at least `tick` seconds ago: one row,
whether this build may begin and else the seconds to wait while the last one began too recently; no row when no reader
asked."""
WANTED_SQL = "SELECT wanted FROM hub.fleet_answer WHERE id = 1"
"""Whether a reader asked since the newest build began (no row: none ever asked)."""
STORE_SQL = "UPDATE hub.fleet_answer SET built_at = %s, overview = %s, checks = %s, marks = %s WHERE id = 1"
"""The newest answer built, in the place of the one before."""
READ_SQL = (
    "SELECT r.admin, r.orgs, f.built_at, f.overview, f.checks, f.marks, m.ids, m.states, m.at, m.by, m.reasons,"
    " m.releases, m.classes"
    f" FROM (SELECT EXISTS (SELECT 1 FROM hub.platform_role WHERE {fleet.ADMIN_WHERE}) AS admin,"
    f" ARRAY({fleet.READER_ORGS_SQL}) AS orgs) r"
    " LEFT JOIN hub.fleet_answer f ON r.admin AND f.id = 1 AND f.overview IS NOT NULL"
    " LEFT JOIN LATERAL (SELECT array_agg(d.id::text) AS ids, array_agg(d.state::text) AS states,"
    " array_agg(d.placement_paused_at) AS at, array_agg(d.placement_paused_by) AS by,"
    " array_agg(d.placement_pause_reason::text) AS reasons, array_agg(d.placement_paused_release::text) AS releases,"
    " array_agg(d.vm_class::text) AS classes FROM hub.device d"
    " WHERE d.id IN (SELECT k::uuid FROM jsonb_object_keys(f.marks) AS k)) m ON true"
)
"""The right (`fleet.is_admin`), the orgs the reader is an active member of (`fleet.READER_ORGS_SQL`, for
`fleet.ci_pulls_for`) and, only for a platform admin, the stored answer with what its listed devices hold now of the
fields an operator changes through the hub (`fleet.MARK_COLUMNS`, by their primary keys): one statement, one row."""


@dataclass(frozen=True)
class Stored:
    """The stored answer as one reader may see it: the hub time it was built for, the shared answer (JSON, with what
    the database holds now of the devices' `fleet.Marks`), the orgs' own parts of its CI checks and the orgs the reader
    is an active member of."""

    built_at: datetime
    answer: bytes
    pulls: list[dict[str, Any]]
    orgs: list[str]


def read(pool: Any, user: UUID) -> Stored | None:
    """`403 forbidden` unless the user is a platform admin; else the stored answer for this reader (`READ_SQL`), None
    while none was built. One statement in autocommit on a pooled connection, handed back as it was lent - no `BEGIN`,
    no `COMMIT` beside the request (as `agent_hub.http.nonces.insert_nonce`); the answer in the binary format (its bytes
    as stored). When a device it lists shows no longer what the database holds of its `Marks`, the answer is written
    again with them (`fleet.marked`)."""
    with pool.connection() as connection:
        connection.autocommit = True
        try:
            row = connection.execute(READ_SQL, (user, list(fleet.ADMIN_ROLES), user), binary=True).fetchone()
        finally:
            if not connection.closed:  # a broken connection is closed, and the pool discards it
                connection.autocommit = False
    if row is None or not row[0]:
        raise HubError("forbidden")
    orgs = [str(org) for org in row[1]]
    if row[3] is None:
        return None
    answer = row[3] if isinstance(row[3], bytes) else bytes(row[3])
    marks = fleet.marks_of(zip(*(column or () for column in row[6:13]), strict=True))
    if not fleet.unchanged(row[5], marks):
        body = fleet.marked(json.loads(answer), marks)
        if body is not None:
            answer = fleet.encode(body)
    return Stored(row[2], answer, list(row[4]), orgs)


def store(connection: Any, built_at: datetime, body: dict[str, Any], pulls: list[dict[str, Any]]) -> None:
    """Store the answer `body` built for `built_at` (`fleet.overview` without `fleet.CI_PULLS`, which is `pulls`) with
    what its devices show of their `fleet.Marks` (`STORE_SQL`)."""
    marks = fleet.shown_marks(body["devices"])
    connection.execute(STORE_SQL, (built_at, fleet.encode(body), Jsonb(pulls), Jsonb(marks)))


Build = Callable[[Any, datetime], tuple[dict[str, Any], list[dict[str, Any]]]]
"""A build of the answer on a connection inside its transaction, for the hub time given: the shared answer and the
orgs' own parts of its CI checks (`agent_hub.platform.routes._fleet_build`)."""


class Builds:
    """The builder of one hub app (`builds_of`, module docstring): one task at a time, started by a reader's `ask`."""

    def __init__(self, pool: Any, clock: Callable[[], datetime], build: Build) -> None:
        self._pool, self._clock, self._build = pool, clock, build
        self._asked = False
        self._task: asyncio.Task[None] | None = None
        self._retry_at = 0.0
        self._stopped = False
        self._stepping = False
        self.began = 0.0
        """When the newest build of this builder took its sign (`time.monotonic`)."""
        self.stored = 0.0
        """The `began` of the newest build this builder stored."""
        self.logged: datetime | None = None
        """The `built_at` of the newest outdated answer logged (`agent_hub.platform.routes.get_fleet`)."""

    def ask(self) -> None:
        """A reader read: a build is due. Starts the builder's task unless it runs (on the running event loop)."""
        self._asked = True
        if self._stopped or (self._task is not None and not self._task.done()):
            return
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name="agent-hub-fleet-build", context=timing.owned_context("task", "fleet_answer")
        )

    async def stop(self) -> None:
        """End the builder (the app's stop, before its pool closes): a step that runs in its worker thread ends first,
        a wait between two steps ends at once."""
        self._stopped = True
        task = self._task
        if task is None:
            return
        if not self._stepping:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _run(self) -> None:
        """Build while a sign stands, then end (module docstring); every failure is logged with its cause, and the
        answer stored before stays."""
        while not self._stopped:
            delay = self._retry_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            signed, self._asked = self._asked, False
            self._stepping = True
            try:
                outcome, wait = await asyncio.to_thread(self._step, signed)
            except Exception:
                LOG.error("fleet: a build of the answer failed; readers get the answer stored before", exc_info=True)
                outcome, wait = "failed", TICK_SECONDS
            finally:
                self._stepping = False
            if outcome in ("built", "again"):
                continue
            if outcome == "wait":
                await asyncio.sleep(wait)
                continue
            if outcome in ("busy", "failed"):
                # another process builds and sees the sign, or this build failed: again only for a newer reader
                self._retry_at = time.monotonic() + wait
            if not self._asked:  # nothing on the event loop between this check and the end: no ask is lost
                return

    def _step(self, signed: bool) -> tuple[str, float]:
        """One step of the builder on a pooled connection (in a worker thread): the reader's sign when one asked, then
        under the lock the claim and the build; `built`, `wait` (the seconds), `busy` (another process holds the lock),
        `again` (a sign came while the lock was held) or `idle` (no sign)."""
        with self._pool.connection() as connection:
            connection.autocommit = True
            try:
                if signed:
                    connection.execute(SIGN_SQL)
                locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
                if locked is None or not locked[0]:
                    return "busy", TICK_SECONDS
                try:
                    found = connection.execute(CLAIM_SQL, {"tick": TICK_SECONDS}).fetchone()
                    if found is not None and found[0]:
                        self._built(connection)
                        return "built", 0.0
                    if found is not None:
                        return "wait", float(found[1])
                finally:
                    connection.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
                wanted = connection.execute(WANTED_SQL).fetchone()
                return ("again", 0.0) if wanted is not None and wanted[0] else ("idle", 0.0)
            finally:
                if not connection.closed:  # a broken connection is closed, and the pool discards it
                    connection.autocommit = False

    def _built(self, connection: Any) -> None:
        """Build the answer in one snapshot that begins now (`REPEATABLE READ`, read only) and store it."""
        began = time.monotonic()
        self.began = began
        now = self._clock()
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            body, pulls = self._build(connection, now)
        store(connection, now, body, pulls)
        self.stored = began


def builds_of(state: Any, pool: Any, clock: Callable[[], datetime], build: Build) -> Builds:
    """The builder of the app whose `state` this is (`app.state`), made on first use."""
    builds = getattr(state, "fleet_builds", None)
    if builds is None:
        builds = state.fleet_builds = Builds(pool, clock, build)
    return builds


async def stop(state: Any) -> None:
    """End the builder of the app whose `state` this is, if it has one (`Builds.stop`)."""
    builds = getattr(state, "fleet_builds", None)
    if builds is not None:
        await builds.stop()
