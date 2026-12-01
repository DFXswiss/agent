"""`agent-runner vm replace VM_ID` (HOT-38): an operator replaces one workgroup VM on purpose.

The command stores the request in the runner store (`runner.vm_replace_request`; a request already there gets the new
time) and returns; the daemon's pool task carries it out within a minute (`VmManager.replace_pass`) with the rules of
the switch to the newest golden: its idle sessions are paused, the final checkpoints are taken at the stop, a fresh VM
of the newest golden takes over and only then the old VM is deleted. Never while a session on the VM works - the
request then waits for the next pass - and never for a session that holds the VM for another reason (a child session,
an incomplete checkpoint). The sessions continue from their checkpoints on the new VM at their next prompt.

Facts:

    runner.vm.replace vm_id=… state=requested working=<n> paused=<n>

`working` counts the sessions on the VM that work now (the replacement waits for them), `paused` the idle and suspended
ones that move. Refused: `vm_id_invalid` (not `vm-<8 hex>`), `vm_not_replaceable` (no live workgroup VM of this
runner: unknown, deleted, a pool VM or a VM made for one task of a test workgroup, ADR-325), `store_unavailable`.
"""

from __future__ import annotations

import argparse
import re
from datetime import UTC, datetime
from typing import Any

from agent_runner.config import Config
from agent_runner.errors import RunnerError
from agent_runner.vm import golden

EXIT_OK = 0
_VM_ID_RE = re.compile(r"^vm-[0-9a-f]{8}$")
RESTING = ("idle", "suspended")
ENDED = ("stopped", "failed")


def register(subparsers: Any) -> None:
    vm = subparsers.add_parser("vm", help="workgroup VMs")
    actions = vm.add_subparsers(dest="vm_command", metavar="ACTION", required=True)
    replace = actions.add_parser("replace", help="replace a workgroup VM by a fresh one (checkpoint, stop, rebuild)")
    replace.add_argument("vm_id")
    replace.set_defaults(handler=cmd_replace)


def cmd_replace(args: argparse.Namespace, ctx: Any, *, now: datetime | None = None) -> int:
    from agent_runner.vm.cli import existing_store  # noqa: PLC0415 - vm.cli registers this module

    vm_id = str(args.vm_id)
    if not _VM_ID_RE.fullmatch(vm_id):
        raise RunnerError("vm_id_invalid")
    config: Config = ctx.config(require=frozenset())
    with existing_store(config, ctx) as dsn:
        if dsn is None:
            raise RunnerError("store_unavailable")
        with golden.connect(dsn) as conn:
            row = conn.execute(
                "SELECT state, wg_id, dedicated_task_id FROM runner.vm WHERE id = %s", (vm_id,)
            ).fetchone()
            if (
                row is None
                or row["state"] not in ("running", "stopped")
                or row["wg_id"] is None
                or row["dedicated_task_id"] is not None
            ):
                raise RunnerError("vm_not_replaceable", vm_id)
            states = [
                str(found["state"])
                for found in conn.execute("SELECT state FROM runner.session WHERE vm_id = %s", (vm_id,)).fetchall()
            ]
            conn.execute(
                "INSERT INTO runner.vm_replace_request (vm_id, requested_at) VALUES (%s, %s)"
                " ON CONFLICT (vm_id) DO UPDATE SET requested_at = EXCLUDED.requested_at",
                (vm_id, now or datetime.now(UTC)),
            )
    ctx.out.fact(
        "vm.replace",
        {
            "vm_id": vm_id,
            "state": "requested",
            "working": sum(1 for state in states if state not in RESTING and state not in ENDED),
            "paused": sum(1 for state in states if state in RESTING),
        },
    )
    return EXIT_OK
