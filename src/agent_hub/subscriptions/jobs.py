"""Jobs of the subscriptions area (ADR-027 section 4):

- `subscriptions.prune_history` removes the samples of the course of "net free" older than their retention
  (`agent_hub.subscriptions.history.prune`), every 5 minutes like the monitoring's rollup pass.
- `subscriptions.courses` computes the course of "net free" that reads of `GET /v1/me/subscriptions/summary` asked for
  (ADR-091 section 3c as amended 2026-12-19, `agent_hub.subscriptions.course`), every `COURSE_SECONDS`: per ask, oldest
  first, the rows of its user with the keys of the names the ask carries (`summary.rows_of`, one short transaction),
  the samples of each counted record and each token file of a granted organization in the window of its range at the
  time of the computation (`history.record_rows`, `history.label_rows`: one subscription per statement, each in a
  short transaction of its own), the course of both variants from them (`summary.course_charts_of`, outside every
  transaction, paced by `Pace` so the requests of the hub's process keep their share of the interpreter) and the stored
  course with the ask marked handled (one short transaction). A pass takes at most
  `ASKS_PER_PASS` asks and starts none after `PASS_SECONDS`; the rest waits for the next pass. An ask whose
  computation fails is logged and stays due, waits before its next try (`course.failed`, longer after each failure)
  and comes after the asks that did not fail; the asks after it are computed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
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
"""How often the job looks for asks: a page reads its figures every minute, so an ask is computed before its next
read."""
PASS_SECONDS = 8.0
"""A pass starts no further ask after this many seconds."""
ASKS_PER_PASS = 50


def prune_history(context: Any) -> int:
    """One pass on the hub clock; the number of samples removed."""
    with transaction(context.pool) as connection:
        return prune(connection, context.clock())


def courses(context: Any) -> int:
    """One pass (module docstring); the number of courses stored."""
    started = monotonic()
    with transaction(context.pool) as connection:
        asks = course.due(connection, ASKS_PER_PASS, context.clock())
        platform = platform_state(connection, context.config.platform_root_key) if asks else None
    done = 0
    for ask in asks:
        if monotonic() - started >= PASS_SECONDS:
            break
        try:
            compute(context, ask, platform)
        except Exception:
            # the ask stays due, waits before its next try and comes after the asks that did not fail
            # (`course.DUE`); the asks after it in this pass are not held up by it
            LOG.exception("subscriptions.courses: the course of an ask failed; it stays due and waits")
            with transaction(context.pool) as connection:
                course.failed(connection, ask, context.clock())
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


def compute(context: Any, ask: course.Ask, platform: Any) -> None:
    """The course of one ask, stored (module docstring)."""
    pace = Pace()
    now = context.clock()
    span = course.window(ask.range, now)
    programs = context.config.features.enabled(MULTI_AGENT)
    with transaction(context.pool) as connection:
        rows, orgs = summary.rows_of(connection, ask.user, ask.names, platform, now, programs=programs)
    records: list[tuple[Any, ...]] = []
    files: list[list[tuple[Any, ...]]] = []
    with context.pool.connection() as connection:
        for row in rows:
            if row.source in history.RECORD_SOURCES and not summary.unverifiable(row):
                with connection.transaction():
                    records += history.record_rows(connection, row.source, UUID(row.key), ask.user, span)
                pace()
        for org in orgs:
            with connection.transaction():
                labels = history.labels(connection, org)
            found: list[tuple[Any, ...]] = []
            for label in labels:
                with connection.transaction():
                    found += history.label_rows(connection, org, label, span)
                pace()
            files.append(found)
    charts = summary.course_charts_of(rows, records, files, span, now, pace=pace)
    with transaction(context.pool) as connection:
        course.store(connection, ask, span, computed_at=now, rows_digest=course.digest(rows), charts=charts)


JOBS = (
    Job("subscriptions.prune_history", float(SAMPLE_SECONDS), prune_history, initial_delay_seconds=60.0),
    Job("subscriptions.courses", COURSE_SECONDS, courses, initial_delay_seconds=5.0),
)
