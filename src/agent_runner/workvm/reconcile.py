"""Reconcile step `workvm` (order 45: before the sessions step, so a closed task's VMs go before its sessions stop;
KOR-43, ADR-080 sections 4 and 5). The hub's stop hint may stop a session of the closed task before this step sees
the closed task: its VMs then go at once with the session (`session_state.py`, reason `task_closed` when the last
desired state already named the task closed, else `session_ended`).

On every desired state of the hub:

- **closed tasks**: a session listed with `task_closed: true` names a closed task; every VM of that task (task,
  session, run and browser VMs) is deleted at once with the reason `task_closed`, and its test runs end `cancelled`.
  A VM the hub placed on this device goes with its placement, which the hub ends with the task.
- **credit**: on a platform device every running work VM of an organization whose credit is used up is stopped at
  once (`credit_exhausted`: no RAM, no runtime billed); running test runs end `cancelled` within one poll
  (`testrun.TestRuns`). The VM is deleted after the idle time unless the resumed session uses it again.
- **platform browser** (KOR-44): the browser sessions of a closed task close (`task_closed`) and those of an
  organization without credit close (`credit_exhausted`); their VMs go with them (`browser.Browsers`).

Both credit passes leave the VMs of this device alone while the volume of the slot homes is away (`WorkVms.volume_away`,
HOT-25): the next desired state after it is back stops and closes them. A VM the hub placed on another device
(`placed_source`) has no disk on that volume and ends all the same.

The hub is untrusted (00-overview.md section 3): it can only make the device give up its own VMs early.

Reconcile step `work_placements` (order 77, after the sessions and the placed test runs): the device carries out the
work VMs the hub placed on it and ends those it no longer lists (`agent_runner.workvm.placed_target`, ML-18, rule E-92).
An empty list ends the placements that live here, also one whose stopped VM a restart left (`WorkVms.placed_left`); on
a device without any it changes nothing. A desired state without the section says nothing about them and ends none.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.workvm import records
from agent_runner.workvm.manager import OWNED_SCOPES, WorkVms
from agent_runner.workvm.placed_target import SECTION, existing_placed_target, placed_target_for
from agent_runner.workvm.service import browsers_of, existing, runs_of

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def closed_tasks(desired: Mapping[str, Any]) -> list[str]:
    """The tasks the desired state names closed (malformed entries are ignored), in order."""
    sessions = desired.get("sessions")
    found: list[str] = []
    for item in sessions if isinstance(sessions, list) else []:
        if not isinstance(item, Mapping) or item.get("task_closed") is not True:
            continue
        task_id = item.get("task_id")
        if isinstance(task_id, str) and _UUID_RE.fullmatch(task_id) and task_id not in found:
            found.append(task_id)
    return found


async def credit_pass(workvms: WorkVms) -> list[str]:
    """End the running work VMs of exhausted organizations (module docstring; deleted, never kept stopped:
    `WorkVms.retire`, ADR-5782); returns their IDs. Only those on other devices while the volume of the slot homes is
    away (`WorkVms.volume_away`): a deletion there counts as done while the disk stays; the next desired state ends
    them."""
    stopped: list[str] = []
    listed = records.placed if await workvms.volume_away() else records.every
    for vm in await listed(workvms.deps.db, "running"):
        if (
            vm.scope not in OWNED_SCOPES
            and workvms.deps.exhausted(vm.org_id)
            and await workvms.retire(vm, reason="credit_exhausted")
        ):
            stopped.append(vm.id)
    return stopped


async def step(run: Run) -> None:
    workvms = existing(run.context)
    if run.desired is None or workvms is None:
        return
    runs = runs_of(run.context, workvms)
    browsers = browsers_of(run.context, workvms)
    for task_id in closed_tasks(run.desired):
        runs.cancel(reason="task_closed", task_id=task_id)
        await browsers.close_task(task_id)
        await workvms.close_task(task_id)
    await browsers.credit_pass()
    await credit_pass(workvms)


async def placements_step(run: Run) -> None:
    orders = None if run.desired is None else run.desired.get(SECTION)
    if orders is None:
        return
    workvms = existing(run.context)
    judged = orders or (workvms is not None and workvms.placed_left)
    target = placed_target_for(run.context) if judged else existing_placed_target(run.context)
    if target is not None:
        target.follow(orders)


STEPS = [ReconcileStep(45, "workvm", step), ReconcileStep(77, SECTION, placements_step)]
