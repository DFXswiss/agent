"""The jobs of the acts of a person on GitHub (ADR-3726):

- `personacts.rights` every `RIGHTS_SECONDS` reads the role GitHub gives each named account in the repositories of the
  App's organization (`rights.run_pass`), with the hub's reader App under its rate guard and its installation's scope;
  one hub process at a time. Without an App client it reads nothing, and every right ages out (`rights.MAX_AGE`).
- `personacts.pulls` every `PULLS_SECONDS` reads the pull requests people named in repositories the hub does not keep
  (`outside.run_pass`), of the App's organization and in every repository its installation reaches, with the hub's read
  client of those (`github_access.client_for` with `outside`), which holds no permission to write. Each pass first
  stores what changes without a read (`outside.refresh`), also without an App client. While nothing waits and nothing
  ages it is four statements: three on indexes, and one over the accounts GitHub named within a day.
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
from agent_hub.personacts import offers, outside, rights, settle, store
from agent_hub.pulls.github_app import GitHubApp
from agent_hub.pulls.reader import app_of as reader_app_of

LOG = logging.getLogger("agent_hub.personacts")
RIGHTS_SECONDS = 120.0
PULLS_SECONDS = 3.0
SETTLE_SECONDS = 10.0
LOCK_KEY = 3726_0001
PULLS_LOCK_KEY = 3726_0002


@dataclass
class _Process:
    """The App client, its scope and the event loop of this hub process (as `release.overview` keeps its own)."""

    app: GitHubApp | None = None
    scope: github_access.Scope | None = None
    reaching: GitHubApp | None = None
    """The read client of every repository the installation reaches (`outside_app_of`)."""
    pulls_loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)
    """The event loop of `personacts.pulls`, whose pass may run beside that of the rights."""
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)
    tried: dict[UUID, datetime] = field(default_factory=dict)


PROCESS = _Process()


def app_of(context: Any) -> GitHubApp | None:
    """The reader App client of this process; asked again until the one App's key arrived."""
    if PROCESS.app is None and getattr(context.config, "dfx_app", None) is not None:
        PROCESS.app = reader_app_of(context.config)
        PROCESS.scope = github_access.scope_of(context)
    return PROCESS.app


def outside_app_of(context: Any) -> tuple[GitHubApp | None, github_access.Scope | None]:
    """The read client of the repositories the installation reaches, and its scope; asked again as `app_of`."""
    if PROCESS.reaching is None:
        PROCESS.reaching = github_access.client_for(context.config, outside=True)
    return PROCESS.reaching, github_access.scope_of(context)


def reached(scope: github_access.Scope, org: UUID, repo: str) -> bool | None:
    """Whether the installation of `org` reaches `repo`, None while GitHub's answer does not decide it."""
    if str(org) != scope.org_id:
        return False
    seen = scope.seen()
    return True if seen.reaches(repo) else False if seen.decides(repo) else None


def read_named(context: Any) -> int:
    """One pass of `personacts.pulls`; the number of pull requests read."""
    outside.refresh(context.pool, context.clock(), store.offered_outside)
    if next(outside.due(context.pool, context.clock()), None) is None:
        return 0
    app, scope = outside_app_of(context)
    if app is None or scope is None:
        return 0
    with context.pool.connection() as connection:
        locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (PULLS_LOCK_KEY,)).fetchone()
        if locked is None or not locked[0]:
            return 0
        try:
            scope.refresh_installed()
            return outside.run_pass(
                context.pool,
                context.clock,
                app.guard,
                AppRead(app, context.clock),
                permitted=lambda org, repo: reached(scope, org, repo),
                run=PROCESS.pulls_loop.run_until_complete,
                judge=store.offered_outside,
            )
        finally:
            advisory.unlock(
                connection,
                "SELECT pg_advisory_unlock(%s)",
                (PULLS_LOCK_KEY,),
                key=PULLS_LOCK_KEY,
                owner="personacts.pulls",
            )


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
    Job("personacts.pulls", PULLS_SECONDS, read_named, initial_delay_seconds=PULLS_SECONDS),
    Job("personacts.settle", SETTLE_SECONDS, settle.collect, initial_delay_seconds=SETTLE_SECONDS),
    Job("personacts.offers", offers.INTERVAL_SECONDS, offers.run_job, initial_delay_seconds=1.0),
)
