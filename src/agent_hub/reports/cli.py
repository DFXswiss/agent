"""CLI of the reports area (ADR-027 section 4; ADR-906 section 7, work package WM-12): `agent-hub reports-reset`.

The operator's rebuild of the projections the reports read (`agent_hub.reports.projection.reset`), beside the running
hub: one short durable transaction puts the job's cursor back to `seq` 0 and sets the marker `reset_at`, then steps
of at most `RESET_ROWS` rows, each a transaction of its own, delete the derived rows, and a last short transaction
clears the marker and waits for the disk's flush, so the answer comes only once the whole reset is durable; the job
`reports.project` does not step while the marker is set and then projects the audit again in its steps, and every
report answers `projected_at` null until it reached the head. A reset that stopped before its end leaves the marker:
the job logs each pass that a reset has begun and not ended, and running this command again ends it. It reads the hub
configuration from the environment like the hub process, prints one JSON line `{"reset": true, "deleted": n}` and
exits with 0, 2 on a configuration error (the message names the variable, never its value), 3 when the database
cannot be reached within `CONNECT_TIMEOUT_SECONDS` and 4 when another run of it is under way (it changes nothing).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from psycopg_pool import PoolTimeout

from agent_hub.clock import system_clock
from agent_hub.config import ConfigError, load_config
from agent_hub.db.pool import open_pool
from agent_hub.reports import projection

EXIT_CONFIG = 2
EXIT_UNAVAILABLE = 3
EXIT_RUNNING = 4
CONNECT_TIMEOUT_SECONDS = 30.0
CLOCK = [system_clock]
"""The hub clock of a run (replaced by tests)."""


def reset_command(_args: argparse.Namespace) -> int:
    """Reset the projection (module docstring)."""
    try:
        database = load_config(os.environ).database
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        pool = open_pool(database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-reports")
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection:
            deleted = projection.reset(connection, CLOCK[0]())
    except projection.ResetRunning:
        print("agent-hub: another reports-reset runs; it ends by itself", file=sys.stderr)
        return EXIT_RUNNING
    finally:
        pool.close()
    print(json.dumps({"reset": True, "deleted": deleted}))
    return 0


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `reports-reset`."""
    parser = subparsers.add_parser(
        "reports-reset", help="project the audit rows of the reports anew: the job starts again at the first row"
    )
    parser.set_defaults(handler=reset_command)
