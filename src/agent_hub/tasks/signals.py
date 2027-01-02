"""After-commit work of the tasks area on internal signals (ADR-027 section 4; ADR-4681 section 4): which resting tasks
an event elsewhere may have finished, so the job that closes or wakes them looks at them at once (`agent_hub.tasks.
looks`) and nobody waits for its hourly look.

- `device.presence` with `online` 1: the tasks of the live sessions on the device that returned;
- `pulls.changed` (`repo_id`, `number`; `agent_hub.pulls.told.announce`): once a core pull request ended, the tasks
  whose work or name is in it (`hub.core_pull_task`);
- `pr_link.ended` (`wg_id`, `epoch`, `tag`): the end of a pull request of any repository was stored with its link; the
  tasks that took part in it (`hub.pr_involvement`);
- `task.mode` (`task_id`): a working mode of the task changed;
- `vm.deleted` (`vm_id`; `agent_hub.contexts.outbox`, after the report of the device) and `device.retired`
  (`device_id`): the VMs are gone with every file on them, so an earlier main session there holds its task no more
  (`agent_hub.tasks.pending`, ADR-4681 section 8). The attention record of each idle task that had a main session on
  them is derived again at once, and a report of its agent that waited for this is booked (`Deletions`).

Two more wake the job that starts the tasks which repair an entry of a repository's lists
(`agent_hub.tasks.repair_starts`, ADR-5456) and read nothing: `task.repair_captured`, such a task was captured, and
`pulls.lists`, a list of `develop` was stored anew or its repository listed (`agent_hub.pulls.redbranch.told`).

One statement per event kind reads the tasks by an index of the event's own key, on the notification worker
(`agent_hub.notifications.signals`), so no request waits for it. Only a key that is not pending queues a piece of work,
so a pull request or a device that changes often costs one read, not one per signal. A change of the mode names its own
task and reads nothing, however short it rested. The deletion of a VM names every idle task: a booked report and the
rule of the ended pull requests wait for no such time. Of the others, a task without an open to-do that rested for less
than `REST` is left out: the pass that closes it looks at it by itself when that time ends. One with an open to-do is
named however short it rested: the pass that wakes it (`agent_hub.supervision.todos`) looks at it by itself only until
`delivered.RECENT` after `rules.GRACE`, before `REST`.
"""

from __future__ import annotations

import threading
from collections.abc import Hashable, Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.attention import signals as records
from agent_hub.db.pool import transaction
from agent_hub.jobs import wake
from agent_hub.notifications import signals as worker
from agent_hub.tasks import completion, looks, repair_starts, repairs
from agent_hub.tasks.pending import REST

_RESTING = "t.state = 'idle' AND (t.open_todos > 0 OR t.state_at <= %(rested)s)"
DEVICE_TASKS = (
    "SELECT DISTINCT t.id, t.open_todos > 0 FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    f" AND {_RESTING} WHERE s.device_id = ANY(%(key0)s::uuid[]) AND s.state NOT IN ('stopped', 'failed')"
)
"""By the partial index `session_device_open`, whose predicate names the same literal states."""
PULL_TASKS = (
    "SELECT DISTINCT t.id, t.open_todos > 0 FROM unnest(%(key0)s::uuid[], %(key1)s::int[]) AS k(repo_id, number)"
    " JOIN hub.core_pull p ON p.repo_id = k.repo_id AND p.number = k.number AND p.state <> 'open'"
    " JOIN hub.core_pull_task c ON c.repo_id = p.repo_id AND c.number = p.number"
    f" JOIN hub.task t ON t.id = c.task_id AND {_RESTING}"
)
"""By the index `core_pull_task_pull`."""
LINK_TASKS = (
    "SELECT DISTINCT t.id, t.open_todos > 0"
    " FROM unnest(%(key0)s::uuid[], %(key1)s::int[], %(key2)s::text[]) AS k(wg_id, epoch, tag)"
    " JOIN hub.pr_involvement i ON i.wg_id = k.wg_id AND i.epoch = k.epoch AND i.tag = k.tag"
    f" JOIN hub.task t ON t.id = i.task_id AND {_RESTING}"
)
"""By the index `pr_involvement_pull`."""
_ON_VM = (
    " JOIN hub.session s ON s.vm_id = {vm} AND s.vm_id IS NOT NULL AND s.depth = 0"
    " JOIN hub.task t ON t.id = s.task_id AND t.state = 'idle'"
)
"""The idle tasks of the main sessions on the VM `{vm}`, by the partial index `session_main_vm`."""
VM_TASKS = "SELECT DISTINCT t.id, t.open_todos > 0 FROM unnest(%(key0)s::text[]) AS k(vm_id)" + _ON_VM.format(
    vm="k.vm_id"
)
RETIRED_TASKS = (
    "SELECT DISTINCT t.id, t.open_todos > 0 FROM unnest(%(key0)s::uuid[]) AS k(device_id)"
    " JOIN hub.device d ON d.id = k.device_id"
    " JOIN hub.vm v ON v.device_id = d.id AND v.state = 'deleted' AND v.state_at >= d.retired_at"
    + _ON_VM.format(vm="v.id")
)
"""Of the VMs the retirement itself recorded as deleted (`agent_hub.platform.retire`), not of every one before."""


