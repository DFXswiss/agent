"""The operations page (ADR-4753; 08-monitoring.md section 8): the state of every item the hub knows, kept in
`hub.ops_item` before a page asks for it.

- `store` - the row contract, the one function every writer uses (`write`) and the read of the route;
- `collect` - what the hub itself knows: the runner devices, its own environment and the waiting subscriptions;
- `sources` - the registered operations sources (`agent_hub.opssources`), one item each;
- `alerts` - the firing alerts of the platform's alert rules (`agent_hub.alerts`), one item each, and whether the hub
  still evaluates the rules;
- `jobs` - the jobs `ops.collect`, `ops.sources`, `ops.alerts` and `ops.log_access`;
- `signals` - a device that came or went, reported another capacity or changed whether it is reachable wakes the
  collection at once, and one that came, went or connected anew the job of the alerts too;
- `told` - the events that wake these jobs and the items each is about, and `watch` - a change no event told is logged
  as a defect;
- `routes` - `GET /v1/platform/operations` and its search.

This module holds only names, so every area may import it to wake the collection.
"""

COLLECT_JOB = "ops.collect"
"""The wakeable job that collects the items (`agent_hub.ops.told.tell`): woken after the commit of a change it shows."""
SOURCES_JOB = "ops.sources"
"""The wakeable job that stores the items of the registered operations sources: woken by every stored result."""
ALERTS_JOB = "ops.alerts"
"""The wakeable job that stores the items of the firing alerts: woken by every pass of `alerts.evaluate`, by one of
`alerts.connections` that changed the list, and by a device that came, went or connected anew (`signals`)."""
SPACING_SECONDS = 0.4
"""The least time between the beginnings of two passes of each of these jobs, and of the count of the waiting
subscriptions before the collection (`agent_hub.jobs.Job.spacing_seconds`): a change that takes the count and the
collection still reaches the page in under a second, and many devices that report at once start at most 2.5 passes a
second, never one each."""
