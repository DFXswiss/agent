"""Jobs of the health area (ADR-027 section 4).

- `health.backup_state` (every `backup.REFRESH_SECONDS`, first run at once when the runner starts, before the hub
  serves its first request): reads the status file of the backup script in `AGENT_HUB_BACKUP_STATUS_DIR` and stores
  its state in `backup.STATES`, which `GET /v1/health/backup` reads without waiting (ADR-1191 section 4). The runner
  runs it in a worker thread, one run at a time, so a read that hangs on a dead mount holds that one thread and
  nothing else; the route answers `unknown` once the stored state is older than `backup.CACHE_SECONDS`. Nothing runs
  while the setting is not set. Not `at_start`: a hung mount must never stop the hub from starting.
"""

from __future__ import annotations

from typing import Any

from agent_hub.health import backup
from agent_hub.jobs import Job


def refresh_backup_state(context: Any) -> bool:
    """One pass of `health.backup_state` (module docstring); False while `AGENT_HUB_BACKUP_STATUS_DIR` is not set."""
    directory = context.config.backup_status_dir
    if directory is None:
        return False
    backup.STATES.put(directory, backup.compute(directory, context.clock))
    return True


JOBS = (Job("health.backup_state", backup.REFRESH_SECONDS, refresh_backup_state),)
