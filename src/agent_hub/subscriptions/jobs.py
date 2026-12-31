"""Jobs of the subscriptions area (ADR-027 section 4): `subscriptions.prune_history` removes the samples of the course
of "net free" older than their retention (`agent_hub.subscriptions.history.prune`), every 5 minutes like the
monitoring's rollup pass; `subscriptions.prune_steps` removes, every 5 minutes as well, the steps of the course that
their length no longer keeps, for the next records, `SWEEP_STEPS` steps of a bounded batch of
`agent_hub.subscriptions.steps.prune` per pass, each in its own transaction with a pause after it (a subscription that
is still measured loses them with its next sample already); `subscriptions.fill_steps` writes the
steps of the samples kept before the write path existed, `FILL_STEPS` steps of `agent_hub.subscriptions.steps.fill`
per pass, each in its own transaction with a pause after it (the job runs in the hub's process beside its requests),
then the rows of the newest samples kept before, until its cursor is done - after that a pass reads only the cursor's
row, and until then the course says it is not complete (`history_page.prepared`, ADR-2721);
`subscriptions.fill_gaps` writes, every `GAP_SECONDS`, the steps a request left to it after a gap
(`agent_hub.subscriptions.steps.fill_gap`, migration `20261226092037_subscription_step_gap`), at most `GAP_STEPS`
samples per pass, each in its own transaction with the pause of the backfill after it - with no gap left a pass is one
transaction of two probes; `subscriptions.fill_usage_hours` sums the hours of the token use stored before its trigger
existed (`agent_hub.subscriptions.usagehours`), one hour per transaction, at the first start of this release before the
hub serves a request (`at_start`, as `orgs.fill_member_spans`: no request reads the five-minute rows of a whole week) -
after that a pass reads only its row; `subscriptions.sum_usage_days` sums the token use per hour of the clock into the
day rows of the two bar charts (`agent_hub.subscriptions.usagedays`, ADR-2880): each hour that ended and the late rows,
`DAY_STEPS` steps per source and pass, each in its own transaction with a pause after it, and at every start all that is
not summed, at the first one the whole past, before the hub serves a request (`at_start`, as
`subscriptions.fill_usage_hours`), for at most `DAY_START_SECONDS` - what is left then follows in the passes, and until
then an answer says that it is missing (`prepared`, `usagedays.WHOLE`);
`subscriptions.warm_signatures` makes the signature checks of the stored subscription records before the hub serves its
first request (`at_start`, `agent_hub.jobs.runner.JobRunner.prepare`), again some seconds later and every hour after
(`agent_hub.subscriptions.verdict.warm`, ADR-1191: the access decision and the lists of an organization with both agent
programs full find them made, ADR-1882). It only fills the kept checks, so a failure of it is logged and never stops the
start; `subscriptions.prune_rotations` removes, every 5 minutes, the uploaded records no rotation of an organization's
key can use any more (`agent_hub.subscriptions.orgowned.prune_uploads`). `subscriptions.fill_steps` is no job
`at_start`: it begins behind the first 5 s of the hub (`OFFSET_WINDOW_MIN_SECONDS`), and the hub serves meanwhile.
`subscriptions.check_newest` goes once after each start over the rows of the newest samples
(`agent_hub.subscriptions.steps.check_newest`): a hub of an older release that ran once more on this database, a
rollback, stored samples without them, and deleted samples without their rows.
`subscriptions.outcomes` gives every subscription whose measurement no device reported in time the failure `no_device`
(`agent_hub.subscriptions.outcomes`, ADR-1892 section 6d), so none stays out of the lists.
`subscriptions.addresses` logs every subscription from before that still has no address and tells the owner of
one that needs a person (section 6e), and
`subscriptions.unfinished` removes every record whose login never completed (`agent_hub.subscriptions.unfinished`).
`subscriptions.overview` keeps the figures of each person's subscriptions a small view shows
(`agent_hub.subscriptions.overview`, ADR-4570), so no request and no client computes them."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.jobs.runner import OFFSET_WINDOW_MIN_SECONDS
from agent_hub.notifications.rules import publish_rows
from agent_hub.subscriptions import (
    need,
    orgowned,
    outcomes,
    overview,
    steps,
    unfinished,
    usagedays,
    usagehours,
    verdict,
)
from agent_hub.subscriptions.history import SAMPLE_SECONDS, prune
from agent_hub.usage.outbox import REPORTED

LOG = logging.getLogger("agent_hub")
OUTCOME_SECONDS = 15.0
"""The time between two passes of `subscriptions.outcomes`: how much longer than `outcomes.WAIT` a subscription no
device measures stays out of the lists at most."""
UNFINISHED_SECONDS = 15.0
"""The time between two passes of `subscriptions.unfinished`; the records it removes are in no list before."""
ADDRESS_SECONDS = 3600.0
"""The time between two passes of `subscriptions.addresses`."""
ADDRESS_START_SECONDS = 600.0
"""The first pass after a start of the hub: the measuring devices had their first rounds since."""
UNADDRESSED_NAMED = 500
"""The most records one transaction of a pass names (`UNADDRESSED`); a pass goes on until it named all."""
UNADDRESSED = "SELECT id, kind FROM hub.credential WHERE address_legacy AND id > %s ORDER BY id LIMIT %s"
"""The next records from before without an address, by the partial index `credential_address_legacy`."""
OUTCOME_START_SECONDS = 120.0
"""The first pass after a start of the hub: the devices connect again and measure what has no outcome before the hub
names `no_device` for a record that waited over the restart."""

WARM_SECONDS = 3600.0
"""How often the signature checks are made again after the start: a changed writer key or a check the full cache let go
(`verdict.SIGNED_KEPT`) is made again in the background, not in a request."""
FILL_SECONDS = 10.0
"""The time between two passes of the backfill."""
FILL_STEPS = 20
"""The steps of one pass of the backfill."""
FILL_PAUSE_SECONDS = 0.05
"""The pause after each step of the backfill (as `agent_hub.tasks.kept.PAUSE_SECONDS`)."""
CHECK_STEPS = 50
"""The steps of one pass of the check of the newest rows: with their pauses a pass takes less than half the time a stop
of the hub waits for it (`agent_hub.jobs.runner.STOP_GRACE_SECONDS`)."""
GAP_SECONDS = 5.0
"""The time between two passes of `subscriptions.fill_gaps`: how long at most a step a request left after a gap waits
for its row while no pass is behind."""
GAP_STEPS = 20
"""The samples one pass of `subscriptions.fill_gaps` completes, each in its own transaction."""
SWEEP_STEPS = 20
"""The steps of one pass of `subscriptions.prune_steps` (`StepSweep`), each in its own transaction of at most
`steps.BATCH` records: a pass takes 100 of them, as one transaction did before Review 2 of #3046 at 959f4cd2, and
holds the locks of only one step's batch at a time."""
DAY_SECONDS = 1.0
"""The time between two passes of `sum_usage_days`: short, so a request finds few late rows and hours that are not
summed (ADR-2880). A pass without work reads its two marks and the late rows, and looks up the oldest stored slot of
each source (`usagedays.Source.first`), in case use older than the summed past was written since."""
DAY_START_SECONDS = 30.0
"""How long `start_usage_days` holds up a start at most, so no volume keeps the hub from serving (measured: 12 s for
1.27 million five-minute rows of each source, ADR-2880). The release turns red when a new hub does not answer its health
check, whose limit is set in the hub stack, outside this repository; raise it only with that check."""
DAY_HELD_SECONDS = 0.05
"""The pause of `start_usage_days` before it tries again what somebody holds now: a lock of a push, of a request or of
another hub process, each short."""
DAY_STEPS = 100
"""The steps per source of one pass of `sum_usage_days`, so a pass ends before the hub's stop gives up on it
(`agent_hub.jobs.runner.STOP_GRACE_SECONDS`)."""
DAY_PAUSE_SECONDS = 0.01
"""The pause after each of these steps, about as long as a step takes."""


