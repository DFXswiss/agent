"""CLI of the audit area (ADR-027 section 4): `agent-hub audit verify` and `agent-hub audit prune-reads`.

**verify.** The operator's (and the E2E orchestrator's, 07-testing.md section 2.1) check of the global audit chain on
the hub database: the full verification (`agent_hub.audit.query.verify`: every hash and link from `seq` 1 to the head,
or from the signed anchor on and the sealed rows before it, plus the newest checkpoint of the hub key), without a
browser session. `GET /v1/orgs/{org}/audit/verify` answers the result the job `audit.verify` stored instead
(`agent_hub.audit.verification`, ADR-1191), with the same per-row check. It reads the hub configuration from the
environment like the hub process, prints the result as one JSON line on stdout and exits with 0 when the chain and the
checkpoint verify, `EXIT_BROKEN` when they do not, 2 on a configuration error (the message names the variable, never
its value) and `EXIT_UNAVAILABLE` when the database cannot be reached within `CONNECT_TIMEOUT_SECONDS` (so an outage is
never mistaken for a broken chain). When the audit has its anchor (ADR-063 addendum of 2026-12-15), a verified chain
also says on stderr that it is proven without a gap only from the anchor on and provable only up to the anchor before
it.

**prune-reads.** The removal of the legacy read rows the owner decided on 2026-12-15 (`agent_hub.audit.prune`): a dry
run by default, which prints one JSON line per action (`{"action", "before", "rows", "first_seq", "last_seq",
"bytes"}`) and one with the anchor (`{"anchor", "apply": false}`), as the writer; `--apply` removes the rows and writes
the signed anchor as the owner (`AGENT_HUB_OWNER_DATABASE`, with the hub's configuration for its key) and prints
`{"anchor", "created"}` (`anchor` null: nothing to remove). Exit codes as above; `EXIT_BROKEN` when the chain does not
verify before the removal (nothing is removed then).
`--apply` runs only on the production hub: the environment of the hub's public URL
(`agent_hub.features.environment_of`, ADR-758) must be `prd`, else it exits with 2 and removes nothing. The cut-off
times are production's releases; on DEV and STG the fixes reached `develop` earlier (#1019 at 2026-12-12T14:31:47Z,
#1128 at 2026-12-14T12:54:26Z), so there the times would also take rows the fixed code wrote, which the owner's
decision does not cover. The dry run reads anywhere.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from psycopg_pool import PoolTimeout

from agent_core.record.connection import ConnectionStringError, read_connection_string
from agent_hub.audit import prune
from agent_hub.audit.anchor import anchor_json, read_anchor
from agent_hub.audit.query import verify
from agent_hub.clock import system_clock
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.crypto.encoding import format_time
from agent_hub.db.migrate import OWNER_VARIABLE
from agent_hub.db.pool import open_pool

EXIT_CONFIG = 2
EXIT_BROKEN = 1
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
HIGHEST_BATCH = 100_000
CLOCK = [system_clock]
"""The hub clock of a run of `prune-reads` (replaced by tests)."""
PRODUCTION = "prd"
"""The one environment (`agent_hub.features.environment_of`, ADR-758) where `prune-reads --apply` runs."""


def verify_command(_args: argparse.Namespace) -> int:
    """Verify the chain and the newest checkpoint; print the result (module docstring)."""
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_CONFIG
    signer = config.signer()
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-audit"
        )
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection:
            result = verify(connection, signer.key_id, signer.public_key)
    finally:
        pool.close()
    print(json.dumps(result, separators=(",", ":")))
    if not result["ok"]:
        print("agent-hub: the audit chain does not verify", file=sys.stderr)
        return EXIT_BROKEN
    anchor = result["anchor"]
    if anchor is not None:
        print(
            f"agent-hub: the audit chain is proven without a gap from its anchor at seq {anchor['seq']} on; before"
            f" the anchor it is provable only up to the anchor ({anchor['removed']} rows removed by the owner's"
            " decision of 2026-12-15, ADR-063)",
            file=sys.stderr,
        )
    return 0


def _count(text: str) -> int:
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= HIGHEST_BATCH:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {HIGHEST_BATCH}")
    return int(text)


def _emit(line: dict[str, Any]) -> None:
    print(json.dumps(line, separators=(",", ":")), flush=True)


def _dry_run(connection: Any) -> None:
    for found in prune.measure(connection):
        _emit(
            {
                "action": found.action,
                "before": format_time(found.before),
                "rows": found.rows,
                "first_seq": found.first_seq,
                "last_seq": found.last_seq,
                "bytes": found.bytes,
            }
        )
    anchor = read_anchor(connection)
    _emit({"anchor": None if anchor is None else anchor_json(anchor), "apply": False})


def _require_production(config: HubConfig) -> None:
    """Refuse `--apply` on a hub that is not the production hub (module docstring) with a `ConfigError`."""
    environment = config.features.environment
    if environment != PRODUCTION:
        raise ConfigError(
            f"prune-reads --apply runs only on the production hub (this hub is {environment}); nothing was removed"
        )


def prune_command(args: argparse.Namespace) -> int:
    """Measure, or with `--apply` remove, the legacy read rows and anchor the chain (module docstring)."""
    try:
        # the hub's configuration refuses the owner's variable (it belongs to `migrate`): it is read apart
        config: HubConfig = load_config({name: value for name, value in os.environ.items() if name != OWNER_VARIABLE})
        if args.apply:
            _require_production(config)
        dsn = read_connection_string(os.environ, OWNER_VARIABLE) if args.apply else config.database
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_CONFIG
    except ConnectionStringError:
        print(f"agent-hub: {OWNER_VARIABLE} must be the owner's connection string", file=sys.stderr)
        return EXIT_CONFIG
    try:
        pool = open_pool(dsn, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-audit-prune")
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection:
            if not args.apply:
                _dry_run(connection)
                return 0
            applied = prune.apply(connection, config.signer(), CLOCK[0](), args.batch)
    except prune.PruneRefused as error:
        print(f"agent-hub: {error}; nothing was removed", file=sys.stderr)
        return EXIT_BROKEN
    finally:
        pool.close()
    _emit({"anchor": None if applied.anchor is None else anchor_json(applied.anchor), "created": applied.created})
    return 0


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `audit verify` and `audit prune-reads`."""
    parser = subparsers.add_parser("audit", help="audit chain commands")
    commands = parser.add_subparsers(dest="audit_command", metavar="command", required=True)
    verify_parser = commands.add_parser("verify", help="verify the audit chain and the newest checkpoint")
    verify_parser.set_defaults(handler=verify_command)
    prune_parser = commands.add_parser(
        "prune-reads",
        help="measure the legacy read rows of the owner's decision of 2026-12-15; remove them and anchor the chain"
        " only with --apply",
    )
    prune_parser.add_argument(
        "--apply", action="store_true", help="remove the rows and write the signed anchor (AGENT_HUB_OWNER_DATABASE)"
    )
    prune_parser.add_argument("--batch", type=_count, default=prune.BATCH, help="rows removed per database call")
    prune_parser.set_defaults(handler=prune_command)
