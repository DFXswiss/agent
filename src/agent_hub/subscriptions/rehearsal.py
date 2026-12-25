"""The reads of `GET /v1/me/subscriptions/summary` made once at the hub's start, before it lends a connection
(ADR-2721, ADR-1191; run by `agent_hub.db.pool.Rehearsed`).

A database server that just started holds no page of the hub's tables, and after a restart of the machine neither does
its operating system: the first requests waited for the disk, some of them longer than 100 ms, also in statements that
read four pages (docs/platform/hub-call-inventory/F-PR2469.md). `Rehearsal` reads what those requests read, with their
own statements, each a transaction of its own and as small as a request's:

1. the head of the audit chain, which the record of a read extends, the records of reads that wait for their place in it
   (`agent_hub.audit.readwait`) and the state of the backfill of the prepared rows;
2. per person with a live browser session, `PEOPLE` of them at most: the keys of the sessions, the nonces of each key,
   the verified platform state, the holds of the urgency rule and the rows of the summary (`summary.read` without a
   span);
3. the prepared rows of the course of every subscription and every token file, in the four step lengths the tables keep
   (`stepcourse.record_parts`, `stepcourse.file_parts`), `PAGE` of them per statement.

It ends after `LIMIT_SECONDS` at the latest, so a hub never waits longer for it; what it did not reach, the requests
read. It changes nothing and keeps nothing."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.auth.keys import SESSION_KEY
from agent_hub.clock import Clock
from agent_hub.config import HubConfig
from agent_hub.features import MULTI_AGENT, URGENCY_QUOTA_PAUSE
from agent_hub.orgs.logs import StoredLogInvalid, platform_state
from agent_hub.subscriptions import history, stepcourse, steps, summary
from agent_hub.urgency import store as urgency

LOG = logging.getLogger("agent_hub.subscriptions")
Connection = psycopg.Connection[Any]
LIMIT_SECONDS = 10.0
"""The longest the rehearsal runs, checked between its transactions."""
PAGE = 5
"""The subscriptions one statement of the course reads: half of a request's page, as every read is cold here."""
PEOPLE = 100
"""The persons with a live browser session it reads for."""
SESSIONS = 10
"""The live browser sessions of one person it reads, the one that expires last first."""
NEXT_PERSON = (
    "SELECT s.user_id FROM hub.browser_session s WHERE s.ended_at IS NULL AND s.user_id > %s ORDER BY s.user_id LIMIT 1"
)
"""The next person with a session that was not ended: one probe of the index `browser_session_live`, however many
expired sessions the table keeps (the hub deletes none, E-66)."""
LIVE = (
    "SELECT s.key_id FROM hub.browser_session s WHERE s.user_id = %s AND s.ended_at IS NULL AND s.expires_at > %s"
    " ORDER BY s.expires_at DESC LIMIT %s"
)
"""The live sessions of one person, one range of the same index."""
NONCES = "SELECT count(*) FROM hub.request_nonce WHERE key_id = %s"
AUDIT_HEAD = "SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1"
READ_WAIT = "SELECT max(id) FROM hub.audit_read_wait WHERE chained_seq IS NULL"
RECORDS = (
    "SELECT n.credential_id FROM hub.subscription_newest n WHERE n.credential_id > %s"
    " GROUP BY n.credential_id ORDER BY n.credential_id LIMIT %s"
)
FILES = (
    "SELECT n.device_id, n.label FROM hub.operator_newest n WHERE (n.device_id, n.label) > (%s, %s)"
    " GROUP BY n.device_id, n.label ORDER BY n.device_id, n.label LIMIT %s"
)


class Rehearsal:
    """The reads of the module docstring with the hub's configuration and clock."""

    def __init__(self, config: HubConfig, clock: Clock, *, limit: float = LIMIT_SECONDS) -> None:
        self.config = config
        self.clock = clock
        self.limit = limit

    def __call__(self, connection: Connection) -> None:
        end = time.monotonic() + self.limit
        now = self.clock()

        def left() -> bool:
            return time.monotonic() < end

        complete = self._people(connection, now, left) and self._course(connection, now, left)
        if not complete:
            LOG.warning("the rehearsal of the summary's reads ended at its limit of %.0f s", self.limit)

    def _people(self, connection: Connection, now: datetime, left: Callable[[], bool]) -> bool:
        with connection.transaction():
            connection.execute(AUDIT_HEAD).fetchone()
            connection.execute(READ_WAIT).fetchone()
            connection.execute(steps.FILLED).fetchone()
        person, read = steps.NIL, 0
        while read < PEOPLE:
            if not left():
                return False
            with connection.transaction():
                found = connection.execute(NEXT_PERSON, (person,)).fetchone()
                if found is None:
                    break
                person = found[0]
                keys = connection.execute(LIVE, (person, now, SESSIONS)).fetchall()
                for key in keys:
                    connection.execute(SESSION_KEY, key).fetchone()
                    connection.execute(NONCES, key).fetchone()
                if keys:
                    read += 1
                    self._rows(connection, person, now)
        return True

    def _rows(self, connection: Connection, user: UUID, now: datetime) -> None:
        """The reads of the summary's route without a course (`agent_hub.subscriptions.routes`)."""
        features = self.config.features
        try:
            platform = platform_state(connection, self.config.platform_root_key)
        except StoredLogInvalid:  # a log that does not verify: the requests answer it (`warm_platform_state`)
            return
        if features.enabled(URGENCY_QUOTA_PAUSE):
            urgency.summary_holds(connection, user, now)
        summary.read(connection, user, summary.Query({}, None), platform, now, programs=features.enabled(MULTI_AGENT))

    def _course(self, connection: Connection, now: datetime, left: Callable[[], bool]) -> bool:
        spans = [
            stepcourse.held(history.Query(steps.kept_from(length, now), now, length), now) for length in steps.STEPS
        ]
        grids = [stepcourse.grid(span, now) for span in spans]
        record = steps.NIL
        while True:
            if not left():
                return False
            with connection.transaction():
                ids = [row[0] for row in connection.execute(RECORDS, (record, PAGE))]
            if not ids:
                break
            for span, grid in zip(spans, grids, strict=True):
                with connection.transaction():
                    stepcourse.record_parts(connection, span, grid, ids, [None] * len(ids))
            record = ids[-1]
        file: tuple[UUID, str] = (steps.NIL, "")
        while True:
            if not left():
                return False
            with connection.transaction():
                pairs = [(row[0], row[1]) for row in connection.execute(FILES, (*file, PAGE))]
            if not pairs:
                return True
            for span, grid in zip(spans, grids, strict=True):
                with connection.transaction():
                    stepcourse.file_parts(connection, span, grid, pairs)
            file = pairs[-1]
