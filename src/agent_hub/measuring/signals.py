"""After-commit work of the measuring runs on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `measuring.moved` (`rules.MOVED`; `job_id` or `run_id`): the hub stored that a VM is there, ended or was lost, or that
  a run got its plan, moved on or ended. The notification worker then ends the standstills that are over by it
  (`agent_hub.measuring.standstill.moved`), right after the answer: the device's request sends the signal and no more,
  and a failure of the work is logged there and reaches neither the request nor its transaction. After what happened to
  the VM of a job it also takes the rows off the page that waited for it (`agent_hub.measuring.renewal.there`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.measuring import renewal, rules, standstill
from agent_hub.notifications import signals as worker


def on_moved(_name: str, ids: Mapping[str, Any]) -> None:
    run, job = ids.get("run_id"), ids.get("job_id")
    if job is not None:
        worker.queue(lambda context: renewal.there(context, job))
    worker.queue(lambda context: standstill.moved(context, run=run, job=job))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {rules.MOVED: [on_moved]}