def prune_history(context: Any) -> int:
    """One pass on the hub clock; the number of samples removed."""
    with transaction(context.pool) as connection:
        return prune(connection, context.clock())


class StepSweep:
    """The job `subscriptions.prune_steps`: one pass of at most `SWEEP_STEPS` steps of `steps.prune`, each in its own
    transaction with the pause of the backfill after it, from where the last step ended (the last record of its batch;
    from the first again once a batch reached the end, which ends the pass). The place lives in the hub's process: after
    a start the sweep begins at the first record again, which removes nothing twice."""

    def __init__(self) -> None:
        self.credential: UUID | None = None

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass on the hub clock; the number of steps removed."""
        removed = 0
        for _ in range(SWEEP_STEPS):
            with transaction(context.pool) as connection:
                found = steps.prune(connection, context.clock(), self.credential)
            self.credential = found.credential
            removed += found.removed
            if found.credential is None:
                break
            sleep(FILL_PAUSE_SECONDS)
        return removed


def fill_steps(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """One pass of the backfill (module docstring): its cursor, which the migration seeds (entered again here only if
    the row is missing), then steps until nothing is left or `FILL_STEPS`, each followed by `sleep` of the pause; the
    number of rows written. Reading the cursor (`steps.FILLED`) takes no lock, so a finished backfill never holds up the
    deletion that locks the cursor (`auth.jobs.USER_ROWS`)."""
    with transaction(context.pool) as connection:
        state = connection.execute(steps.FILLED).fetchone()
        if state is None:
            connection.execute("INSERT INTO hub.subscription_step_fill (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    if state is not None and state[0]:
        return 0
    written = 0
    for _ in range(FILL_STEPS):
        with transaction(context.pool) as connection:
            found = steps.fill(connection, context.clock())
        if found is None:
            break
        written += found
        sleep(FILL_PAUSE_SECONDS)
    return written


class NewestCheck:
    """The job `subscriptions.check_newest`: the check of `steps.check_newest` once after each start of the hub, at most
    `CHECK_STEPS` steps per pass, each in its own transaction with the pause of the backfill after it. The place lives
    in the hub's process; a pass after the end reads nothing. A step that could do nothing now (a push of the device, a
    write of the record's sample or another step runs) ends the pass, and the next one tries again."""

    def __init__(self) -> None:
        self.place = steps.Checked()

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass; the number of rows that were not up to their samples."""
        changed = 0
        for _ in range(CHECK_STEPS):
            if self.place.done:
                break
            with transaction(context.pool) as connection:
                place, found = steps.check_newest(connection, self.place)
            if place == self.place:
                break
            self.place = place
            changed += found
            sleep(FILL_PAUSE_SECONDS)
        return changed


def fill_gaps(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """One pass of `subscriptions.fill_gaps` (module docstring): steps of `steps.fill_gap` until no gap is left or
    `GAP_STEPS`, each in its own transaction and followed by `sleep` of the pause; the number of rows written. The
    steps share the records a request held (`steps.Busy`): the pass goes on past them, the next pass tries them
    again."""
    written = 0
    busy = steps.Busy.none()
    for _ in range(GAP_STEPS):
        with transaction(context.pool) as connection:
            found = steps.fill_gap(connection, busy)
        if found is None:
            break
        written += found
        sleep(FILL_PAUSE_SECONDS)
    return written


def fill_usage_hours(context: Any) -> int:
    """One pass of the back-fill of the token use per hour (module docstring): its row when it is missing, then one hour
    after the other, each in its own transaction, until none is left (at most the hours of `usagehours.SPAN`) or one
    could not be taken now - its reader takes that hour from the five-minute rows until the next pass -; the number of
    hours summed."""
    with transaction(context.pool) as connection:
        left = usagehours.enter(connection, context.clock())
    summed = 0
    while left:
        with transaction(context.pool) as connection:
            left = usagehours.fill(connection)
        if left:
            summed += 1
    return summed


def _sum_days(context: Any, source: usagedays.Source, back: int) -> bool | None:
    """One step of the sums per day in its own transaction (`usagedays.step`), the source's mark first when it is
    missing; None as well when another hub process enters that mark right now."""
    with transaction(context.pool) as connection:
        if not usagedays.enter(connection, source, context.clock()):
            return None
        return usagedays.step(connection, source, context.clock(), back)


def sum_usage_days(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """One pass of the sums per day beside the requests (module docstring): for each source one step after the other
    until none is left, what is left is not free now (the next pass, `DAY_SECONDS` later, tries it again) or
    `DAY_STEPS`, each followed by `sleep` of the pause; the number of steps. A step takes one hour of the past
    (`usagedays.BESIDE_HOURS`), so no request waits long for the processor."""
    done = 0
    for source in usagedays.SOURCES:
        for _ in range(DAY_STEPS):
            if not _sum_days(context, source, usagedays.BESIDE_HOURS):
                break
            done += 1
            sleep(DAY_PAUSE_SECONDS)
    return done


def start_usage_days(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """The pass of the sums per day before the hub serves (module docstring): all that is not summed, the whole past at
    the first start of the release, and what a start that was cut off or `DAY_START_SECONDS` left at a later one. No
    request runs beside it, so it makes no pause after a step. The sources take turns, each from its newest hours back,
    so when the time ends the newest hours of both are summed. A source of which something is not free now keeps its
    turn; when nothing that is left is free, `sleep` of `DAY_HELD_SECONDS` goes before the next try. The number of
    steps."""
    done, ends = 0, time.monotonic() + DAY_START_SECONDS
    left, held = list(usagedays.SOURCES), 0
    while left and time.monotonic() < ends:
        source = left.pop(0)
        moved = _sum_days(context, source, usagedays.BACK_HOURS)
        if moved is False:
            continue
        left.append(source)
        if moved:
            done, held = done + 1, 0
            continue
        held += 1
        if held >= len(left):
            sleep(DAY_HELD_SECONDS)
            held = 0
    return done


class DaySums:
    """The job `subscriptions.sum_usage_days`: the first pass of a hub is the one before it serves
    (`agent_hub.jobs.runner.JobRunner.prepare`, `start_usage_days`), every later one runs beside its requests
    (`sum_usage_days`). A hub is told by its context, which lives as long as it serves."""

    def __init__(self) -> None:
        self.started: Any = None

    def __call__(self, context: Any) -> int:
        """One pass on the hub clock; the number of steps."""
        if self.started is context:
            return sum_usage_days(context)
        self.started = context
        return start_usage_days(context)


def warm_signatures(context: Any) -> int:
    """One pass of `verdict.warm`; the number of records judged."""
    return verdict.warm(lambda: transaction(context.pool), context.config.platform_root_key)


def prune_rotations(context: Any) -> int:
    """Remove the uploaded records of ended rotations (`orgowned.prune_uploads`), one bounded statement per
    transaction until none is left but those of an organization a request holds; the number removed."""
    removed = 0
    while True:
        with transaction(context.pool) as connection:
            found = orgowned.prune_uploads(connection, context.clock())
        removed += found
        if found < orgowned.PRUNE_ROWS:
            return removed


def expire_outcomes(context: Any) -> int:
    """Name the failure `no_device` for every subscription no device reported an outcome of in time
    (`outcomes.expire`), one bounded statement per transaction; the number of records. The failure lists a record, so
    each owner is announced as after a device's report (`REPORTED`, ADR-4753)."""
    ended = 0
    while True:
        with transaction(context.pool) as connection:
            found = outcomes.expire(connection, context.clock())
        for owner in sorted({owner for _record, owner in found}):
            signals.emit(REPORTED, owner_id=owner)
        ended += len(found)
        if len(found) < outcomes.EXPIRED_AT_ONCE:
            return ended


