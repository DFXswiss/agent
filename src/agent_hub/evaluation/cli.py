"""Operator CLI of the stored decisions: `agent-hub evaluation self-merge [--days N]`.

Run on the hub host with the hub's environment (like `agent-hub ghmirror totals`); it talks to the hub database
directly. It prints which pull requests of the last `N` days (default 3) the hub would have merged by itself and what
happened to them (`agent_hub.evaluation.replay`): one JSON line per pull request, then one with the counts. It exits 0,
1 when a head it would have merged has an open merge blocker in a review record (one of a Review 2 that follows the
merge is only counted), 2 on a configuration error and 3 when the database is not reachable. It writes nothing, so it
is not audited.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg_pool import PoolTimeout

from agent_hub.config import ConfigError, load_config
from agent_hub.db.pool import open_pool
from agent_hub.evaluation import replay

EXIT_BLOCKER = 1
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
DAYS = 3
DAYS_MAX = 30
CLOCK: list[Callable[[], datetime]] = [lambda: datetime.now(UTC)]
"""The clock of the command (tests replace it)."""


def _days(value: str) -> int:
    days = int(value)
    if not 1 <= days <= DAYS_MAX:
        raise argparse.ArgumentTypeError(f"1 to {DAYS_MAX} days")
    return days


def self_merge_command(args: argparse.Namespace) -> int:
    """`agent-hub evaluation self-merge` (module docstring)."""
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-evaluation"
        )
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection, connection.transaction():
            found = replay.report(connection, CLOCK[0]() - timedelta(days=args.days))
    finally:
        pool.close()
    for line in [*found.pulls, {"counts": found.counts, "days": args.days}]:
        print(json.dumps(line, separators=(",", ":"), sort_keys=True))
    return EXIT_BLOCKER if found.counts.get("open_blockers") else 0


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `evaluation self-merge`."""
    parser = subparsers.add_parser("evaluation", help="the stored decisions of the pull requests (ADR-1869)")
    commands = parser.add_subparsers(dest="evaluation_command", metavar="command", required=True)
    command = commands.add_parser(
        "self-merge", help="which pull requests the hub would have merged by itself, and what happened (read only)"
    )
    command.add_argument("--days", type=_days, default=DAYS, help=f"the period in days (default {DAYS})")
    command.set_defaults(handler=self_merge_command)
