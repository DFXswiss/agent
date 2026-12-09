"""Jobs of the webhooks area (ADR-027 section 4; ADR-798 addendum 1, A1.3a).

- `webhooks.seal` (at the start and every `SEAL_INTERVAL_SECONDS`): seals the routed fields of GitHub deliveries that
  were stored in the clear before migration `0102_github_delivery_sealed` for the newest certified epoch of the
  platform key and empties their clear columns (`store.seal_clear`), batch after batch until none is left or no epoch
  is certified. A pass logs how many rows it sealed (`webhooks.seal rows=…`), never a repository.
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.webhooks import store

LOG = logging.getLogger("agent_hub.webhooks")
SEAL_INTERVAL_SECONDS = 600.0


def seal(context: Any) -> int:
    """One pass of `webhooks.seal` (module docstring): the rows it sealed."""
    total = 0
    while True:
        with transaction(context.pool) as connection:
            done = store.seal_clear(connection)
        total += done
        if done < store.SEAL_BATCH:
            break
    if total:
        LOG.info("webhooks.seal rows=%d", total)
    return total


JOBS = (Job("webhooks.seal", SEAL_INTERVAL_SECONDS, seal, initial_delay_seconds=30.0),)
