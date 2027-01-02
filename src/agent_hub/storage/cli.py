"""CLI of the storage area (ADR-027 section 4; HOT-37, ADR-111 section 1).

- `agent-hub storage-cleanup [--class C ...] [--apply] [--measure] [--batch N] [--pause-ms N] [--lock-timeout-ms N]
  [--kinds]`: the cleanup of what is no real data (`agent_hub.storage.cleanup`): a dry run by default, with the hub
  configuration from the environment like the hub process, beside the running hub; `--apply` removes exactly the
  classes named with `--class`, as the owner (`AGENT_HUB_OWNER_DATABASE`); `--measure` prints the read-only figures.
- `agent-hub storage-reclaim [--table T ...] [--plain] [--lock-timeout-ms N]`: give the freed space back to the file
  system (`agent_hub.storage.reclaim`), as the owner (`AGENT_HUB_OWNER_DATABASE` only, like `agent-hub migrate`).
- `agent-hub storage-swap [--abort | --check-old | --drop-old] [--pause-ms N] [--megabytes-per-second N]
  [--lock-timeout-ms N] [--attempts N] [--vacuum-wait-minutes N]`: rewrite
  `hub.event` beside the running hub and exchange the two with a short lock
  (`agent_hub.storage.swap`), as the owner; `AGENT_HUB_DATA_VOLUME_DIR` names the volume whose free space it measures.

Exit codes: 0 done, 1 `storage-swap` gave up and `hub.event` is as it was (the line on stderr says why, and names what
is left and `--abort` when the copy could not be removed) or the old table stays, `storage-reclaim` skipped a table or
`storage-cleanup --apply` a class (its lock timed out; run it again), 2 configuration error (the message names the
variable, never its value; also `--apply` without `--class`), 3 the database cannot be reached within
`CONNECT_TIMEOUT_SECONDS`.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import psycopg
from psycopg_pool import PoolTimeout

from agent_core.record.connection import ConnectionString, ConnectionStringError, read_connection_string
from agent_hub.clock import system_clock
from agent_hub.config import ConfigError, load_config
from agent_hub.db.migrate import OWNER_VARIABLE
from agent_hub.db.pool import open_pool
from agent_hub.storage import classes, cleanup, measure, reclaim, swap, textfile

EXIT_SKIPPED = 1
EXIT_CONFIG = 2
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
CLOCK = [system_clock]
"""The hub clock of the run (replaced by tests)."""
HIGHEST_BATCH = 100_000
HIGHEST_PAUSE_MS = 60_000
HIGHEST_LOCK_TIMEOUT_MS = 600_000
HIGHEST_SWAP_LOCK_TIMEOUT_MS = swap.DEFAULT_LOCK_TIMEOUT_MS
"""Only a shorter one can be chosen: an attempt takes twice as long, and a request may wait for it (ADR-1191)."""
HIGHEST_ATTEMPTS = 1_000
HIGHEST_MEGABYTES_PER_SECOND = 1_000
HIGHEST_VACUUM_WAIT_MINUTES = 24 * 60
VOLUME_VARIABLE = "AGENT_HUB_DATA_VOLUME_DIR"


def _count(highest: int, lowest: int = 1) -> Any:
    def parse(text: str) -> int:
        if not (text.isascii() and text.isdigit()) or not lowest <= int(text) <= highest:
            raise argparse.ArgumentTypeError(f"must be a whole number from {lowest} to {highest}")
        return int(text)

    return parse


def _names(args: argparse.Namespace) -> tuple[str, ...] | None:
    """The classes of `--class` and of the former `--phase`, None for none (every class in a dry run)."""
    names = [*(args.cls or ()), *(cleanup.PHASES[phase] for phase in args.phase or ())]
    return tuple(dict.fromkeys(names)) or None


def _connection_string(args: argparse.Namespace, names: tuple[str, ...] | None) -> ConnectionString | str:
    """The connection string of the run - the owner's for `--apply`, else the writer's - or the refusal's message."""
    if args.apply and names is None:
        return "--apply needs at least one --class (no default set)"
    if args.apply and args.measure:
        return "--measure reads only, it does not go with --apply"
    try:
        # the hub's configuration refuses the owner's variable (it belongs to `migrate`): an apply reads only that one
        return read_connection_string(os.environ, OWNER_VARIABLE) if args.apply else load_config(os.environ).database
    except ConfigError as error:
        return str(error)
    except ConnectionStringError:
        return f"{OWNER_VARIABLE} must be the owner's connection string"


