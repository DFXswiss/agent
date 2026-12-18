"""The jobs of the failover area (ADR-087, ADR-371; ADR-027 section 4 `<area>/jobs.py:JOBS`).

`failover.sweep` runs `agent_hub.failover.sweep.sweep` every `INTERVAL_SECONDS` in every hub process: it interrupts
the active sessions of failed devices, moves their tasks to another device when one can take them and clears the
interruption of sessions whose device came back. `failover.watchdog` runs `agent_hub.failover.watchdog.run` every
`WATCHDOG_SECONDS`: it ends a session that stays in a transitional state longer than allowed and lets the platform
start it again (HOT-51). `sessions.overflow` runs `agent_hub.sessions.overflow.run` every
`overflow.INTERVAL_SECONDS`: it ends a session whose conversation stays too long for the model and lets the platform
start it again with a new conversation (ADR-064 section 1a). Concurrent runs of several processes skip the tasks and
sessions another one holds (`FOR NO KEY UPDATE SKIP LOCKED`, `taskstate.ROW_LOCK`).
"""

from __future__ import annotations

from agent_hub.failover import watchdog
from agent_hub.failover.sweep import sweep
from agent_hub.jobs import Job
from agent_hub.sessions import overflow

INTERVAL_SECONDS = 15.0
WATCHDOG_SECONDS = 30.0

JOBS = (
    Job("failover.sweep", INTERVAL_SECONDS, sweep, initial_delay_seconds=15.0),
    Job("failover.watchdog", WATCHDOG_SECONDS, watchdog.run, initial_delay_seconds=30.0),
    Job("sessions.overflow", overflow.INTERVAL_SECONDS, overflow.run, initial_delay_seconds=45.0),
)
