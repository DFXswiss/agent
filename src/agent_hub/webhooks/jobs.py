"""The job of the webhooks area (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`webhooks.relay` hands the stored GitHub deliveries on to the readers of today after their commit, outside the
request (ADR-1937 section 4.5, `agent_hub.webhooks.relay`): one pass every `relay.PASS_SECONDS`.
"""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.webhooks import relay

JOBS = (Job("webhooks.relay", relay.PASS_SECONDS, relay.run_job, initial_delay_seconds=relay.PASS_SECONDS),)