def _run(run: cleanup.Run, args: argparse.Namespace, names: tuple[str, ...] | None) -> int:
    if args.measure:
        with run.pool.connection() as connection:
            measure.measure(connection, run.now, run.emit)
        return 0
    if names is None or not args.apply:
        cleanup.dry_run(run, names, kinds=args.kinds)
        return 0
    _done, skipped = cleanup.apply(run, names, kinds=args.kinds)
    return EXIT_SKIPPED if skipped else 0


def cleanup_command(args: argparse.Namespace) -> int:
    """Measure, dry-run or apply the cleanup (module docstring): the writer reads, the owner removes."""
    names = _names(args)
    dsn = _connection_string(args, names)
    if isinstance(dsn, str):
        print(f"agent-hub: {dsn}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        pool = open_pool(dsn, min_size=1, max_size=2, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-storage-cleanup")
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    settings = cleanup.Settings(batch=args.batch, pause_ms=args.pause_ms, lock_timeout_ms=args.lock_timeout_ms)
    try:
        return _run(cleanup.Run(pool=pool, now=CLOCK[0](), settings=settings, out=sys.stdout), args, names)
    finally:
        pool.close()


def _owner_connection() -> psycopg.Connection[Any] | int:
    """An autocommit connection of the owner, or the exit code after the message that says why there is none."""
    try:
        owner = read_connection_string(os.environ, OWNER_VARIABLE)
    except ConnectionStringError:
        print(f"agent-hub: {OWNER_VARIABLE} must be the owner's connection string", file=sys.stderr)
        return EXIT_CONFIG
    try:
        return owner.connect(autocommit=True)
    except psycopg.OperationalError:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE


def swap_command(args: argparse.Namespace) -> int:
    """Rewrite `hub.event` and exchange it, compare or remove the exchanged table, or remove what an earlier run left
    (module docstring). No copy starts without the measured free space of the database's volume."""
    named = os.environ.get(VOLUME_VARIABLE)
    volume = textfile.volume(Path(named)) if named else None
    if volume is None and not (args.abort or args.check_old or args.drop_old):
        print(f"agent-hub: {VOLUME_VARIABLE} must name a directory on the volume of the database", file=sys.stderr)
        return EXIT_CONFIG
    holder = _owner_connection()
    if isinstance(holder, int):
        return holder
    with holder:
        worker = _owner_connection()
        if isinstance(worker, int):
            return worker
        with worker:
            settings = swap.Settings(
                pause_ms=args.pause_ms,
                lock_timeout_ms=args.lock_timeout_ms,
                attempts=args.attempts,
                vacuum_wait_seconds=args.vacuum_wait_minutes * 60,
                megabytes_per_second=args.megabytes_per_second,
            )
            run = swap.Swap(holder, worker, sys.stdout, settings)
            try:
                if args.abort:
                    swap.abort(run)
                elif args.check_old:
                    swap.check_old(run)
                elif args.drop_old:
                    swap.drop_old(run)
                elif volume is not None:
                    swap.swap(run, volume.free)
            except (swap.SwapError, swap.Busy) as error:
                print(f"agent-hub: {error}", file=sys.stderr)
                return EXIT_SKIPPED
            except psycopg.Error as error:
                print(f"agent-hub: the database ended the run: {type(error).__name__}", file=sys.stderr)
                return EXIT_SKIPPED
    return 0


