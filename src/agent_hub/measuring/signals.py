"""After-commit work of the measuring runs on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `measuring.moved` (`rules.MOVED`; `job_id` or `run_id`): the hub stored that a VM is there, ended or was lost, or that
  a run got its plan, moved on or ended. The notification worker then ends the standstills that are over by it
  (`agent_hub.measuring.standstill.moved`), right after the answer: the device's request sends the signal and no more,
  and a failure of the work is logged there and reaches neither the request nor its transaction. What happened to the VM
  of a job may also take rows off the page that waited for it (`agent_hub.measuring.waits.moved`).
- `measuring.rows` (`told.SIGNAL`; `org_id`, also `repo_id` and `number`, or `unread`): the rows of develop that need a
  person may be others. The job `measuring.waits` derives them at once (`agent_hub.measuring.waits`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.measuring import rules, standstill, told, waits
from agent_hub.notifications import signals as worker


def on_moved(_name: str, ids: Mapping[str, Any]) -> None:
    run, job = ids.get("run_id"), ids.get("job_id")
    if job is not None:
        worker.queue(lambda context: waits.moved(context, job))
    worker.queue(lambda context: standstill.moved(context, run=run, job=job))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    rules.MOVED: [on_moved],
    told.SIGNAL: [told.on_rows],
}
