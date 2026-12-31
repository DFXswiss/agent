"""After-commit work of the pulls area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `pulls.recorded` (`repo_id`, `number`): a committed review record wrote its row of `hub.core_review`
  (`agent_hub.records.store.decide_review`), which moved the pull request's `changed_at` and so made the kept facts of
  its head stale (`agent_hub.automerge.hubfacts.fresh`). Nothing on GitHub changes with a record, so no delivery asks
  the reader for the pull request: the subscriber puts it into the reader's dirty queue (`queue.QUEUE`, reason
  `review`, through `handoff.enqueue`), and the central reader reads it and builds its facts again (E-93: the reader
  alone reads GitHub). In memory only, no statement and no call: the request that recorded answers as before, and a
  full queue refuses the key as for a delivery (the reconciliation reads it). It also names the pull request to the job
  of the stored decisions (`agent_hub.evaluation.decide.again`), whose next pass begins at once and stores what the
  page says of the reviews, so no request has to combine them (KONZEPT E-101).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.pulls import handoff
from agent_hub.pulls.queue import Key

RECORDED = "pulls.recorded"
"""The signal the registration of a review record emits after its commit (`agent_hub.operations.review_records`)."""
REASON = "review"
"""The reason of the queued read (`queue.REASONS`): a review of the pull request, as a review delivery's."""


def on_recorded(_name: str, ids: Mapping[str, Any]) -> None:
    """`pulls.recorded`: the pull request `repo_id`/`number` into the reader's dirty queue and to the next pass of the
    stored decisions (module docstring)."""
    from agent_hub.evaluation import decide  # noqa: PLC0415 - its imports lead back to this area

    repo_id, number = UUID(str(ids["repo_id"])), int(ids["number"])
    handoff.enqueue([handoff.Read(Key.pull(repo_id, number), REASON)])
    decide.again(repo_id, number)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {RECORDED: [on_recorded]}
