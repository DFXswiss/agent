"""After-commit work of the measuring runs on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `measuring.moved` (`rules.MOVED`; `job_id` or `run_id`): the hub stored that a VM is there, ended or was lost, or that
  a run got its plan, moved on or ended. The notification worker then ends the standstills that are over by it
  (`agent_hub.measuring.standstill.moved`), right after the answer: the device's request sends the signal and no more,
  and a failure of the work is logged there and reaches neither the request nor its transaction. After what happened to
  the VM of a job it also takes the rows off the page that waited for it (`agent_hub.measuring.renewal.there`).
- `measuring.rows` (`rules.ROWS`; `org_id`, or the `job_id` of a VM a device refused): an event changed what the renewal
  of the rows rests on: a list of develop was read or refused, a pull request of a run moved, a run ended, the lead time
  is another one, or a VM that was to renew rows was refused. A refusal moves no run, so it is no `measuring.moved`.

After either the same worker tells the admins of the rows that nothing renews in time any more
(`agent_hub.measuring.expiry.warn_waiting`), so a warning that begins with an event does not wait for the next pass of
the job (KONZEPT E-105). It is queued last, so of a burst of events one look follows, and always one after the last.
The same look follows `log.appended`, since an entry of the organization's log may bring the first admin to tell, and
`notifications.preferences` (`preferences.CHANGED`), since a person may have switched the notices on.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.measuring import expiry, renewal, rules, standstill
from agent_hub.notifications import preferences
from agent_hub.notifications import signals as worker


def warn(context: Any) -> None:
    """The look after an event; one function, by which `queue_last` knows that it waits already. It comes again behind
    what waits then when another transaction held the starts of a repository for too long."""
    _told, left = expiry.warn_waiting(context)
    if left:
        worker.queue_last(warn)


def on_moved(_name: str, ids: Mapping[str, Any]) -> None:
    run, job = ids.get("run_id"), ids.get("job_id")
    if job is not None:
        worker.queue(lambda context: renewal.there(context, job))
    worker.queue(lambda context: standstill.moved(context, run=run, job=job))
    worker.queue_last(warn)


def on_look(_name: str, _ids: Mapping[str, Any]) -> None:
    worker.queue_last(warn)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    rules.MOVED: [on_moved],
    rules.ROWS: [on_look],
    "log.appended": [on_look],
    preferences.CHANGED: [on_look],
}
