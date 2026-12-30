"""Operator CLI of a production rollout: `agent-hub release pause|reopen|update|runs|canary|devices` (ADR-075
addendum 12, ADR-1821 sections 13 and 14).

Run on the hub host with the hub's environment (like `agent-hub ghmirror rebuild`); it talks to the hub database
directly, so it works whether or not the hub serves. The rules are in `agent_hub.release.rollout` and, for the canary
and the update, in `agent_hub.release.canary` and `agent_hub.release.update`.

- `pause <device> <commit> <request>`: close the device for new sessions for this release request (exit 1 while another
  request holds it and the hub cannot prove which of the two is newer);
- `reopen <device> <commit> <request>`: open it again, only while it is closed for this request; a canary of the request
  that has not started yet runs no more, so the canary comes before the first `reopen` of a rollout;
- `update <device> <commit> <request>`: let this closed device fetch, check and install the approved release by itself,
  and say what became of it: 0 only once it reported the update as done and is connected with it; the first call orders
  the update, a repeated one answers the same one; the fetch and the report need the hub to serve;
- `runs <device> <commit>`: prove that the device is connected and its runner runs exactly this release; the line ends
  with the time the connection began, so a caller can tell a connection from before a restart;
- `canary <device> <commit> <request>`: let the canary task of the request run on this closed device, and say what
  became of it: 0 only once the device made a commit GitHub reports as verified; the first call binds the canary to the
  device, a repeated one answers the same canary; the placement and the result need the hub to serve;
- `devices`: one JSON line with every runner device of the platform, whether it is online, when its newest connection
  began, its release commit and its pause.

All but the last refuse a device that belongs to an organization (exit 1).

`<device>` is the hub's device ID, `<commit>` the release commit (40 lower-case hex), `<request>` the ID of the release
request (64 lower-case hex, `agent_hub.release.text.request_id`). All but `devices` print one line on stdout and may
be repeated at any time, also in parallel.

Exit codes: 0 done and proven, 1 not (nothing was changed; stdout says why), 2 usage or configuration error, 3 the
database is not reachable or refused the work (for `pause`, `reopen`, `update` and `canary` the outcome is then unknown:
repeat the call), 75 the update or the canary has no result yet (repeat the call), 76 a person closed the device, so the
update leaves it as it is, 70 any other error, a defect of the command (its class on
stderr; the outcome is unknown as well). Without the last one Python would end such a call with 1, which says that the
hub found the device not ready.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import PoolTimeout

from agent_hub.clock import system_clock
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.crypto.ids import is_uuid7
from agent_hub.db.pool import open_pool, transaction
from agent_hub.platform import fleet_store
from agent_hub.release import canary, rollout, trust, update
from agent_hub.release.text import SHA

EXIT_NOT_DONE = 1
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
EXIT_DEFECT = 70
"""An unexpected error (`EX_SOFTWARE` of sysexits.h), never one of the answers above."""
EXIT_RUNNING = 75
"""The update or the canary has no result yet (`EX_TEMPFAIL`): ask again."""
EXIT_SKIPPED = 76
"""A person closed the device: the update left it as it is."""
CONNECT_TIMEOUT_SECONDS = 30.0
CLOCK: list[Callable[[], datetime]] = [system_clock]
"""The clock of the commands (tests replace it)."""
REQUEST = re.compile(r"[0-9a-f]{64}")

Work = Callable[
    [psycopg.Connection[Any], argparse.Namespace, datetime, HubConfig], "rollout.Outcome | list[dict[str, Any]]"
]


def device_argument(text: str) -> UUID:
    """A device ID in the text form of the logs."""
    if not is_uuid7(text):
        raise argparse.ArgumentTypeError("expected a UUIDv7 in lower-case text form")
    return UUID(text)


def commit_argument(text: str) -> str:
    """A full commit SHA."""
    if SHA.fullmatch(text) is None:
        raise argparse.ArgumentTypeError("expected 40 lower-case hex characters")
    return text


def request_argument(text: str) -> str:
    """The ID of a release request."""
    if REQUEST.fullmatch(text) is None:
        raise argparse.ArgumentTypeError("expected 64 lower-case hex characters")
    return text


def _pause(connection: Any, args: argparse.Namespace, now: datetime, _config: HubConfig) -> rollout.Outcome:
    return rollout.pause(connection, args.device, args.commit, args.request, now)


def _reopen(connection: Any, args: argparse.Namespace, now: datetime, _config: HubConfig) -> rollout.Outcome:
    found = rollout.reopen(connection, args.device, args.commit, args.request, now)
    if found.done:  # the rollout goes on or ends: a canary that has not started yet runs no more
        canary.stop(connection, args.request, now)
    return found


def _runs(connection: Any, args: argparse.Namespace, now: datetime, config: HubConfig) -> rollout.Outcome:
    return rollout.runs(connection, args.device, args.commit, now, config.device_online_seconds)


def _trusted(config: HubConfig, now: datetime) -> None:
    """Load the release trust (`trust.reload`) into this process, which runs no job `release.trust`: the audit row of
    the binding counts the approvals that count now, and without the allowlist none does."""
    if trust.current() is not None:
        return
    refused = trust.reload(
        config.release_trust_dir, str(config.public.rp_id), owner=config.release_trust_owner, now=now
    )
    if refused is not None:
        print(f"agent-hub: no trusted release configuration ({refused}): no approval counts", file=sys.stderr)


def _canary(connection: Any, args: argparse.Namespace, now: datetime, config: HubConfig) -> rollout.Outcome:
    _trusted(config, now)
    online = config.device_online_seconds
    return canary.run(connection, args.device, args.commit, args.request, now=now, online=online)


def _update(connection: Any, args: argparse.Namespace, now: datetime, config: HubConfig) -> rollout.Outcome:
    _trusted(config, now)
    online = config.device_online_seconds
    return update.run(connection, args.device, args.commit, args.request, now=now, online=online)


def _devices(connection: Any, _args: argparse.Namespace, now: datetime, config: HubConfig) -> list[dict[str, Any]]:
    return rollout.devices(connection, now, config.device_online_seconds)


def _lay_over_fleet(pool: Any) -> None:
    """After the commit of a pause or a reopening: the stored answer of the platform overview shows it at once, as an
    operator's (`agent_hub.platform.fleet_store.lay`). A failure is named on stderr and changes neither the outcome nor
    the exit code: the reads then serve nothing that shows the device until the hub's next build has the change."""
    try:
        fleet_store.lay(pool, fleet_store.Copies())
    except Exception as error:
        print(
            f"agent-hub: the platform overview shows the change only with its next build ({type(error).__name__})",
            file=sys.stderr,
        )


