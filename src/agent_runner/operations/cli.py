"""`agent-runner operations drain [--wait SECONDS]` and `agent-runner operations resume` (runbooks/platform-release.md).

`drain` sets the drain marker in the runner store (`drain.py`) and waits up to `--wait` seconds (default
`WAIT_S`, 0 = do not wait) until no operation is `executing`; from the marker on the daemon starts no executor, so
the restart that follows ends none. Facts:

    runner.operations.drain state=drained executing=0 waited_s=<n>
    runner.operations.drain state=busy executing=<n> waited_s=<n> types=<type>,<type> oldest_s=<n>

`busy` (exit 1) means the wait ended while operations still executed: a restart now ends them with `timeout`. The
marker stays set either way; the next daemon start removes it, `resume` removes it at once:

    runner.operations.resume removed=yes|no

Refused: `store_unavailable` (no runner store on this device, or it does not answer).
"""

from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime
from typing import Any

import psycopg

from agent_runner.config import Config
from agent_runner.errors import RunnerError
from agent_runner.operations import drain
from agent_runner.vm import cli as store_cli

EXIT_OK = 0
EXIT_BUSY = 1
WAIT_S = 300
"""Default bound of the wait: the longest ordinary operation (a work VM start, a test run of a few minutes) ends
within it; the hub keeps a held accepted operation for 30 minutes."""
POLL_S = 2.0
MAX_WAIT_S = 3600


def register(subparsers: Any) -> None:
    operations = subparsers.add_parser("operations", help="the operation pipeline of this device")
    actions = operations.add_subparsers(dest="operations_command", metavar="ACTION", required=True)
    start = actions.add_parser("drain", help="start no new operation and wait for the running ones (before a restart)")
    start.add_argument(
        "--wait", type=_seconds, default=WAIT_S, help=f"seconds to wait (0-{MAX_WAIT_S}, default {WAIT_S})"
    )
    start.set_defaults(handler=cmd_drain)
    resume = actions.add_parser("resume", help="end a drain without a restart")
    resume.set_defaults(handler=cmd_resume)


def _seconds(text: str) -> int:
    if not text.isdigit() or int(text) > MAX_WAIT_S:
        raise argparse.ArgumentTypeError(f"a whole number of seconds from 0 to {MAX_WAIT_S}")
    return int(text)


def _connect(dsn: str | None) -> psycopg.Connection[Any]:
    if dsn is None:
        raise RunnerError("store_unavailable")
    try:
        return psycopg.connect(dsn, autocommit=True)
    except psycopg.Error:
        raise RunnerError("store_unavailable") from None


def cmd_drain(args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    started = time.monotonic()
    with store_cli.existing_store(config, ctx) as dsn, _connect(dsn) as conn:
        try:
            drain.begin(conn, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
            running = drain.executing(conn)
            while running and time.monotonic() - started < args.wait:
                time.sleep(POLL_S)
                running = drain.executing(conn)
        except psycopg.Error:
            raise RunnerError("store_unavailable") from None
    waited = int(time.monotonic() - started)
    if not running:
        ctx.out.fact("operations.drain", {"state": "drained", "executing": 0, "waited_s": waited})
        return EXIT_OK
    types = ",".join(sorted({kind for kind, _ in running}))
    oldest = max(seconds for _, seconds in running)
    ctx.out.fact(
        "operations.drain",
        {"state": "busy", "executing": len(running), "waited_s": waited, "types": types, "oldest_s": oldest},
    )
    return EXIT_BUSY


def cmd_resume(_args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    with store_cli.existing_store(config, ctx) as dsn, _connect(dsn) as conn:
        try:
            removed = drain.end(conn)
        except psycopg.Error:
            raise RunnerError("store_unavailable") from None
    ctx.out.fact("operations.resume", {"removed": removed})
    return EXIT_OK
