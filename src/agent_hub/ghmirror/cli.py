"""Operator CLI of the mirror: `agent-hub ghmirror rebuild` and `agent-hub ghmirror totals` (ADR-2032 S3a).

`totals` checks the running totals of the mirror's figures against their rows (`agent_hub.ghmirror.totals.check`) in
one read-only snapshot, each statement reading at most one page by a key; it prints one JSON line with each drift
(`figure`, `label`, `name`, the stored `total` and the counted `rows`) and exits 0 without one, 1 with one, 2 on a
configuration error and 3 when the database is not reachable. It writes nothing, so it is not audited.


Run on the hub host with the hub's environment (like `agent-hub consumption price add`); it talks to the hub database
directly. `rebuild` sets the marker of a rebuild on the projector's position: the projector, while the switch
`github_mirror` is on, then empties the mirror's tables in batches and projects the stored deliveries again from the
start, and the comparison pauses until the replay reached the position it had. It prints one JSON line - the position
the projector had and whether a rebuild ran already (a request then starts it again) - and exits 0, 2 on a
configuration error and 3 when the database is not reachable. Audited `ghmirror.rebuild`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from psycopg_pool import PoolTimeout

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.config import ConfigError, load_config
from agent_hub.db.pool import open_pool
from agent_hub.ghmirror import rebuild, totals

EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
CLOCK: list[Callable[[], datetime]] = [lambda: datetime.now(UTC)]
"""The clock of the commands (tests replace it)."""


def request_rebuild(connection: Any, now: datetime) -> dict[str, Any]:
    """Set the marker and write the audit row in the caller's transaction; what the projector's position held."""
    found = rebuild.request(connection, now)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="operator",
            action="ghmirror.rebuild",
            result="ok",
            target_kind="gh_position",
            target_id="projector",
            detail=dict(found),
        ),
    )
    return found


def rebuild_command(_args: argparse.Namespace) -> int:
    """`agent-hub ghmirror rebuild` (module docstring)."""
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-ghmirror"
        )
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection, connection.transaction():
            found = request_rebuild(connection, CLOCK[0]())
    finally:
        pool.close()
    print(json.dumps(found, separators=(",", ":"), sort_keys=True))
    return 0


EXIT_DRIFT = 1


def check_totals(connection: Any, page: int = totals.PAGE) -> dict[str, Any]:
    """The check of the running totals in one snapshot (`agent_hub.ghmirror.totals.check`), in the caller's
    transaction, which this opens as REPEATABLE READ and read only."""
    connection.execute(totals.SNAPSHOT)
    return {"drift": totals.check(connection, page)}


def totals_command(_args: argparse.Namespace) -> int:
    """`agent-hub ghmirror totals` (module docstring)."""
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-ghmirror"
        )
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection, connection.transaction():
            found = check_totals(connection)
    finally:
        pool.close()
    print(json.dumps(found, separators=(",", ":"), sort_keys=True))
    return EXIT_DRIFT if found["drift"] else 0


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `ghmirror rebuild` and `ghmirror totals`."""
    parser = subparsers.add_parser("ghmirror", help="the mirror of GitHub's facts (ADR-2032)")
    commands = parser.add_subparsers(dest="ghmirror_command", metavar="command", required=True)
    commands.add_parser(
        "rebuild", help="rebuild the mirror's tables by the projector from the stored deliveries"
    ).set_defaults(handler=rebuild_command)
    commands.add_parser(
        "totals", help="check the running totals of the mirror's figures against their rows (read only)"
    ).set_defaults(handler=totals_command)
