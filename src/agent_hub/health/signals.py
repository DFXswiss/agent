"""After-commit work of the health area on internal signals (ADR-027 section 4, ADR-4753): everything that can change
how many subscriptions wait for their owner (`agent_hub.health.subscriptions`) runs the job that counts them now,
instead of up to `subscriptions.REFRESH_SECONDS` later:

- `subscription.reported` (`agent_hub.usage.outbox`): a device's report stored, changed or cleared the need, the
  reading or the failure of a subscription of `owner_id`, or the job `subscriptions.outcomes` named the failure of one
  no device reported in time (a first outcome lists the record); only the owner the job counts wakes it;
- `access.candidate_rows` (`agent_hub.models.candidate_rows`): a subscription record or its use was written, or an entry
  of a membership log or of the platform log, on which the verdict of a record depends;
- `access.pending` (`agent_hub.models.pending`): the provider blocked a subscription, a block ended or a record was
  stored, whether or not a live session is on it (`pending.announce`).

The subscribers only wake the job, whose passes keep `agent_hub.ops.SPACING_SECONDS` apart, and never hold up the
emitter."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.health import subscriptions
from agent_hub.jobs import wake
from agent_hub.models import candidate_rows, pending
from agent_hub.usage.outbox import REPORTED


def on_reported(_name: str, ids: Mapping[str, Any]) -> None:
    """`subscription.reported`: count again when the job counts this owner's subscriptions."""
    if subscriptions.STATES.counts(ids["owner_id"]):
        wake(subscriptions.JOB)


def on_access(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.candidate_rows`, `access.pending`: count again."""
    wake(subscriptions.JOB)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    REPORTED: [on_reported],
    candidate_rows.SIGNAL: [on_access],
    pending.SIGNAL: [on_access],
}
