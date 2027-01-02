"""The job `records.outside_read`: the hub's own read of the pull requests outside the core repositories
(`agent_hub.records.outside_read`), apart from the reader's other work (#5878).

Ready and the merge of such a pull request need a read younger than `outside_ready.FRESH` (three minutes), and a review
record waits as long for the head it names. As a late step of the pass of `pulls.read` that read waited for every build
and every queued read before it, and a hold of the budget in any of them ended the pass before the read began, so a pull
request could stay unread for as long as the others kept the reader busy.

- It reads with a client of its own on an event loop of its own, but under the reader's rate guard (`_client`): both
  spend one budget, and while the guard holds the reader this job reads nothing either. Nothing else of the reader's
  pass decides over it.
- It takes the scope of the reader, which the job `pulls.read` keeps current, and does nothing before the reader has its
  client.
- Its bounds are those of the read: at most `outside_read.PER_PASS` rows a pass, `outside_read.HOUR_MAX` an hour, one
  row once a minute.
- **No due row waits for its timer** (KONZEPT E-105). Whoever makes a row due wakes the job after the commit
  (`outside.wake_read`), and each pass asks for the next one when the next row falls due (`outside_read.next_due`,
  `agent_hub.jobs.next_pass`), at once while more are due than one pass reads. `INTERVAL_SECONDS` is the safety net for
  a change nobody announced, and `SPACING_SECONDS` makes one pass of a burst of wakes.
- **A pass that reads nothing although the hub acts says why** (`Skips`): `client` (no reader with a client yet),
  `hold` (the rate guard, before or during the pass), `scope` or `budget` (`outside_read.skipped`). None of them is an
  event of the database, so the job looks again after `SPACING_SECONDS`, from memory and without a statement, as the
  reader's own pass did. The first skipped pass of a reason is logged at once; while the same reason lasts, one line
  every `SAY_SECONDS` counts the passes, and the first pass that reads again logs how many were skipped. So no skipped
  pass is missing in the log, and a hold of an hour does not write 3600 lines.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agent_hub import github_access
from agent_hub.jobs import Job, next_pass
from agent_hub.pulls import etag_figures, reader
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, named
from agent_hub.records import outside, outside_merge, outside_read

LOG = logging.getLogger("agent_hub.records")
NAME = outside.READ_JOB
INTERVAL_SECONDS = 30.0
"""The safety net (module docstring): no due row waits for it."""
SPACING_SECONDS = 1.0
"""The least time between the beginnings of two passes, and the wait after a skipped one (module docstring)."""
FIRST_SECONDS = 5.0
"""The wait before the first pass of a process, in which the reader gets its client; a wake ends it."""
SAY_SECONDS = 60.0
"""How often a reason that lasts is logged again (module docstring)."""


@dataclass
class Skips:
    """The passes skipped in a row for one reason and what the log said of them."""

    reason: str | None = None
    passes: int = 0
    said_at: datetime | None = None

    def skip(self, reason: str, now: datetime) -> None:
        """One more skipped pass: logged when its reason is new, else every `SAY_SECONDS`."""
        if reason != self.reason:
            self.end()
            self.reason = reason
        self.passes += 1
        if self.said_at is None or now - self.said_at >= timedelta(seconds=SAY_SECONDS):
            self.said_at = now
            LOG.info("records.outside_read skipped: %s, %d passes", reason, self.passes)

    def end(self) -> None:
        """A pass reads again, or is skipped for another reason."""
        if self.reason is not None:
            LOG.info("records.outside_read no longer skipped: %s, %d passes", self.reason, self.passes)
        self.reason, self.passes, self.said_at = None, 0, None


@dataclass
class Lane:
    """What the job keeps in this process: its client and event loop, made with its first read, and its skips."""

    app: GitHubApp | None = None
    loop: asyncio.AbstractEventLoop | None = None
    skips: Skips = field(default_factory=Skips)


LANE = Lane()


def _client(context: Any, found: GitHubApp) -> GitHubApp | None:
    """The job's own client, bound to what the installation reaches, under the guard of the reader's client `found`
    (tied again on every pass: the reader may get a new one)."""
    if LANE.app is None:
        LANE.app = named(github_access.client_for(context.config, outside=True), etag_figures.OUTSIDE)
    if LANE.app is not None:
        LANE.app.guard = found.guard
    return LANE.app


def _skipped(reason: str, now: datetime) -> int:
    """A pass that reads nothing for `reason`: counted, and looked at again soon (module docstring)."""
    LANE.skips.skip(reason, now)
    next_pass(NAME, SPACING_SECONDS)
    return 0


def run(context: Any) -> int:
    """One pass (module docstring); the number of rows read. Off, it reads, writes and logs nothing."""
    if not outside_read.acting_in(context):
        return 0
    now, found = context.clock(), reader.current()
    app = None if found is None or found.app is None else _client(context, found.app)
    if found is None or app is None:
        return _skipped("client", now)
    held = app.guard.paused_until(now.timestamp()) is not None
    reason = "hold" if held else outside_read.skipped(found.scope, outside_read.BUDGET, now)
    if reason is not None:
        return _skipped(reason, now)
    if LANE.loop is None:
        LANE.loop = asyncio.new_event_loop()
    try:
        # each read also says of a finished head without any check why the hub does not merge it
        read = outside_read.read_due(context, app, found.scope, outside_read.BUDGET, after=outside_merge.unchecked)
        done = LANE.loop.run_until_complete(read)
    except GitHubAppError:  # only a hold leaves the read (`outside_read.HOLDING`); what it did not reach stays due
        return _skipped("hold", now)
    LANE.skips.end()
    now = context.clock()
    due = outside_read.next_due(context, found.scope, now, now + timedelta(seconds=INTERVAL_SECONDS))
    next_pass(NAME, (due - now).total_seconds())
    return done


JOBS = (Job(NAME, INTERVAL_SECONDS, run, FIRST_SECONDS, wakeable=True, spacing_seconds=SPACING_SECONDS),)
