"""The VMs of the CI checks that go on over a restart of the runner (ADR-1929, amendment of 2026-12-30).

A runner that stops leaves the VM and the job of a running check, and its CI area keeps what the next one needs
(`agent_runner.ci.keep`, `runkeep.CHECK`). The work VM reconciliation of the next start deletes every CI VM it knows
nothing of, so `spare` names these first (`WorkVms.kept_runs`, as for a test run).

The area that takes such a check up deletes its VM at the check's end. `untaken_pass` is the net below it: a VM whose
check nobody took up (the CI area is switched off, or the hub was not heard since the start) goes at the end of its
time, the deadline fixed when it was allocated."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_runner.workvm import records, runkeep


def moment(text: str) -> datetime:
    """A moment of a record; `ValueError` for one without a time zone, which no other moment compares with."""
    found = datetime.fromisoformat(text)
    if found.tzinfo is None:
        raise ValueError("no time zone")
    return found


def _spared(record: dict[str, Any] | None, task_id: str, check_id: str) -> tuple[str, datetime] | None:
    """The VM of the kept check `check_id` of the task whose job had begun and had not ended, with the end of the VM's
    time; else None, also for a record that names another check or task than its file, or another VM for the check than
    for its job: no area takes such a record up (`agent_runner.ci.keep.check_of`)."""
    begun = None if record is None or record.get("ended") is not None else record.get("begun")
    if record is None or not isinstance(begun, dict):
        return None
    try:
        if (record["owner"]["task_id"], record["check_id"]) != (task_id, check_id):
            return None
        if record["workvm_id"] != begun["workvm_id"]:
            return None
        return str(begun["workvm_id"]), moment(begun["until"])
    except (KeyError, TypeError, ValueError):
        return None


async def spare(workvms: Any, keep: runkeep.Folder | None) -> None:
    """Name the running VMs of the kept checks, before the work VM reconciliation looks at what is left over."""
    if keep is None:
        return
    for task_id, check_id in await keep.checks():
        found = _spared(await keep.get(runkeep.CHECK, task_id, check_id), task_id, check_id)
        if found is None:
            continue
        workvm_id, until = found
        vm = await records.get(workvms.deps.db, workvm_id)
        if vm is not None and (vm.scope, vm.task_id, vm.state) == ("ci", task_id, "running"):
            workvms.kept_runs.add(vm.id)
            workvms.kept_checks[vm.id] = until
            workvms.deps.log(f"runner.ci check_spared check_id={check_id} workvm_id={vm.id}")


async def untaken_pass(workvms: Any) -> None:
    """Delete each spared VM whose time is over and that is still there (module docstring); held while the volume of
    the slot homes is away, since a deletion would count as done then while the VM's disk stays."""
    now = workvms.deps.now()
    late = [workvm_id for workvm_id, until in workvms.kept_checks.items() if now >= until]
    if not late or await workvms.volume_away():
        return
    for workvm_id in late:
        vm = await records.get(workvms.deps.db, workvm_id)
        if vm is None or vm.state == "deleted" or await workvms.delete(vm, reason="ci_ended"):
            workvms.kept_checks.pop(workvm_id, None)