class Events[K: tuple[Hashable, ...]]:
    """The keys of one event kind whose tasks are to be read (module docstring)."""

    def __init__(self, statement: str) -> None:
        self.statement = statement
        self._lock = threading.Lock()
        self._keys: set[K] = set()

    def tell(self, key: K) -> None:
        with self._lock:
            if key in self._keys:
                return
            self._keys.add(key)
        if not worker.queue(self.read):
            with self._lock:  # no context is bound: nothing was queued, and the next signal must queue again
                self._keys.discard(key)

    def read(self, context: Any) -> None:
        """Name the tasks of every pending key for their jobs."""
        with self._lock:  # before the statement: a signal that comes while it runs gives one more read
            keys, self._keys = list(self._keys), set()
        if not keys:
            return  # an earlier piece of work read them all
        columns = {f"key{index}": [key[index] for key in keys] for index in range(len(keys[0]))}
        with transaction(context.pool) as connection:
            found = connection.execute(self.statement, {**columns, "rested": context.clock() - REST}).fetchall()
        self.changed(context, [task for task, _todos in found])
        looks.CLOSES.add(task for task, todos in found if not todos)
        looks.TODOS.add(task for task, todos in found if todos)

    def changed(self, context: Any, tasks: Sequence[UUID]) -> None:
        """What the event changes of `tasks` before their jobs look at them."""


class Deletions[K: tuple[Hashable, ...]](Events[K]):
    """The end of VMs (module docstring)."""

    def changed(self, context: Any, tasks: Sequence[UUID]) -> None:
        records.follow(context, tasks)
        with transaction(context.pool) as connection:
            booked = any(completion.report_holds(connection, task) for task in tasks)
        if booked:
            wake(records.RECHECK)  # the job that books the agents' own reports


DEVICES: Events[tuple[UUID]] = Events(DEVICE_TASKS)
PULLS: Events[tuple[UUID, int]] = Events(PULL_TASKS)
LINKS: Events[tuple[UUID, int, str]] = Events(LINK_TASKS)
VMS: Events[tuple[str]] = Deletions(VM_TASKS)
RETIRED: Events[tuple[UUID]] = Deletions(RETIRED_TASKS)


def on_presence(_name: str, ids: Mapping[str, Any]) -> None:
    if ids["online"]:
        DEVICES.tell((UUID(str(ids["device_id"])),))


def on_pull(_name: str, ids: Mapping[str, Any]) -> None:
    PULLS.tell((UUID(str(ids["repo_id"])), int(ids["number"])))


def on_link(_name: str, ids: Mapping[str, Any]) -> None:
    LINKS.tell((UUID(str(ids["wg_id"])), int(ids["epoch"]), str(ids["tag"])))


def on_mode(_name: str, ids: Mapping[str, Any]) -> None:
    task = UUID(str(ids["task_id"]))
    looks.CLOSES.add([task])
    looks.TODOS.add([task])


def on_deleted(_name: str, ids: Mapping[str, Any]) -> None:
    VMS.tell((str(ids["vm_id"]),))


def on_retired(_name: str, ids: Mapping[str, Any]) -> None:
    RETIRED.tell((UUID(str(ids["device_id"])),))


def on_repairs(_name: str, _ids: Mapping[str, Any]) -> None:
    repair_starts.look()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_presence],
    "device.retired": [on_retired],
    "vm.deleted": [on_deleted],
    "pulls.changed": [on_pull],
    "pr_link.ended": [on_link],
    "task.mode": [on_mode],
    repairs.CAPTURED_SIGNAL: [on_repairs],
    "pulls.lists": [on_repairs],
}
