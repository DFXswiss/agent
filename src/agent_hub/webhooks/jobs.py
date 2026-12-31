"""The job of the webhooks area (ADR-027 section 4 `<area>/jobs.py:JOBS`).

`webhooks.relay` hands the stored GitHub deliveries on to the readers of today after their commit, outside the
request (ADR-1937 section 4.5, `agent_hub.webhooks.relay`).

**Woken by the delivery.** The transaction that stores a delivery announces it (`store.announce`), the announcement
leaves with the commit over the hub's live bus (`agent_hub.stream.bus`, the channel `hub_deliveries`), and the
listener of every hub process wakes the job (`agent_hub.stream.service`, `agent_hub.jobs.wake`): the pass begins when
the delivery is committed, and a wake during a pass is followed by another pass. The pass itself is the one of before,
with its order, its transaction per delivery, its lock and its position.

**A full pass** (`relay.PASS_LIMIT` deliveries) wakes the job itself (`relay.run_job`): the announcements of many
deliveries are one wake-up, so what such a pass left behind is handed on by the next pass at once, not by the timer.

**The timed pass** every `relay.PASS_SECONDS` stays as the safety net for a notification that was lost (the
connection of the listener broke, a process started after the commit).
"""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.stream.bus import RELAY_JOB
from agent_hub.webhooks import relay

JOBS = (Job(RELAY_JOB, relay.PASS_SECONDS, relay.run_job, initial_delay_seconds=relay.PASS_SECONDS, wakeable=True),)
