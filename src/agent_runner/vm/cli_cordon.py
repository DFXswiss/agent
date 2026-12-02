"""`agent-runner vm cordon VM_ID` and `agent-runner vm uncordon VM_ID`: an operator closes one workgroup VM for new
sessions and opens it again (05-runner.md section 3.3, ADR-075 addendum 10).

`cordon` stores the VM in the runner store (`runner.vm_cordon`; a VM closed already keeps the time it was closed) and
returns; from then on the placement (`VmManager.ensure_vm`) gives it no new session in any step: a new task passes it
over (`passed_over=<vm>:cordoned`), a stopped one is not restarted for a new session, and a session that prefers it
leaves it when nothing live ties it there (the rule of a full preferred VM, HOT-48: a resume only with a complete
checkpoint). The sessions on it are not touched - nothing is stopped, interrupted or failed -, so the VM drains. The
state survives a restart of the runner and ends with `uncordon` or by itself once the VM is deleted or replaced
(`VmManager.replace_pass`). A requested `vm replace` closes the VM in the same way until it is carried out or ends.

Facts:

    runner.vm.cordon vm_id=… state=cordoned working=<n> resting=<n> children=<n>
    runner.vm.uncordon vm_id=… state=open|replace working=<n> resting=<n> children=<n>

`working` counts the sessions on the VM that work now, `resting` the idle and suspended ones, `children` the subagents
among them (any state but ended). `uncordon` answers `state=replace` while a requested replacement keeps the VM closed.
Refused like `vm replace` (`cli_replace.operator_vm`): `vm_id_invalid`, `vm_not_replaceable` (unknown, deleted, a pool
VM, a VM made for one task), `store_unavailable`.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from typing import Any

from agent_runner.vm.cli_replace import EXIT_OK, OperatorVm, operator_vm


def register(actions: Any) -> None:
    cordon = actions.add_parser("cordon", help="close a workgroup VM for new sessions (its sessions stay and drain)")
    cordon.add_argument("vm_id")
    cordon.set_defaults(handler=cmd_cordon)
    uncordon = actions.add_parser("uncordon", help="open a workgroup VM closed by `vm cordon` for new sessions again")
    uncordon.add_argument("vm_id")
    uncordon.set_defaults(handler=cmd_uncordon)


def _counts(vm: OperatorVm) -> dict[str, str | int]:
    return {"working": vm.working(), "resting": vm.resting(), "children": vm.children()}


def cmd_cordon(args: argparse.Namespace, ctx: Any, *, now: datetime | None = None) -> int:
    with operator_vm(args, ctx) as vm:
        vm.conn.execute(
            "INSERT INTO runner.vm_cordon (vm_id, cordoned_at) VALUES (%s, %s) ON CONFLICT (vm_id) DO NOTHING",
            (vm.vm_id, now or datetime.now(UTC)),
        )
    ctx.out.fact("vm.cordon", {"vm_id": vm.vm_id, "state": "cordoned", **_counts(vm)})
    return EXIT_OK


def cmd_uncordon(args: argparse.Namespace, ctx: Any) -> int:
    with operator_vm(args, ctx) as vm:
        vm.conn.execute("DELETE FROM runner.vm_cordon WHERE vm_id = %s", (vm.vm_id,))
        replace = vm.conn.execute("SELECT 1 FROM runner.vm_replace_request WHERE vm_id = %s", (vm.vm_id,)).fetchone()
    ctx.out.fact("vm.uncordon", {"vm_id": vm.vm_id, "state": "open" if replace is None else "replace", **_counts(vm)})
    return EXIT_OK
