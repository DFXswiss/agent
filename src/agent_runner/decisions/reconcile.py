"""Reconcile step `decisions` (order 35, after the logs and wraps were verified, before the assignments and sessions):
the hub's decisions of the device state (ADR-820, work package WP-00; `agent_runner.decisions`).

Each device state of an active device is read: its `decisions` are held for `require` and kept in the home, so every
area reads the same values and a restart keeps them. The step changes nothing while they are the same.

- New values while the daemon ran with others: the daemon restarts itself through its check of itself
  (`selfcheck.tasks.ask`, reason `REASON`, bounded like every self-restart), because the areas that read a value when
  they start (the VM manager, the work VM service, the dedicated Macs, the checkpoints) take it only then;
  `runner.decisions changed leaves=<n>`. While the bound of the self-restarts holds the restart back (`ask` answers
  False, `runner.alert self_restart_held`), the restart stays pending and the step asks again at every run until it
  comes (`selfcheck.check.SelfCheck.ask`). The first values of a daemon that had none need no restart: those areas
  could not start without them and start now.
- A device state without the field (an older hub): no value is held any more and the file is removed. One whose leaves
  are not all there: only those it names are held. Running work is left alone, and new work that needs a missing value
  is refused (`decision_missing <field>`). The step logs `runner.decisions decision_missing field=<field>` and reports
  the audit row `runner.alert` `{alert: "decision_missing"}` once per change, so the hub shows it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner import decisions
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep

REASON = "decisions"
"""The reason of the self-restart for new decisions (`selfcheck.check.ASKED_REASONS`)."""
ALERT = "decision_missing"
"""The alert of the audit row `runner.alert` while decisions are missing."""


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.decisions {text}\n")
    context.log.flush()


def missing(found: dict[str, object] | None) -> list[str]:
    """The leaves the hub did not name (`decisions` for the whole section)."""
    if found is None:
        return [decisions.FIELD]
    return sorted(name for name in decisions.LEAVES if name not in found)


async def _alert(run: Run, field: str, count: int) -> None:
    """The audit row `runner.alert` `{alert: decision_missing, value: <missing leaves>}` with the device as target; a
    store that cannot take it leaves the line `runner.decisions alert_unrecorded`."""
    identity = getattr(run.context, "identity", None)
    device = getattr(getattr(identity, "device", None), "id", None)
    body = {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": "device",
        "target_id": str(device),
        "detail": {"alert": ALERT, "value": count},
    }
    try:
        async with run.pool.connection() as conn, conn.transaction():
            await run.sync.enqueue(conn, "audit", body)
    except Exception as exc:
        _line(run.context, f"alert_unrecorded field={field} error={type(exc).__name__}")


REPORTED = "_decisions_reported"
"""The context attribute with the missing leaves this daemon reported last (once per change, also at its start)."""
PENDING = "_decisions_restart_pending"
"""The context attribute set while a restart for new decisions was asked for and held back by the bound."""


async def _restart(run: Run, ask: Any) -> None:
    """Ask for the restart of new decisions; it stays pending until `ask` answers True (module docstring)."""
    if ask is None:
        from agent_runner.selfcheck import tasks as selfcheck_tasks  # noqa: PLC0415 - the check imports the areas

        ask = selfcheck_tasks.ask
    setattr(run.context, PENDING, True)
    if await ask(run.context, REASON, 0.0):
        setattr(run.context, PENDING, False)


async def decisions_step(run: Run, ask: Any = None) -> None:
    """The step (module docstring)."""
    if run.desired is None:
        return
    found = decisions.parse(run.desired.get(decisions.FIELD))
    before = decisions.current()
    gaps = missing(found)
    if gaps and getattr(run.context, REPORTED, None) != gaps:
        setattr(run.context, REPORTED, gaps)
        _line(run.context, f"decision_missing field={gaps[0]} leaves={len(gaps)}")
        await _alert(run, gaps[0], len(gaps))
    if found == before:
        if getattr(run.context, PENDING, False):
            await _restart(run, ask)
        return
    decisions.install(found)
    home = run.context.config.home
    await asyncio.to_thread(decisions.write, home, found)
    if not gaps:
        setattr(run.context, REPORTED, gaps)
        _line(run.context, f"changed leaves={len(found or {})}")
    if before is None or found is None:
        return  # first values: the areas start with them; none: running work is left alone, new work refused
    await _restart(run, ask)


STEPS = [ReconcileStep(35, "decisions", decisions_step)]
