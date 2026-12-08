"""CLI of the storage area (ADR-027 section 4; HOT-37, ADR-111 section 1).

- `agent-hub storage-cleanup [--phase P ...] [--batch N] [--pause-ms N] [--kinds] [--closed-days N]`: the one-time
  cleanup of the stored backlog (`agent_hub.storage.cleanup`), with the hub configuration from the environment like
  the hub process, beside the running hub.
- `agent-hub storage-reclaim [--table T ...] [--plain] [--lock-timeout-ms N]`: give the freed space back to the file
  system (`agent_hub.storage.reclaim`), as the owner (`AGENT_HUB_OWNER_DATABASE` only, like `agent-hub migrate`).

Exit codes: 0 done, 1 `storage-reclaim` skipped a table (its lock timed out; run it again), 2 configuration error (the
message names the variable, never its value), 3 the database cannot be reached within `CONNECT_TIMEOUT_SECONDS`.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import psycopg
from psycopg_pool import PoolTimeout

from agent_core.record.connection import ConnectionStringError, read_connection_string
from agent_hub.clock import system_clock
from agent_hub.config import ConfigError, load_config
from agent_hub.db.migrate import OWNER_VARIABLE
from agent_hub.db.pool import open_pool
from agent_hub.storage import cleanup, reclaim

EXIT_SKIPPED = 1
EXIT_CONFIG = 2
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
CLOCK = [system_clock]
"""The hub clock of the run (replaced by tests)."""
HIGHEST_BATCH = 100_000
HIGHEST_PAUSE_MS = 60_000
HIGHEST_LOCK_TIMEOUT_MS = 600_000
HIGHEST_CLOSED_DAYS = 3650


def _count(highest: int, lowest: int = 1) -> Any:
    def parse(text: str) -> int:
        if not (text.isascii() and text.isdigit()) or not lowest <= int(text) <= highest:
            raise argparse.ArgumentTypeError(f"must be a whole number from {lowest} to {highest}")
        return int(text)

    return parse


def cleanup_command(args: argparse.Namespace) -> int:
    """Run the cleanup (module docstring)."""
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=2, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-storage-cleanup"
        )
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    settings = cleanup.Settings(
        keep=config.context_keep,
        closed_days=config.context_closed_days if args.closed_days is None else args.closed_days,
        log_closed_days=config.log_closed_days,
        batch=args.batch,
        pause_ms=args.pause_ms,
    )
    try:
        run = cleanup.Run(pool=pool, now=CLOCK[0](), settings=settings, out=sys.stdout)
        cleanup.cleanup(run, tuple(args.phase or cleanup.DEFAULT_PHASES), kinds=args.kinds)
    finally:
        pool.close()
    return 0


def reclaim_command(args: argparse.Namespace) -> int:
    """Vacuum the tables as the owner (module docstring)."""
    try:
        owner = read_connection_string(os.environ, OWNER_VARIABLE)
    except ConnectionStringError:
        print(f"agent-hub: {OWNER_VARIABLE} must be the owner's connection string", file=sys.stderr)
        return EXIT_CONFIG
    try:
        connection = owner.connect(autocommit=True)
    except psycopg.OperationalError:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    with connection:
        skipped = reclaim.reclaim(
            connection,
            sys.stdout,
            tables=tuple(args.table or reclaim.TABLES),
            full=not args.plain,
            lock_timeout_ms=args.lock_timeout_ms,
        )
    return EXIT_SKIPPED if skipped else 0


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `storage-cleanup` and `storage-reclaim`."""
    parser = subparsers.add_parser("storage-cleanup", help="remove the stored backlog beyond the storage rules once")
    parser.add_argument(
        "--phase",
        action="append",
        choices=cleanup.PHASES,
        help="run only this phase (repeatable; browser only when named)",
    )
    parser.add_argument("--batch", type=_count(HIGHEST_BATCH), default=cleanup.DEFAULT_BATCH, help="rows per batch")
    parser.add_argument(
        "--pause-ms", type=_count(HIGHEST_PAUSE_MS, 0), default=cleanup.DEFAULT_PAUSE_MS, help="pause between batches"
    )
    parser.add_argument("--kinds", action="store_true", help="also report events and bytes per event kind")
    parser.add_argument(
        "--closed-days",
        type=_count(HIGHEST_CLOSED_DAYS, 0),
        default=None,
        help="checkpoints of tasks closed this many days ago go (default AGENT_HUB_CONTEXT_CLOSED_DAYS; logs follow"
        " AGENT_HUB_LOG_CLOSED_DAYS)",
    )
    parser.set_defaults(handler=cleanup_command)
    vacuum = subparsers.add_parser(
        "storage-reclaim", help="give freed space back to the file system (owner role, AGENT_HUB_OWNER_DATABASE)"
    )
    vacuum.add_argument("--table", action="append", choices=reclaim.TABLES, help="only this table (repeatable)")
    vacuum.add_argument("--plain", action="store_true", help="VACUUM without FULL (no exclusive lock)")
    vacuum.add_argument(
        "--lock-timeout-ms",
        type=_count(HIGHEST_LOCK_TIMEOUT_MS),
        default=reclaim.DEFAULT_LOCK_TIMEOUT_MS,
        help="skip a table whose lock is not granted within this time",
    )
    vacuum.set_defaults(handler=reclaim_command)
