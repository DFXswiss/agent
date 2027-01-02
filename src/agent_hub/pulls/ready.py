"""The job `pulls.ready`: the facts of auto-merge by the event, beside the reader (ADR-2939).

The reader (`agent_hub.pulls.reader`) builds the facts of the due pull requests one after the other inside its pass, on
one connection, together with every other read of GitHub.
On 2026-12-26 the facts of a finished pull request (DFXswiss/app#2444) thus stayed older than its last check for more
than ten minutes: every push to a base makes the facts of all of its open pull requests old at once.

This job builds only what a merge waits for (`hubfacts.READY_RANK`: a live merge request, a finished pull request, a
moved head, a head with a clean Review 1, a draft whose ordered Ready waits for its facts),
the ones an event just named first (`agent_hub.pulls.told`), several at a
time, and decides each of them right after its build (`hubfacts.build_told`).
An event begins its pass at once (`agent_hub.jobs.wake`); its interval is only the net below.
While nothing of these is due it builds a few overdue facts of any other open pull request, a draft included, so all of
them stay within `hubfacts.BOUND_S` (`hubfacts.OVERDUE_PER_CALL`), but none while the budget is below `RESERVE`.

Not every event is a build (ADR-2939, amendment of 2027-01-02): while the checks of a head run, every step of each of
them names its pull requests, and a pull request of which nothing else changed since its last build is built at most
once in `pendingwait.WAIT_S` (`hubfacts._waits`). The end of the checks and of the light checks among them, a failed
check, an ordered Ready and every other change are built at once as before. No merge, no Ready and no order of a review
takes the facts that stay meanwhile (`hubfacts.current`), and what the hub shows of them follows the newest step of a
check by up to that long plus the queue and the build.

Before the builds each pass reads the merge bases the light checks of the hub's own queue wait for, one small request
per head, also below the reserve (`agent_hub.pulls.mergebase`): `cicontrol.plan` wakes the job when it queues them.

- It reads GitHub with a client of its own on an event loop of its own, but with the reader's rate guard: both spend
  one budget, and while the guard holds the reader this job builds nothing, too.
- It asks for the repositories the reader reads (`Reader.permitted`), and does nothing before the reader has its client.
- A build the budget refuses ends the pass; the pull requests stay due.
- While less than `RESERVE` is left in any live window of the installation - of either REST budget (`core`, two by
  endpoint family, ADR-1914) or of GraphQL (`RateGuard.left_below`) - it builds only the pull requests with a live merge
  request, the open release pull request (`hubfacts._RELEASE`, ADR-1821 section 15), the ones whose ordered Ready
  waits for these facts (`hubfacts._ORDERED`), or with the clean reviews their
  base needs, no failed check and no conflict (`hubfacts._AWAITED`), and nothing once the guard pauses: these budgets
  are the ones the sessions' operations spend as well. One whose checks still run is among them: the hub's row does
  not say whether a check that runs is one the merge needs.
  On 2026-12-26 from 23:00 to 23:17 UTC the job alone sent 4,681 counted requests of the 7,850 of the
  hour, and the quota had been spent before the end of every hour since the job's release at 19:28 UTC. Until
  2026-12-27 it built nothing at all below the reserve and left these to the reader, which did not renew them in time:
  finished pull requests waited without fresh facts (DFXswiss/packages#423).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import etag_figures, mergebase, reader, store, told
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, named

LOG = logging.getLogger("agent_hub.pulls")
INTERVAL_SECONDS = 5.0
"""The period without an event: the net for one that was lost."""
GATHER_SECONDS = 0.2
"""How long a pass waits before it asks what is due: the deliveries of one change arrive together."""


RESERVE = 0.5
"""The share of each quota below which the job builds only what is reviewed or asked to merge (module docstring)."""


class _Lane:
    """The client and the event loop of the job in this process, made with its first build."""

    app: GitHubApp | None = None
    loop: asyncio.AbstractEventLoop | None = None


def _client(context: Any, found: reader.Reader) -> GitHubApp | None:
    """The job's own client under the reader's guard (tied again on every pass: the reader may get a new one)."""
    if _Lane.app is None:
        _Lane.app = named(github_access.client_for(context.config, parallel=True), etag_figures.READY)
    if _Lane.app is not None and found.app is not None:
        _Lane.app.guard = found.app.guard
    return _Lane.app


def run(context: Any) -> int:
    """One pass (module docstring); the number of builds kept."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415 - auto-merge imports the pulls area

    found = reader.current()
    if found is None or found.app is None:
        return 0
    now = context.clock().timestamp()
    if found.app.guard.paused_until(now) is not None:
        return 0
    scarce = found.app.guard.left_below(RESERVE, now)
    app = _client(context, found)
    if app is None:
        return 0
    time.sleep(GATHER_SECONDS)
    with transaction(context.pool) as connection:
        repos = {repo.id: repo.org_id for repo in store.listed(connection) if found.permitted(repo)}
    if _Lane.loop is None:
        _Lane.loop = asyncio.new_event_loop()
    try:
        _Lane.loop.run_until_complete(mergebase.read_due(context, app, list(repos)))
        return _Lane.loop.run_until_complete(hubfacts.build_told(context, app, repos, scarce=scarce))
    except GitHubAppError as error:
        if error.code not in reader.HOLDING:
            raise
        LOG.info("pulls.ready held: %s", error.code)
        return 0


JOB = Job(told.JOB, INTERVAL_SECONDS, run, initial_delay_seconds=INTERVAL_SECONDS, wakeable=True)
