"""Reconcile step `decisions` (order 35, after the logs and wraps were verified, before the assignments and sessions):
the hub's decisions of the device state (ADR-820, work package WP-00; `agent_runner.decisions`).

Each device state of an active device is read: its `decisions` are held for `require` and kept in the home, so every
area reads the same values and a restart keeps them. The step changes nothing while they are the same.

- New values while the daemon ran with others: the daemon restarts itself through its check of itself
  (`selfcheck.tasks.ask`, reason `REASON`, bounded like every self-restart), because the areas that read a value when
  they start (the VM manager, the work VM service, the dedicated Macs, the checkpoints) take it only then;
  `runner.decisions changed leaves=<n> names=<leaf>,...` names the leaves that changed. While the bound of the
  self-restarts holds the restart back (`ask` answers False, `runner.alert self_restart_held`), the restart stays
  pending and the step asks again at every run until it comes (`selfcheck.check.SelfCheck.ask`). The first values of a
  daemon that had none need no restart: those areas could not start without them and start now.
- New values of the leaves `decisions.READ_AT_USE` alone: they are held and kept, and the daemon goes on. The areas read
  them at each use, and the hub changes them without a new decision, whenever sessions begin or cease to wait for room
  (ADR-4588). On 2026-12-31 every such change restarted the runners, up to three times an hour each.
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


NAMES_CHARS = 256
"""The longest text of an audit detail value (the flat form of 02-data-model.md section 2.9)."""


def names_text(names: tuple[str, ...]) -> str:
    """The names joined by commas, as many whole names as fit in `NAMES_CHARS` (the count says how many there are)."""
    text = ""
    for name in names:
        joined = f"{text},{name}" if text else name
        if len(joined) > NAMES_CHARS:
            break
        text = joined
    return text


async def _alert(run: Run, field: str, count: int, *, alert: str = ALERT, names: tuple[str, ...] = ()) -> None:
    """The audit row `runner.alert` `{alert, value: <count>, names?}` (`decision_missing` with the missing leaves,
    `config_moved` with the former settings by name, `guest_operator_root_on` or `guest_operator_root_off`) with the
    device as target; a store
    that cannot take it leaves `alert_unrecorded`."""
    identity = getattr(run.context, "identity", None)
    device = getattr(getattr(identity, "device", None), "id", None)
    detail: dict[str, object] = {"alert": alert, "value": count}
    if names:
        detail["names"] = names_text(names)
    body = {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": "device",
        "target_id": str(device),
        "detail": detail,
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


MOVED = "_decisions_moved_reported"
"""The context attribute set once the former settings this daemon found were reported (`_moved`)."""
MOVED_ALERT = "config_moved"
OPERATOR_ROOT_ALERT = "guest_operator_root_on"
"""The alert of a device whose former `GUEST_OPERATOR_ROOT` was `on` (value 1): the hub carries that choice over once
for an organization's device, whose kind default is off."""
OPERATOR_ROOT_OFF_ALERT = "guest_operator_root_off"
"""The alert of a device whose former `GUEST_OPERATOR_ROOT` was explicitly `off` (value 0): the hub carries that choice
over once for a platform device, whose kind default is on (ADR-465 section 6)."""


async def _moved(run: Run) -> None:
    """Once per daemon: the former settings of `config.MOVED_TO_HUB` its environment still sets, as the audit row
    `runner.alert` `{alert: "config_moved", value: <count>, names: "<NAME>,..."}` and one line naming them, so an
    operator sees at the hub which device still carries a value that must be set at the hub instead
    (`PUT /v1/platform/decisions`, `PUT /v1/orgs/{org}/devices/{device}/operator-root`).

    A former explicit `GUEST_OPERATOR_ROOT` is reported as well, `on` as `runner.alert` `{alert:
    "guest_operator_root_on", value: 1}`, `off` as `{alert: "guest_operator_root_off", value: 0}`: the device decides
    nothing with it; the hub writes the override once where the value differs from the device kind's default - true for
    an organization's device, false for a platform device - while the device has no override of its own yet
    (`agent_hub.device.decisions.carry_operator_root`), so an earlier explicit choice is not lost silently; afterwards
    only the hub decides."""
    if getattr(run.context, MOVED, False):
        return
    setattr(run.context, MOVED, True)
    config = run.context.config
    names = tuple(getattr(config, "moved", ()))
    if not names:
        return
    _line(run.context, f"config_moved names={','.join(names)}")
    await _alert(run, "config_moved", len(names), alert=MOVED_ALERT, names=names)
    former = getattr(config, "moved_operator_root", None)
    if former is not None:
        alert = OPERATOR_ROOT_ALERT if former else OPERATOR_ROOT_OFF_ALERT
        _line(run.context, f"{alert} reported")
        await _alert(run, "guest_operator_root", int(former), alert=alert)


async def _restart(run: Run, ask: Any) -> None:
    """Ask for the restart of new decisions; it stays pending until `ask` answers True (module docstring)."""
    if ask is None:
        from agent_runner.selfcheck import tasks as selfcheck_tasks  # noqa: PLC0415 - the check imports the areas

        ask = selfcheck_tasks.ask
    setattr(run.context, PENDING, True)
    if await ask(run.context, REASON, 0.0):
        setattr(run.context, PENDING, False)


def changed(before: dict[str, object] | None, found: dict[str, object] | None) -> tuple[str, ...]:
    """The leaves whose value differs between two readings, sorted; one that only one of them names counts."""
    old, new = before or {}, found or {}
    return tuple(name for name in sorted({*old, *new}) if name not in old or name not in new or old[name] != new[name])


async def decisions_step(run: Run, ask: Any = None) -> None:
    """The step (module docstring)."""
    if run.desired is None:
        return
    await _moved(run)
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
    names = changed(before, found)
    if not gaps:
        setattr(run.context, REPORTED, gaps)
        named = "" if before is None else f" names={','.join(names)}"
        _line(run.context, f"changed leaves={len(found or {})}{named}")
    if before is None or found is None:
        return  # first values: the areas start with them; none: running work is left alone, new work refused
    if set(names) <= decisions.READ_AT_USE and not getattr(run.context, PENDING, False):
        return  # read at each use: nothing to restart for
    await _restart(run, ask)


STEPS = [ReconcileStep(35, "decisions", decisions_step)]
