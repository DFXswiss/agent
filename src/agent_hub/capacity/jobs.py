"""The job of the capacity area (ADR-631 section 4; ADR-027 section 4 `<area>/jobs.py:JOBS`).

`capacity.rebalance` runs `agent_hub.capacity.rebalance.run` every `INTERVAL_SECONDS` in every hub process, like
`failover.sweep`. Every round it clears the release marks nobody answered (`marks.expire`), asks for the releases of
the queue rule of ADR-953 (`agent_hub.capacity.stuck`, a task whose work VM start is stuck) and then for those of
ADR-631 (short devices); there is no gate (ADR-1284). Concurrent runs of several processes skip the tasks and
sessions another one holds (`FOR NO KEY UPDATE SKIP LOCKED`, `taskstate.ROW_LOCK`) and book the room under the
audit lock, which the job takes only without waiting (`marks.audit_lock`): while another transaction holds it, the
step ends and the next round asks (ADR-1191).
"""

from __future__ import annotations

from agent_hub.capacity.rebalance import INTERVAL_SECONDS, run
from agent_hub.jobs import Job

JOBS = (Job("capacity.rebalance", INTERVAL_SECONDS, run, initial_delay_seconds=INTERVAL_SECONDS),)