def reclaim_command(args: argparse.Namespace) -> int:
    """Vacuum the tables as the owner (module docstring)."""
    connection = _owner_connection()
    if isinstance(connection, int):
        return connection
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
    """Add `storage-cleanup`, `storage-reclaim` and `storage-swap`."""
    parser = subparsers.add_parser(
        "storage-cleanup", help="measure the classes of rows that are no real data; remove a class only with --apply"
    )
    parser.add_argument(
        "--class",
        dest="cls",
        action="append",
        choices=classes.NAMES,
        help="only this class (repeatable); --apply removes exactly the classes named",
    )
    parser.add_argument(
        "--phase", action="append", choices=tuple(cleanup.PHASES), help="former name: terminal or browser-pictures"
    )
    parser.add_argument(
        "--apply", action="store_true", help="remove the named classes (owner role, AGENT_HUB_OWNER_DATABASE)"
    )
    parser.add_argument("--measure", action="store_true", help="print the read-only figures for the decision")
    parser.add_argument(
        "--lock-timeout-ms",
        type=_count(HIGHEST_LOCK_TIMEOUT_MS),
        default=classes.DEFAULT_LOCK_TIMEOUT_MS,
        help="skip a class whose batch does not get its table's lock within this time",
    )
    parser.add_argument("--batch", type=_count(HIGHEST_BATCH), default=cleanup.DEFAULT_BATCH, help="rows per batch")
    parser.add_argument(
        "--pause-ms", type=_count(HIGHEST_PAUSE_MS, 0), default=cleanup.DEFAULT_PAUSE_MS, help="pause between batches"
    )
    parser.add_argument("--kinds", action="store_true", help="also report events and bytes per event kind")
    parser.set_defaults(handler=cleanup_command)
    vacuum = subparsers.add_parser(
        "storage-reclaim", help="give freed space back to the file system (owner role, AGENT_HUB_OWNER_DATABASE)"
    )
    vacuum.add_argument("--table", action="append", choices=reclaim.CHOICES, help="only this table (repeatable)")
    vacuum.add_argument("--plain", action="store_true", help="VACUUM without FULL (no exclusive lock)")
    vacuum.add_argument(
        "--lock-timeout-ms",
        type=_count(HIGHEST_LOCK_TIMEOUT_MS),
        default=reclaim.DEFAULT_LOCK_TIMEOUT_MS,
        help="skip a table whose lock is not granted within this time",
    )
    vacuum.set_defaults(handler=reclaim_command)
    exchange = subparsers.add_parser(
        "storage-swap",
        help="rewrite hub.event beside the running hub and exchange it with a short lock (owner role,"
        " AGENT_HUB_OWNER_DATABASE)",
    )
    way = exchange.add_mutually_exclusive_group()
    way.add_argument("--abort", action="store_true", help="remove what an interrupted run left, never hub.event")
    way.add_argument("--check-old", action="store_true", help="compare the exchanged table with the new one")
    way.add_argument(
        "--drop-old",
        action="store_true",
        help="compare like --check-old, then remove the exchanged table and give its space back",
    )
    exchange.add_argument(
        "--pause-ms", type=_count(HIGHEST_PAUSE_MS, 0), default=swap.DEFAULT_PAUSE_MS, help="pause between page ranges"
    )
    exchange.add_argument(
        "--megabytes-per-second",
        type=_count(HIGHEST_MEGABYTES_PER_SECOND),
        default=swap.DEFAULT_MEGABYTES_PER_SECOND,
        help="what the server may write into its log per second while the copy is made; less is gentler to the hub",
    )
    exchange.add_argument(
        "--lock-timeout-ms",
        type=_count(HIGHEST_SWAP_LOCK_TIMEOUT_MS),
        default=swap.DEFAULT_LOCK_TIMEOUT_MS,
        help="give an attempt up when a lock is not granted within this time",
    )
    exchange.add_argument(
        "--attempts", type=_count(HIGHEST_ATTEMPTS), default=swap.DEFAULT_ATTEMPTS, help="attempts to get the locks"
    )
    exchange.add_argument(
        "--vacuum-wait-minutes",
        type=_count(HIGHEST_VACUUM_WAIT_MINUTES, 0),
        default=swap.DEFAULT_VACUUM_WAIT_SECONDS // 60,
        help="how long to wait, with the copy kept, for a vacuum of the table",
    )
    exchange.set_defaults(handler=swap_command)
