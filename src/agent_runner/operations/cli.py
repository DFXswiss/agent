"""`agent-runner operations drain [--wait SECONDS]` and `agent-runner operations resume` (runbooks/platform-release.md).

`drain` sets the drain marker in the runner store (`drain.py`) and waits up to `--wait` seconds (default
`WAIT_S`, 0 = do not wait) until no operation is `executing` that a restart would end; from the marker on the daemon
starts no executor but that of a new test run (`drain.UNHELD`), so the restart that follows ends none. The operations
the next daemon takes up again (`drain.RESUMABLE`: test runs, a subagent's start and instruction) are neither waited for
nor counted. Facts:

    runner.operations.drain state=drained executing=0 waited_s=<n>
    runner.operations.drain state=busy executing=<n> waited_s=<n> types=<type>,<type> oldest_s=<n>

`busy` (exit 1) means the wait ended while operations still executed: a restart now ends them with `timeout`. The
marker stays set either way - also across the restart, so the new daemon starts no held operation before the release saw
it healthy - until `resume` removes it or it is older than `drain.MAX_DRAIN_S`:

    runner.operations.resume removed=yes|no

Refused: `store_unavailable` (no runner store on this device, or it does not start).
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
"""Default bound of the wait: the longest ordinary operation a restart ends (a work VM start) ends within it. A test run
may take 88 minutes; it is not waited for, the next daemon takes it up (`drain.RESUMABLE`)."""
POLL_S = 2.0
MAX_WAIT_S = 900
"""Longer waits make no sense: the marker holds operations for `drain.MAX_DRAIN_S` (1200 s) in all."""


def register(subparsers: Any) -> None:
    operations = subparsers.add_parser("operations", help="the operation pipeline of this device")
    actions = operations.add_subparsers(dest="operations_command", metavar="ACTION", required=True)
    start = actions.add_parser(
        "drain",
        help="start no new operation but a test run and wait for the running ones a restart ends (before a restart)",
    )
    start.add_argument(
        "--wait", type=_seconds, default=WAIT_S, help=f"seconds to wait (0-{MAX_WAIT_S}, default {WAIT_S})"
    )
    start.set_defaults(handler=cmd_drain)
    resume = actions.add_parser("resume", help="end a drain (after the restart, or when the restart does not come)")
    resume.set_defaults(handler=cmd_resume)


def _seconds(text: str) -> int:
    if not text.isdigit() or int(text) > MAX_WAIT_S:
        raise argparse.ArgumentTypeError(f"a whole number of seconds from 0 to {MAX_WAIT_S}")
    return int(text)


def connect(dsn: str | None) -> psycopg.Connection[Any]:
    """The runner store of this device (`vm.cli.existing_store` opened and migrated it); `store_unavailable` when the
    device has none."""
    if dsn is None:
        raise RunnerError("store_unavailable")
    return psycopg.connect(dsn, autocommit=True)


def cmd_drain(args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    started = time.monotonic()
    with store_cli.existing_store(config, ctx) as dsn, connect(dsn) as conn:
        drain.begin(conn, datetime.now(UTC))
        running = drain.executing(conn)
        while running and time.monotonic() - started < args.wait:
            time.sleep(POLL_S)
            running = drain.executing(conn)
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
    with store_cli.existing_store(config, ctx) as dsn, connect(dsn) as conn:
        removed = drain.end(conn)
    ctx.out.fact("operations.resume", {"removed": removed})
    return EXIT_OK
