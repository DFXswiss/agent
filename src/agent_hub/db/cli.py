"""CLI of the database area: `agent-hub migrate [--plan [--list]]` (02-data-model.md section 6, ADR-027 section 4,
ADR-504 section 9).

The main CLI (HUB-02) discovers `<area>/cli.py:register(subparsers)`; until then `python -m agent_hub.db migrate` is
the entry point. A registered subcommand sets `handler(args) -> exit code`.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from typing import Any

from agent_hub.db.migrate import run_migrate, run_plan


def migrate_command(args: argparse.Namespace) -> int:
    """Print the one line of the migration - or with `--plan` the plan, read-only - and return its exit code."""
    if args.list and not args.plan:
        print("--list goes with --plan", file=sys.stderr)
        return 2
    if args.plan:
        lines, code = run_plan(os.environ, listing=args.list)
    else:
        line, code = run_migrate(os.environ)
        lines = [line]
    for line in lines:
        print(line, file=sys.stdout if code == 0 else sys.stderr)
    return code


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add the subcommand `migrate`."""
    parser = subparsers.add_parser(
        "migrate",
        help="apply the hub schema migrations (owner role, AGENT_HUB_OWNER_DATABASE and AGENT_HUB_DATABASE)",
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help="apply nothing: print `plan <applied> <pending>` (read-only, owner role)",
    )
    parser.add_argument("--list", action="store_true", help="with --plan: each pending version, a late one marked")
    parser.set_defaults(handler=migrate_command)


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m agent_hub.db <command>`."""
    parser = argparse.ArgumentParser(prog="python -m agent_hub.db", description="hub database commands")
    register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    handler = args.handler
    return int(handler(args))
