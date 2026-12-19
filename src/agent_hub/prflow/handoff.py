"""Step 4 of ADR-1661: a recorded merge request enters the hub's merge queue (ADR-1660 section 3).

While the switch `hub_pr_merge_handoff` is on (and the shadow's own switch `hub_pr_orchestration`), the job
`prflow.shadow` hands every `merge_request` intent it has just recorded to
`agent_hub.merging.requests.enqueue_automatic` with the origin `coordinator` and the intent's key as idempotency key.
The queue pins the request to the organization, the workgroup, the repository, the number, the base and the head, and
the single merge executor revalidates everything right before its write; the handoff decides nothing beyond that call.
An outcome per intent:

- `needs_person`: a release step (`needs_person` true). The queue refuses a release base for the hub's own paths, and a
  release stays a person's request through the Agent; nothing is called.
- `unlinked`: no task links the pull request (`hub.core_pull_task`), so it has no workgroup; it stays a person's
  request.
- `enqueued`: the queue took the request, or answered the first request of the same key (a repeated pass).
- `refused:<reason>`: the queue refused it - `not_open`, `base_mismatch`, `stale_head` (the reader's row moved since the
  plan), `duplicate` (a live request of the pull request exists, a person's for example), `frozen`, `request_invalid`
  (a repository outside the mandate) or `not_found`. A refused handoff is not tried again for the same head: the next
  head is planned anew, and a person can always ask through the Agent.

- `not_production`: the hub runs outside production (`agent_hub.merging.policy.real_dfx`, the owner's rule of
  2026-12-19): DEV and STG have no real access to a DFX repository, so nothing enters the queue.

Each call runs in a savepoint, so a refusal leaves the pull request's recorded intents in place. Off, nothing is called.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.merging import policy, requests

from .plan import Intent
from .store import Pull

ORIGIN = "coordinator"
_WORKGROUP = (
    "SELECT t.wg_id FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
    " WHERE ct.repo_id = %s AND ct.number = %s ORDER BY ct.at DESC, ct.id DESC LIMIT 1"
)
"""The workgroup of the newest task linked to the pull request."""


def workgroup(connection: Any, pull: Pull) -> UUID | None:
    row = connection.execute(_WORKGROUP, (pull.repo_id, pull.view.number)).fetchone()
    return None if row is None else cast(UUID, row[0])


def hand_over(connection: Any, pull: Pull, intents: Sequence[Intent], now: datetime) -> list[str]:
    """The outcome of every `merge_request` among `intents` (module docstring), in their order."""
    outcomes: list[str] = []
    for intent in intents:
        if intent.kind != "merge_request":
            continue
        if intent.detail.get("needs_person") != "false":
            outcomes.append("needs_person")
            continue
        if not policy.real_dfx() and not policy.synthetic(pull.full_name):
            outcomes.append(policy.NotProduction.code)
            continue
        wg = workgroup(connection, pull)
        if wg is None:
            outcomes.append("unlinked")
            continue
        try:
            with connection.transaction():
                requests.enqueue_automatic(
                    connection,
                    wg,
                    origin=ORIGIN,
                    repo=pull.full_name,
                    number=pull.view.number,
                    base=pull.view.base,
                    head_sha=intent.head_sha,
                    key=intent.key,
                    now=now,
                )
        except HubError as error:
            detail = error.detail if isinstance(error.detail, dict) else {}
            outcomes.append(f"refused:{detail.get('reason') or error.code}")
            continue
        outcomes.append("enqueued")
    return outcomes
