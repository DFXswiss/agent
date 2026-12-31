"""The hub leads every open pull request of a task (ADR-1417 addendum of 2026-12-24, ADR-098 addendum of 2026-12-24).

Each pass of `coordinator.sweep` first switches the working mode `coordinator` on for the tasks whose open pull requests
nobody leads (`enrol`), so the machine of ADR-1417 drives them from the next decision on; there is no second machine. A
pull request qualifies (`_WANTED`) when

- the hub leads the pull requests of its responsible task's workgroup: that workgroup's setting is on
  (`hubleads`, the owner's order of 2026-12-28; off without a row). While no workgroup has it on, the statement reads
  nothing else (`hubleads.ANY_ON`, checked once before the rest);
- it is open, in a listed, coordinated core repository, also while it waits for a person (`agent_hub.personwaits`),
  which holds only its Ready and its merge (ADR-3398);
- its head is not known to add nothing to its base (`store.UNCHANGED`): a draft on its empty first commit has no job for
  the machine to give, so its task keeps the rules of a task without the mode until its first push;
- its responsible task (`hub.core_pull.responsible_task`, the one rule of ADR-1137 section 6) opened it or is named by
  its title, so the machine decides it (`store._TASK_LINK`), and is not closed;
- the task has no row of the mode yet, or one that ended because its chooser lost the right to write (`chooser_left`) or
  because the workgroup's setting went off (`hub_leads_off`, `agent_hub.coordinator.withdraw`): a mode a person switched
  off stays off, which is how a person takes a task out of the hub's hands;
- the task does not have the mode `monitor` on, whose turns are its check's;
- the task is no running review of a release (`agent_hub.release.review_runs`), which takes no working mode.

An open pull request left out here has no job of the machine, but it does not rest while the switch `open_pull_guard` is
on: ADR-1517's guard orders its task's session every hour, or starts one, and reopens a closed task, whether the mode is
still on its row or not (ADR-3398 names each case). It leaves alone a pull request that waits for a person, and one no
task is responsible for has nobody.

The mode is recorded with the way `hub` and the task's owner as its chooser, audited `task.mode_on` with the hub as its
actor, and the task's devices are told as for every other change of a mode (`modes.choice.announce`). At most `LIMIT`
tasks per pass, each in a transaction of its own that only tries the global audit lock and the task's row (`FOR NO KEY
UPDATE NOWAIT`) and reads the pull request again under them: no request waits for this job (ADR-1191 section 3). While
another transaction holds either lock, or when the switch fails, the task is left for the next pass; the failure is
logged with the task's ID. A task the hub took back goes on from its kept driver state (`modes.switch_on`), whose lock
of the mode's row waits for nobody either: only a row that is on is held without the audit lock (`store.ROW`), and under
the two locks this row is off or missing.
"""

from __future__ import annotations

import logging
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld
from agent_hub.db.pool import transaction
from agent_hub.modes import catalog, choice
from agent_hub.modes import store as modes
from agent_hub.modes.catalog import Mode
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, try_lock_task

from . import hubleads, store

LOG = logging.getLogger("agent_hub.coordinator")
LIMIT = 20
MONITOR = "monitor"
_WANTED = (
    "SELECT DISTINCT t.id FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " JOIN hub.task t ON t.id = p.responsible_task"
    " JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id AND ct.number = p.number AND ct.task_id = t.id"
    f" WHERE {hubleads.ANY_ON} AND p.state = 'open' AND t.state <> 'closed' AND {hubleads.on('t.wg_id')}"
    " AND " + store._TASK_LINK + "{task}"
    " AND NOT "
    + store.UNCHANGED
    + " AND NOT EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = t.id AND ((m.mode = %(mode)s"
    " AND NOT (m.state = 'off' AND m.reason = ANY(%(ended)s))) OR (m.mode = %(monitor)s AND m.state = 'on')))"
    " AND NOT EXISTS (SELECT 1 FROM hub.release_review_run v WHERE v.task_id = t.id"
    " AND (v.state = 'running' OR v.closing))"
    " ORDER BY t.id LIMIT %(limit)s"
)
"""The tasks to switch the mode on for (module docstring), from the open pull requests (`core_pull_open_number`)."""
_ALL = _WANTED.format(task="")
_ONE = _WANTED.format(task=" AND t.id = %(task)s")


def _params(limit: int, task: UUID | None = None) -> dict[str, Any]:
    ended = list(modes.ENDED_BY_HUB)
    return {"mode": store.MODE, "ended": ended, "monitor": MONITOR, "limit": limit, "task": task}


def wanted(connection: store.Connection, limit: int = LIMIT) -> list[UUID]:
    """At most `limit` tasks the hub is to lead and does not yet (`_WANTED`), by their IDs: a task it switches on drops
    out, so the next pass takes the next ones."""
    return [cast(UUID, row[0]) for row in connection.execute(_ALL, _params(limit)).fetchall()]


def _switch_on(context: Any, task_id: UUID, mode: Mode, effects: Effects) -> bool:
    """The mode on for one task, in a transaction of its own (module docstring); whether it changed."""
    with transaction(context.pool) as connection:
        task = try_lock_task(connection, task_id)
        if task is None or connection.execute(_ONE, _params(1, task_id)).fetchone() is None:
            return False
        chosen = modes.Choice(chosen_by=task.owner_id, way=modes.HUB_WAY)
        _record, changed = modes.switch_on(connection, task, mode, chosen, actor=HUB, now=context.clock())
        if changed:
            choice.announce(connection, effects, task)
        return changed


def enrol(context: Any) -> int:
    """One pass (module docstring); the number of tasks the hub leads from now on."""
    mode = cast(Mode, catalog.find(store.MODE, False))
    try:
        with transaction(context.pool) as connection:
            tasks = wanted(connection)
    except Exception:  # logged; the pass still decides every task that has the mode, and the next one reads again
        LOG.exception("coordinator.enrol reading the tasks failed")
        return 0
    changed = 0
    for task_id in tasks:
        effects = Effects()
        try:
            changed += _switch_on(context, task_id, mode, effects)
        except (AuditHeld, psycopg.errors.LockNotAvailable):  # the audit lock or the task is held: the next pass
            continue
        except Exception:  # one task's failure is logged with its ID and never stops the others
            LOG.exception("coordinator.enrol task=%s failed", task_id)
            continue
        effects.flush()
    return changed
