"""The query function of the watchers area (ADR-906 sections 6 and 9; work package WM-16a): an entry of the extension
point `<area>/query_fields.py` (`agent_hub.tasks.query`), registered without a change to the query core.

`watchedBy(user)` is the list of the tasks a person watches: `task IN watchedBy(currentUser())` selects the tasks the
reader watches, `task NOT IN watchedBy(<user ID>)` those another person does not watch. The watchers of a task are a
relation with many values per task, so they are a list function and no field (ADR-906 section 6, "The form of a hub
field"); the rows carry no watches, so a predicate with it is the hub's alone, like `linkedTasks`. No field of the
reader's own watching is registered: `watchedBy(currentUser())` asks the same, and the per-reader object carries
`watching` for every task of an answer (`agent_hub.watchers.task_reader`).

**What it answers** is what the watcher list of each task shows (`GET /v1/tasks/{task}/watchers`,
`agent_hub.watchers.store.list_watchers`): the tasks of the person's open watches, a task only while the person
reads its workgroup (`store.reads`). The clause only ever selects among the rows of the request, which are the tasks
the caller reads - the list of a workgroup the caller reads, the counters over the workgroups the caller reads -, so
it tells the caller nothing the watcher list of such a task does not tell, and nothing of a task the caller cannot
read (invariant 2): over those rows an unknown user, a user of another organization, a person who no longer reads a
task and a member without watches all select nothing. Unlike `linkedTasks`, whose argument names a task, it needs
no list of the workgroups the caller reads: a support person, who reads a released workgroup without being a member,
gets what the watcher lists of its tasks tell that person. The sub-select names no task of the row, so the database
runs it once per request (`agent_hub.tasks.query.ROW_RE`).
"""

from __future__ import annotations

from typing import Any

from agent_hub.tasks.query import TASK, USER, QueryFunction, Reader
from agent_hub.watchers.store import reads


def _watched(_reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
    """The tasks the person `args[0]` (a user ID; `currentUser()` is resolved for the reader before) watches
    (module docstring)."""
    sql = (
        "SELECT w.task_id FROM hub.task_watcher w JOIN hub.task x ON x.id = w.task_id"
        f" WHERE w.user_id = %s AND w.ended_at IS NULL AND {reads('x.wg_id')}"
    )
    return sql, [args[0]]


FUNCTIONS = {"watchedBy": QueryFunction(TASK, args=(USER,), members=_watched)}
