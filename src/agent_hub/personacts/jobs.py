"""The jobs of the acts of a person on GitHub (ADR-3726):

- `personacts.rights` every `RIGHTS_SECONDS` reads the role GitHub gives each named account in the repositories of the
  App's organization (`rights.run_pass`), with the hub's reader App under its rate guard and its installation's scope;
  one hub process at a time. Without an App client it reads nothing, and every right ages out (`rights.MAX_AGE`).
- `personacts.settle` every `SETTLE_SECONDS` ends the merge requests of releases a person's account merges, the acts
  nobody answered and the rights that became too old (`settle`).
- `personacts.offers` every `offers.INTERVAL_SECONDS` stores what the pages offer each kind of person (`offers`).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.automerge.hubfacts import AppRead
from agent_hub.db import advisory
from agent_hub.jobs import Job
from agent_hub.personacts import offers, rights, settle
from agent_hub.pulls.github_app import GitHubApp
from agent_hub.pulls.reader import app_of as reader_app_of

LOG = logging.getLogger("agent_hub.personacts")
RIGHTS_SECONDS = 120.0
SETTLE_SECONDS = 10.0
LOCK_KEY = 3726_0001


@dataclass
class _Process:
    """The App client, its scope and the event loop of this hub process (as `release.overview` keeps its own)."""

    app: GitHubApp | None = None
    scope: github_access.Scope | None = None
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)
    tried: dict[UUID, datetime] = field(default_factory=dict)


PROCESS = _Process()


def app_of(context: Any) -> GitHubApp | None:
    """The reader App client of this process; asked again until the one App's key arrived."""
    if PROCESS.app is None and getattr(context.config, "dfx_app", None) is not None:
        PROCESS.app = reader_app_of(context.config)
        PROCESS.scope = github_access.scope_of(context)
    return PROCESS.app


def collect(context: Any) -> int:
    """One pass of `personacts.rights`; the number of repositories read."""
    app, scope = app_of(context), PROCESS.scope
    if app is None or scope is None:
        return 0
    with context.pool.connection() as connection:
        locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        if locked is None or not locked[0]:
            return 0
        try:
            scope.refresh_installed()
            scope.refresh(connection)
            org = scope.org_id
            read = rights.run_pass(
                context.pool,
                context.clock,
                app.guard,
                AppRead(app, context.clock),
                UUID(org),
                permitted=lambda repo: scope.permits(org, repo),
                run=PROCESS.loop.run_until_complete,
                tried=PROCESS.tried,
            )
        finally:  # a failed unlock closes the connection, so the lock never stays on a pooled one
            advisory.unlock(
                connection, "SELECT pg_advisory_unlock(%s)", (LOCK_KEY,), key=LOCK_KEY, owner="personacts.rights"
            )
    if read:
        LOG.info("personacts.rights read=%d", read)
    return read


JOBS = (
    Job("personacts.rights", RIGHTS_SECONDS, collect, initial_delay_seconds=15.0),
    Job("personacts.settle", SETTLE_SECONDS, settle.collect, initial_delay_seconds=SETTLE_SECONDS),
    Job("personacts.offers", offers.INTERVAL_SECONDS, offers.run_job, initial_delay_seconds=1.0),
)
