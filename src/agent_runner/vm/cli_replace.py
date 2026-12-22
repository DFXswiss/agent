"""`agent-runner vm replace VM_ID` (HOT-38): an operator replaces one workgroup VM on purpose.

The command stores the request in the runner store (`runner.vm_replace_request`; a request already there gets the new
time) and returns; the daemon's pool task carries it out within a minute (`VmManager.replace_pass`) with the rules of
the switch to the newest golden: its idle sessions are paused, the final checkpoints are taken at the stop, then the old
VM is deleted. A VM with paused main sessions gets a fresh VM of the newest golden first, left stopped until one of
them resumes there; a VM without paused sessions gets none (`vm.golden_retired`): the workgroup's next session start
makes its VM (ADR-093 addendum of 2026-12-22). Never while a session on the VM works - the
request then waits for the next pass - and never for a session that holds the VM for another reason (a child session
that works or whose parent works, an incomplete checkpoint). The main sessions continue from their checkpoints on the
new VM at their next prompt, which restarts it; a suspended child whose parent rests is ended at the last step, the way
its parent's end
does (ADR-093 addendum PR-540; `golden_switch.py`). From the request until it is carried out or ends, the VM takes no
new session (closed like `vm cordon`, `cli_cordon.py`), so new placements cannot keep it busy.

Facts:

    runner.vm.replace vm_id=… state=requested working=<n> paused=<n>

`working` counts the sessions on the VM that work now (the replacement waits for them), `paused` the idle and suspended
ones (main sessions move, resting children end). Refused: `vm_id_invalid` (not `vm-<8 hex>`), `vm_not_replaceable`
(no live workgroup VM of this runner: unknown, deleted, a pool VM or a VM made for one task of a test workgroup,
ADR-112), `store_unavailable`.
`operator_vm` makes these checks for every operator command on one workgroup VM (`vm replace`, `vm cordon`,
`vm uncordon`).
"""

from __future__ import annotations

import argparse
import contextlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg

from agent_runner.config import Config
from agent_runner.errors import RunnerError
from agent_runner.vm import golden

EXIT_OK = 0
_VM_ID_RE = re.compile(r"^vm-[0-9a-f]{8}$")
RESTING = ("idle", "suspended")
ENDED = ("stopped", "failed")


@dataclass(frozen=True)
class OperatorVm:
    """A live workgroup VM an operator command acts on, with the store connection and its sessions now."""

    vm_id: str
    conn: psycopg.Connection[dict[str, Any]]
    sessions: list[tuple[str, int]]
    """`(state, depth)` of every session on the VM, ended ones included."""

    def working(self) -> int:
        return sum(1 for state, _ in self.sessions if state not in RESTING and state not in ENDED)

    def resting(self) -> int:
        return sum(1 for state, _ in self.sessions if state in RESTING)

    def children(self) -> int:
        return sum(1 for state, depth in self.sessions if depth > 0 and state not in ENDED)


def register(subparsers: Any) -> Any:
    """Add `vm` with `replace`; returns its actions for the other `vm` commands (`cli_cordon.register`)."""
    vm = subparsers.add_parser("vm", help="workgroup VMs")
    actions = vm.add_subparsers(dest="vm_command", metavar="ACTION", required=True)
    replace = actions.add_parser(
        "replace",
        help="replace a workgroup VM (checkpoint, stop, delete; a stopped fresh VM only for its paused sessions)",
    )
    replace.add_argument("vm_id")
    replace.set_defaults(handler=cmd_replace)
    return actions


@contextlib.contextmanager
def operator_vm(args: argparse.Namespace, ctx: Any) -> Iterator[OperatorVm]:
    """The live workgroup VM `args.vm_id` of this runner with its sessions; refused `vm_id_invalid`,
    `store_unavailable` or `vm_not_replaceable` (unknown, deleted, a pool VM, a VM made for one task)."""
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
            sessions = [
                (str(found["state"]), int(found["depth"]))
                for found in conn.execute("SELECT state, depth FROM runner.session WHERE vm_id = %s", (vm_id,))
            ]
            yield OperatorVm(vm_id, conn, sessions)


def cmd_replace(args: argparse.Namespace, ctx: Any, *, now: datetime | None = None) -> int:
    with operator_vm(args, ctx) as vm:
        vm.conn.execute(
            "INSERT INTO runner.vm_replace_request (vm_id, requested_at) VALUES (%s, %s)"
            " ON CONFLICT (vm_id) DO UPDATE SET requested_at = EXCLUDED.requested_at",
            (vm.vm_id, now or datetime.now(UTC)),
        )
    ctx.out.fact(
        "vm.replace", {"vm_id": vm.vm_id, "state": "requested", "working": vm.working(), "paused": vm.resting()}
    )
    return EXIT_OK
