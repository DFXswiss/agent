"""Operator CLI of the consumption area: `agent-hub consumption price add|show` (ADR-477 section 7).

Run on the hub host with the hub's environment (like `agent-hub billing price-list`); it talks to the hub database
directly. Every command prints one JSON line per result on stdout and exits 0 when done, 1 when refused (the message
names the reason on stderr), 2 on a usage or configuration error and 3 when the database is not reachable.

- `price add --resource R --usd PRICE --provider P --product P --region R --url URL --read-on DAY [--valid-from ISO]`:
  a new market price of the USD equivalent (`agent_hub.consumption.prices`). Every field of the source is required:
  a price without its source is refused. It applies from `--valid-from` (default now; never the past - consumption
  already priced keeps the price of its time). Audited `consumption.price_added`.
- `price show`: every entry with its source, newest valid-from first (the same list admins read in the web and with
  `agent-platform market-prices`).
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
from agent_hub.billing.prices import PriceListInvalid, parse_moment
from agent_hub.config import ConfigError, load_config
from agent_hub.consumption import prices
from agent_hub.db.pool import open_pool

EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
CLOCK: list[Callable[[], datetime]] = [lambda: datetime.now(UTC)]
"""The clock of the commands (tests replace it)."""


class Refused(Exception):
    """A command refused for a reason the operator can fix."""


def price_add(connection: Any, args: argparse.Namespace, now: datetime) -> dict[str, Any]:
    try:
        start = parse_moment(args.valid_from, "--valid-from") if args.valid_from else now
        entry = prices.checked(
            args.resource,
            args.usd,
            {"provider": args.provider, "product": args.product, "region": args.region, "url": args.url},
            args.read_on,
            start,
        )
        price_id = prices.add(connection, entry, now)
    except (prices.PriceInvalid, PriceListInvalid) as error:
        raise Refused(str(error)) from None
    shown = next(entry for entry in prices.entries(connection) if entry["price_id"] == price_id)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="operator",
            action="consumption.price_added",
            result="ok",
            target_kind="market_price",
            target_id=str(price_id),
            detail={
                "price_id": price_id,
                "resource": entry.resource,
                "unit": prices.UNITS[entry.resource],
                "price_usd": shown["price_usd"],
                "read_on": shown["read_on"],
                "valid_from": shown["valid_from"],
            },
        ),
    )
    return shown


def price_show(connection: Any) -> list[dict[str, Any]]:
    return prices.entries(connection)


def _run(work: Callable[[Any, datetime], Any]) -> int:
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-consumption"
        )
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection, connection.transaction():
            result = work(connection, CLOCK[0]())
    except Refused as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_REFUSED
    finally:
        pool.close()
    for line in result if isinstance(result, list) else [result]:
        print(json.dumps(line, separators=(",", ":"), sort_keys=True))
    return 0


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `consumption price add|show`."""
    parser = subparsers.add_parser("consumption", help="the market prices of the USD equivalent")
    commands = parser.add_subparsers(dest="consumption_command", metavar="command", required=True)
    price = commands.add_parser("price", help="the market price list")
    actions = price.add_subparsers(dest="price_command", metavar="command", required=True)
    add = actions.add_parser("add", help="add a market price with its source")
    add.add_argument("--resource", required=True, choices=sorted(prices.UNITS))
    add.add_argument("--usd", required=True, help="USD per unit (vCPU-hour, GiB-hour, GiB-month, GiB, hour)")
    add.add_argument("--provider", required=True)
    add.add_argument("--product", required=True)
    add.add_argument("--region", required=True)
    add.add_argument("--url", required=True, help="the provider's official price list")
    add.add_argument("--read-on", dest="read_on", required=True, help="the day the price was read, YYYY-MM-DD")
    add.add_argument("--valid-from", dest="valid_from")
    add.set_defaults(handler=lambda args: _run(lambda c, now: price_add(c, args, now)))
    show = actions.add_parser("show", help="every entry, newest valid-from first")
    show.set_defaults(handler=lambda args: _run(lambda c, _now: price_show(c)))
