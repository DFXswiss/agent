"""The job of the capacity area (ADR-631 section 4; ADR-027 section 4 `<area>/jobs.py:JOBS`).

`capacity.rebalance` runs `agent_hub.capacity.rebalance.run` every `INTERVAL_SECONDS` in every hub process, like
`failover.sweep`. It asks for the releases of ADR-631 only while the hub runs with `AGENT_HUB_CAPACITY_MOVE=1`; with
the gate off it clears the release marks nobody answered (`marks.expire`), so switching the gate off strands no mark,
and asks only for the releases of the queue rule of ADR-953 (`agent_hub.capacity.stuck`, a task whose work VM start is
stuck), which runs in every round whatever the gate says. Concurrent runs of several processes skip the tasks and
sessions another one holds (`FOR UPDATE SKIP LOCKED`) and book the room under the audit lock.
"""

from __future__ import annotations

from agent_hub.capacity.rebalance import INTERVAL_SECONDS, run
from agent_hub.jobs import Job

JOBS = (Job("capacity.rebalance", INTERVAL_SECONDS, run, initial_delay_seconds=INTERVAL_SECONDS),)
