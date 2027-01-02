"""Jobs of the health area (ADR-027 section 4).

- `health.backup_state` (every `backup.REFRESH_SECONDS`, first run at once when the runner starts, before the hub
  serves its first request): reads the status file of the backup script in `AGENT_HUB_BACKUP_STATUS_DIR` and stores
  its state in `backup.STATES`, which `GET /v1/health/backup` reads without waiting (ADR-1191 section 4). The runner
  runs it with `asyncio.to_thread`, one run at a time: a read that hangs on a dead mount (`O_NONBLOCK` protects only
  the open against FIFOs and devices) holds one worker thread of the event loop's shared default executor, which
  requests' `asyncio.to_thread` calls also use; the job's loop awaits it, so never more than one. The route answers
  `unknown` once the stored state is older than `backup.CACHE_SECONDS`. Nothing runs while the setting is not set.
  Not `at_start`: a hung mount must never stop the hub from starting.
- `health.subscription_state` (every `subscriptions.REFRESH_SECONDS`, and at once when `agent_hub.health.signals` wakes
  it): counts the subscriptions of the organization `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` that wait for their owner
  (`agent_hub.health.subscriptions`) in one read transaction with the verified platform state, and stores the state in
  `subscriptions.STATES` for `GET /v1/health/subscriptions`. A new number wakes the collection of the operations page,
  so a need that was just stored or cleared reaches an open page in under a second (ADR-4753). Nothing runs while the
  setting is not set, and nothing is stored while the hub holds no such organization (a mistyped ID is `503`, never a
  green). A failed run stores nothing, so the route answers `503 unavailable` once the last state is older than
  `subscriptions.CACHE_SECONDS`.
- `health.memory_release` (every `memory.RELEASE_SECONDS`): gives the memory glibc holds free in the arenas of the
  hub's threads back to the system and writes the line `hub.memory` (`agent_hub.health.memory`). Nothing runs where the
  C library is no glibc.
- `health.restarts` (first run right after the start, then every `restarts.REFRESH_SECONDS`): the first pass records
  the hub's start in `hub.hub_start` with the container's `memory.events` and writes the line `hub.start`, every later
  pass reads `memory.events` again (`agent_hub.health.restarts`). Not `at_start`: a failed record must never stop the
  hub from starting; a failed first pass is retried by the next one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.features import MULTI_AGENT
from agent_hub.health import backup, memory, restarts, subscriptions
from agent_hub.jobs import Job, wake
from agent_hub.ops import COLLECT_JOB, SPACING_SECONDS
from agent_hub.orgs.logs import platform_state


def refresh_backup_state(context: Any) -> bool:
    """One pass of `health.backup_state` (module docstring); False while `AGENT_HUB_BACKUP_STATUS_DIR` is not set."""
    directory = context.config.backup_status_dir
    if directory is None:
        return False
    found = backup.compute(directory, context.clock)
    before = backup.STATES.served(directory, context.clock())  # after the read: what was held may have ended meanwhile
    backup.STATES.put(directory, found)
    after = backup.STATES.served(directory, context.clock())
    if _shown(before) != _shown(after):
        wake(COLLECT_JOB)  # the operations page shows it now (ADR-4753)
    return True


def _shown(served: backup.Served) -> tuple[bool, str, datetime | None]:
    """What the operations page shows of a read: also whether there is one, for a file that cannot be read is another
    state there than no read at all, and both have the same status here."""
    return served.read_at is not None, served.state.status, served.state.last_success_at


def refresh_subscription_state(context: Any) -> bool:
    """One pass of `health.subscription_state` (module docstring); False while `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` is
    not set."""
    org = context.config.health_subscription_org
    if org is None:
        return False
    subscriptions.STATES.begin(org)
    with context.pool.connection() as connection, connection.transaction():
        now = context.clock()
        platform = platform_state(connection, context.config.platform_root_key)
        programs = context.config.features.enabled(MULTI_AGENT)
        state = subscriptions.compute(connection, UUID(org), now, platform, programs=programs)
    if state is None:
        return False
    before = subscriptions.STATES.served(org, now).state
    subscriptions.STATES.put(org, state)
    if (before.status, len(before.waiting)) != (state.status, len(state.waiting)):
        wake(COLLECT_JOB)  # the operations page shows it now (ADR-4753)
    return True


JOBS = (
    Job("health.backup_state", backup.REFRESH_SECONDS, refresh_backup_state),
    Job(
        subscriptions.JOB,
        subscriptions.REFRESH_SECONDS,
        refresh_subscription_state,
        wakeable=True,
        spacing_seconds=SPACING_SECONDS,
    ),
    Job("health.memory_release", memory.RELEASE_SECONDS, memory.release_pass),
    Job("health.restarts", restarts.REFRESH_SECONDS, restarts.refresh),
)