def command(args: argparse.Namespace) -> int:
    """Run one command in one transaction (module docstring); what a pause or a reopening changed is then laid over the
    stored answer of the platform overview."""
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_USAGE
    work: Work = args.work
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-release"
        )
        try:
            with transaction(pool) as connection:
                found = work(connection, args, CLOCK[0](), config)
            if work in (_pause, _reopen) and isinstance(found, rollout.Outcome) and found.done:
                _lay_over_fleet(pool)
        finally:
            pool.close()
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except psycopg.Error as error:
        print(f"agent-hub: the hub database refused the work ({type(error).__name__})", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except Exception as error:  # a defect must not look like exit 1 (module docstring); its text may name a secret
        print(f"agent-hub: unexpected error ({type(error).__name__})", file=sys.stderr)
        return EXIT_DEFECT
    if isinstance(found, rollout.Outcome):
        print(found.text)
        ends = ((found.skipped, EXIT_SKIPPED), (found.done, 0), (found.running, EXIT_RUNNING))
        return next((code for holds, code in ends if holds), EXIT_NOT_DONE)
    print(json.dumps({"devices": found}, separators=(",", ":")))
    return 0


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `release pause`, `reopen`, `update`, `runs`, `canary` and `devices`."""
    parser = subparsers.add_parser("release", help="the runner devices in a production rollout")
    commands = parser.add_subparsers(dest="release_command", metavar="command", required=True)

    def add(name: str, help_text: str, work: Work, *arguments: str) -> None:
        sub = commands.add_parser(name, help=help_text)
        types: dict[str, Callable[[str], Any]] = {
            "device": device_argument,
            "commit": commit_argument,
            "request": request_argument,
        }
        for argument in arguments:
            sub.add_argument(argument, type=types[argument])
        sub.set_defaults(handler=command, work=work)

    add("pause", "close a device for new sessions for a release request", _pause, "device", "commit", "request")
    add("reopen", "open a device closed for this release request", _reopen, "device", "commit", "request")
    add("update", "let a closed device install the approved release", _update, "device", "commit", "request")
    add("runs", "prove that a connected device runs a release commit", _runs, "device", "commit")
    add("canary", "run the release's canary task on a closed device", _canary, "device", "commit", "request")
    add("devices", "print every runner device of the platform with its release commit and pause", _devices)
