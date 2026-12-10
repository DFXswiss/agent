"""The hub's textfile for node_exporter: `agent_hub.prom` (HOT-37, ADR-111 section 4; 08-monitoring.md section 3).

The same way as the runner's `agent_runner.prom` (`agent_runner.metrics.textfile`): the job `storage.textfile` writes
the file every minute into `AGENT_HUB_TEXTFILE_DIR` (nothing when it is not set), the node_exporter of the hub host
reads it with its textfile collector and the host's Alloy pushes it with `server="<host>"`. No new port, no exporter
process. The file is written atomically (a temporary file `.agent_hub.prom.*` in the same directory, which the
collector ignores, the complete body in one write, mode 0644, `rename`).

| Metric | Type | Labels |
|---|---|---|
| `agent_hub_textfile_timestamp_seconds` | gauge | - |
| `agent_hub_database_bytes` | gauge | - |
| `agent_hub_table_bytes` | gauge | `table` (a table of the schema `hub`) |
| `agent_hub_active_tasks` | gauge | - (tasks that are not closed) |
| `agent_hub_database_bytes_per_active_task` | gauge | - (the database over the active tasks, at least one) |
| `agent_hub_github_deliveries_total` | counter | `event` (GitHub webhook deliveries stored, ADR-798 A1) |
| `agent_hub_github_deliveries_refused_total` | counter | `reason` (`headers`, `signature`, `body`, `owner`, `replay`) |
| `agent_hub_github_delivery_lag_seconds_max`, `_sum`, `_count` | gauge | - (payload time to receipt, last hour) |

The alert rule `agent-hub-database-per-task` (`deploy/monitoring/alerting/agent-platform.yaml`) fires while the last
one stays above 50 MiB for 30 minutes: what a task really needs - its conversation, one small checkpoint, its audit
rows - is far below that, so the growth of a table without a working bound shows up here first.
"""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from agent_hub.storage.sizes import Sizes, measure
from agent_hub.webhooks.store import Measure
from agent_hub.webhooks.store import measure as webhook_measure

FILE_NAME = "agent_hub.prom"
TEMP_PREFIX = ".agent_hub.prom."
FILE_MODE = 0o644


def active_tasks(connection: psycopg.Connection[Any]) -> int:
    """The tasks that are not closed."""
    row = connection.execute("SELECT count(*) FROM hub.task WHERE state <> 'closed'").fetchone()
    assert row is not None  # one row always
    return int(row[0])


def _webhooks(found: Measure | None) -> list[str]:
    """The lines of GitHub's webhook deliveries (ADR-798 A1.6); none before the first measure."""
    if found is None:
        return []
    return [
        "# HELP agent_hub_github_deliveries_total GitHub webhook deliveries the hub verified and stored, by event.",
        "# TYPE agent_hub_github_deliveries_total counter",
        *(f'agent_hub_github_deliveries_total{{event="{event}"}} {count}' for event, count in found.received),
        "# HELP agent_hub_github_deliveries_refused_total GitHub webhook deliveries the hub refused, by reason.",
        "# TYPE agent_hub_github_deliveries_refused_total counter",
        *(f'agent_hub_github_deliveries_refused_total{{reason="{reason}"}} {count}' for reason, count in found.refused),
        "# HELP agent_hub_github_delivery_lag_seconds_max Largest lag (payload time to receipt) of the last hour.",
        "# TYPE agent_hub_github_delivery_lag_seconds_max gauge",
        f"agent_hub_github_delivery_lag_seconds_max {round(found.lag_max, 3)}",
        "# HELP agent_hub_github_delivery_lag_seconds_sum Sum of the lags of the deliveries of the last hour.",
        "# TYPE agent_hub_github_delivery_lag_seconds_sum gauge",
        f"agent_hub_github_delivery_lag_seconds_sum {round(found.lag_sum, 3)}",
        "# HELP agent_hub_github_delivery_lag_seconds_count Deliveries of the last hour that name their time.",
        "# TYPE agent_hub_github_delivery_lag_seconds_count gauge",
        f"agent_hub_github_delivery_lag_seconds_count {found.lag_count}",
    ]


def render(sizes: Sizes, active: int, wall: float, webhooks: Measure | None = None) -> str:
    """The body of `agent_hub.prom` for the measured sizes, active tasks and webhook deliveries at Unix time `wall`."""
    lines = [
        "# HELP agent_hub_textfile_timestamp_seconds Unix time this file was written.",
        "# TYPE agent_hub_textfile_timestamp_seconds gauge",
        f"agent_hub_textfile_timestamp_seconds {round(wall, 3)}",
        "# HELP agent_hub_database_bytes Size of the hub database on disk.",
        "# TYPE agent_hub_database_bytes gauge",
        f"agent_hub_database_bytes {sizes.database}",
        "# HELP agent_hub_table_bytes Size of a hub table with its indexes and TOAST.",
        "# TYPE agent_hub_table_bytes gauge",
        *(f'agent_hub_table_bytes{{table="{name}"}} {size}' for name, size in sorted(sizes.tables)),
        "# HELP agent_hub_active_tasks Tasks that are not closed.",
        "# TYPE agent_hub_active_tasks gauge",
        f"agent_hub_active_tasks {active}",
        "# HELP agent_hub_database_bytes_per_active_task Size of the hub database per active task.",
        "# TYPE agent_hub_database_bytes_per_active_task gauge",
        f"agent_hub_database_bytes_per_active_task {sizes.database // max(active, 1)}",
        *_webhooks(webhooks),
    ]
    return "\n".join(lines) + "\n"


def write_atomic(directory: Path, text: str) -> Path:
    """Write `text` to `<directory>/agent_hub.prom` atomically (module docstring); returns the target path."""
    target = directory / FILE_NAME
    descriptor, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=directory)
    data = text.encode("utf-8")
    try:
        try:
            if os.write(descriptor, data) != len(data):
                raise OSError("short write to the textfile")
            os.fchmod(descriptor, FILE_MODE)
        finally:
            os.close(descriptor)
        os.replace(temporary, target)
    except BaseException:
        os.unlink(temporary)
        raise
    return target


def write(connection: psycopg.Connection[Any], directory: Path, wall: float) -> Path:
    """Measure and write the file (the job `storage.textfile`)."""
    now = datetime.fromtimestamp(wall, UTC)
    return write_atomic(
        directory, render(measure(connection), active_tasks(connection), wall, webhook_measure(connection, now))
    )