def name_unaddressed(context: Any) -> int:
    """Log the subscriptions from before that still have no address of their owner (ADR-1892 section 6e), by record ID
    and program, never an address: the measuring device stores it with its first round, and what stays here waits for a
    new login, which its owner is asked for once (`need.unlisted`). `UNADDRESSED_NAMED` records per transaction until
    none is left; the number of records."""
    named, after = 0, UUID(int=0)
    while True:
        with transaction(context.pool) as connection:
            found = connection.execute(UNADDRESSED, (after, UNADDRESSED_NAMED)).fetchall()
            told = need.unlisted(connection, context.clock(), [row[0] for row in found]) if found else []
        publish_rows(told, context.pool)
        for record, kind in found:
            LOG.warning("subscription_without_address record=%s kind=%s", record, kind)
        named += len(found)
        if len(found) < UNADDRESSED_NAMED:
            LOG.info("subscriptions_without_address count=%d", named)
            return named
        after = UUID(str(found[-1][0]))


JOBS = (
    Job("subscriptions.addresses", ADDRESS_SECONDS, name_unaddressed, initial_delay_seconds=ADDRESS_START_SECONDS),
    Job("subscriptions.unfinished", UNFINISHED_SECONDS, unfinished.remove, initial_delay_seconds=UNFINISHED_SECONDS),
    Job("subscriptions.outcomes", OUTCOME_SECONDS, expire_outcomes, initial_delay_seconds=OUTCOME_START_SECONDS),
    Job("subscriptions.prune_history", float(SAMPLE_SECONDS), prune_history, initial_delay_seconds=60.0),
    Job("subscriptions.prune_steps", float(SAMPLE_SECONDS), StepSweep(), initial_delay_seconds=90.0),
    Job("subscriptions.fill_steps", FILL_SECONDS, fill_steps, initial_delay_seconds=OFFSET_WINDOW_MIN_SECONDS),
    Job("subscriptions.fill_gaps", GAP_SECONDS, fill_gaps, initial_delay_seconds=GAP_SECONDS),
    # the pass at start of these three has just run, so the first one beside the requests comes 5 s later or more
    Job(
        "subscriptions.fill_usage_hours",
        FILL_SECONDS,
        fill_usage_hours,
        initial_delay_seconds=FILL_SECONDS,
        at_start=True,
    ),
    Job(
        "subscriptions.sum_usage_days",
        DAY_SECONDS,
        DaySums(),
        initial_delay_seconds=OFFSET_WINDOW_MIN_SECONDS,
        at_start=True,
    ),
    Job(
        "subscriptions.warm_signatures",
        WARM_SECONDS,
        warm_signatures,
        initial_delay_seconds=OFFSET_WINDOW_MIN_SECONDS,
        at_start=True,
    ),
    Job("subscriptions.prune_rotations", float(SAMPLE_SECONDS), prune_rotations, initial_delay_seconds=150.0),
    Job("subscriptions.check_newest", FILL_SECONDS, NewestCheck(), initial_delay_seconds=OFFSET_WINDOW_MIN_SECONDS),
    Job(
        "subscriptions.overview",
        overview.INTERVAL_SECONDS,
        overview.Pass(),
        initial_delay_seconds=OFFSET_WINDOW_MIN_SECONDS,
    ),
)
