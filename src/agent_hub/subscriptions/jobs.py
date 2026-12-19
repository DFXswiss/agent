"""Jobs of the subscriptions area (ADR-027 section 4):

- `subscriptions.prune_history` removes the samples of the course of "net free" older than their retention
  (`agent_hub.subscriptions.history.prune`), every 5 minutes like the monitoring's rollup pass.
- `subscriptions.courses` keeps the stored course of "net free" of every user who read
  `GET /v1/me/subscriptions/summary` lately (ADR-091 section 3c as amended 2026-12-19,
  `agent_hub.subscriptions.course`), every `COURSE_SECONDS`. It decides from what the database holds - the read log's
  rows of the page (`course.readers`), the stored courses and their failures -, never from a write of the route: per
  reader the ranges whose course is missing or whose window moved, and - after one read of the reader's rows for
  their digest (`summary.rows_of`, one short transaction) - those whose rows changed and that are at least
  `course.REFRESH_SECONDS` old (`course.due`). Per range the samples of each counted record and each token file of a
  granted organization in the window of the range (`history.record_rows`, `history.label_rows`: one subscription per
  statement, each in a short transaction of its own), the course of both variants from them
  (`summary.course_charts_of`, with the parts for a reader shown token files; outside every transaction, paced by
  `Pace` so the requests of the hub's process keep their share of the interpreter) and the stored course (one short
  transaction). Every commit is a normal, durable one. Readers are served by their oldest course
  first (none before one); a pass starts no reader after `PASS_SECONDS`, the rest waits for the next pass. A course
  whose computation fails is logged, counted (`course.failed`) and waits before its next try, longer after each
  failure (`course.waited`); the other ranges and readers are computed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from time import monotonic
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import MULTI_AGENT
from agent_hub.jobs import Job
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import course, history, summary
from agent_hub.subscriptions.history import SAMPLE_SECONDS, prune

LOG = logging.getLogger(__name__)
COURSE_SECONDS = 10.0
"""How often the job looks for due courses: a page reads its figures every minute, so the course of a first read is
there before its next read."""
PASS_SECONDS = 8.0
"""A pass starts no further reader after this many seconds."""


def prune_history(context: Any) -> int:
    """One pass on the hub clock; the number of samples removed."""
    with transaction(context.pool) as connection:
        return prune(connection, context.clock())


def _order(reader: course.Reader) -> tuple[int, datetime | None]:
    """A reader without a stored course first, then by the oldest stored course."""
    if len(reader.kept) < len(course.RANGES):
        return (0, None)
    return (1, min(kept.computed_at for kept in reader.kept.values()))


def courses(context: Any) -> int:
    """One pass (module docstring); the number of courses stored."""
    started = monotonic()
    with transaction(context.pool) as connection:
        found = course.readers(connection, context.clock())
        platform = platform_state(connection, context.config.platform_root_key) if found else None
    done = 0
    for reader in sorted(found, key=_order):
        if monotonic() - started >= PASS_SECONDS:
            break
        done += keep(context, reader, platform)
    return done


def keep(context: Any, reader: course.Reader, platform: Any) -> int:
    """The due courses of one reader, computed and stored (module docstring); the number stored."""
    now = context.clock()
    if not course.due(reader, None, now) and not course.stale(reader, now):
        return 0
    programs = context.config.features.enabled(MULTI_AGENT)
    try:
        with transaction(context.pool) as connection:
            rows = summary.rows_of(connection, reader.user, {}, platform, now, programs=programs)
    except Exception:
        # the other readers of the pass are not held up by it; the reader is tried again in the next pass
        LOG.exception("subscriptions.courses: the rows of a reader could not be read; the next pass tries again")
        return 0
    done = 0
    for item in course.due(reader, course.digest(rows.plain), now):
        try:
            compute(context, reader.user, item, rows)
        except Exception:
            # counted and waiting (`course.waited`); the other ranges and readers are not held up by it
            LOG.exception("subscriptions.courses: the course of a range failed; it waits before its next try")
            with transaction(context.pool) as connection:
                course.failed(connection, reader.user, item, context.clock())
            continue
        done += 1
    return done


WORK_SECONDS = 0.002
REST_SECONDS = 0.008
"""How the job shares the interpreter with the requests of the hub's process (`Pace`)."""


class Pace:
    """The job's computation in the hub's process leaves the interpreter to its requests now and then: after
    `WORK_SECONDS` of work it sleeps `REST_SECONDS`, so a request beside it shares the interpreter with it for at most
    about a fifth of the time (the course of 200 subscriptions over 90 days is about a second of work). It paces the
    reads of the records and the token files, the samples built from them and every step of the course. On a work VM
    with 4 cores, 40 requests of 200 subscriptions beside the course of 90 days of samples every 15 minutes took up to
    91.4 ms unpaced and up to 75.6 ms paced (mean 29.2 ms), against up to 27.5 ms alone; with 2 x 30 token files of a
    granted organization as well up to 77.1 ms paced (mean 30.1 ms), against up to 63.8 ms alone. The rest is the
    unpaced read of the rows (`summary.rows_of`), as long as one such request."""

    def __init__(self, clock: Callable[[], float] = monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        self.clock = clock
        self.sleep = sleep
        self.since = clock()

    def __call__(self) -> None:
        if self.clock() - self.since >= WORK_SECONDS:
            self.sleep(REST_SECONDS)
            self.since = self.clock()


def compute(context: Any, user: UUID, found: course.Range, rows: summary.Rows) -> None:
    """The course of one reader and range from the reader's rows, stored (module docstring)."""
    pace = Pace()
    now = context.clock()
    span = course.window(found, now)
    records: list[tuple[Any, ...]] = []
    files: list[list[tuple[Any, ...]]] = []
    with context.pool.connection() as connection:
        for row in rows.plain:
            if row.source in history.RECORD_SOURCES and not summary.unverifiable(row):
                with connection.transaction():
                    records += history.record_rows(connection, row.source, UUID(row.key), user, span)
                pace()
        for org in rows.orgs:
            with connection.transaction():
                labels = history.labels(connection, org)
            samples: list[tuple[Any, ...]] = []
            for label in labels:
                with connection.transaction():
                    samples += history.label_rows(connection, org, label, span)
                pace()
            files.append(samples)
    charts, parts = summary.course_charts_of(rows.plain, records, files, span, now, pace=pace, parts=bool(rows.orgs))
    with transaction(context.pool) as connection:
        course.store(
            connection,
            user,
            found,
            span,
            computed_at=now,
            rows_digest=course.digest(rows.plain),
            charts=charts,
            parts=parts,
        )


JOBS = (
    Job("subscriptions.prune_history", float(SAMPLE_SECONDS), prune_history, initial_delay_seconds=60.0),
    Job("subscriptions.courses", COURSE_SECONDS, courses, initial_delay_seconds=5.0),
)
