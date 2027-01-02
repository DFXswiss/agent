"""After-commit work of the pulls area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `pulls.recorded` (`repo_id`, `number`): a committed review record wrote its row of `hub.core_review`
  (`agent_hub.records.store.decide_review`), which moved the pull request's `changed_at` and so made the kept facts of
  its head stale (`agent_hub.automerge.hubfacts.fresh`). Nothing on GitHub changes with a record, so no delivery asks
  the reader for the pull request: the subscriber puts it into the reader's dirty queue (`queue.QUEUE`, reason
  `review`, through `handoff.enqueue`), and the central reader reads it and builds its facts again (E-93: the reader
  alone reads GitHub). In memory only, no statement and no call: the request that recorded answers as before, and a
  full queue refuses the key as for a delivery (the reconciliation reads it). `enqueue` also names the pull request to
  the job of the stored decisions (`agent_hub.pulls.told.announce`), whose next pass begins at once and stores what the
  page says of the reviews, so no request has to combine them (KONZEPT E-101). The same subscriber asks the hub's
  decision on Ready and merge for the pull request (`agent_hub.automerge.recorddecide.ask`, memory only): a review
  record is often the last merge condition, and the merge follows it at once, not the reader's read (ADR-695, addendum
  of 2027-01-02). The signal may carry what the record's transaction saw (`record`, `head`, `before_us`, `digest`).
- `task.links` (`task_id`; `agent_hub.sessions.taskstate.LINKS_SIGNAL`): another person is responsible for a task, or a
  link of it changed. Its ended pull requests stand in no figure of the page, but in the chart over time, which counts
  each for the person responsible today: `agent_hub.pulls.course.ask` begins that count at once (KONZEPT E-105). One
  entry in memory.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.pulls import course, handoff
from agent_hub.pulls.queue import Key
from agent_hub.sessions.taskstate import LINKS_SIGNAL

RECORDED = "pulls.recorded"
"""The signal the registration of a review record emits after its commit (`agent_hub.operations.review_records`)."""
REASON = "review"
"""The reason of the queued read (`queue.REASONS`): a review of the pull request, as a review delivery's."""


def on_recorded(_name: str, ids: Mapping[str, Any]) -> None:
    """`pulls.recorded`: the pull request `repo_id`/`number` into the reader's dirty queue and, with its announcement,
    to the next pass of the stored decisions (module docstring); and to the hub's decision on Ready and merge, which
    begins at once (`agent_hub.automerge.recorddecide.ask`, ADR-695, addendum of 2027-01-02), with what the record's
    transaction saw of the pull request where the signal carries it (`ownrecord.Seen.ids`). The decision is asked
    first: a full queue of the reader holds it back for nothing."""
    from agent_hub.automerge import ownrecord, recorddecide  # noqa: PLC0415 - auto-merge imports the pulls area

    repo, number = UUID(str(ids["repo_id"])), int(ids["number"])
    recorddecide.ask(repo, number, ownrecord.of_ids(ids))
    handoff.enqueue([handoff.Read(Key.pull(repo, number), REASON)])


def on_task_links(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.links`: the chart over time of the task's organization."""
    course.ask(UUID(str(ids["task_id"])))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {RECORDED: [on_recorded], LINKS_SIGNAL: [on_task_links]}
