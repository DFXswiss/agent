"""The operations page (ADR-4753; 08-monitoring.md section 8): the state of every item the hub knows, kept in
`hub.ops_item` before a page asks for it.

- `store` - the row contract, the one function every writer uses (`write`) and the read of the route;
- `collect` - what the hub itself knows: the runner devices, its own environment and the waiting subscriptions;
- `jobs` - the jobs `ops.collect` and `ops.log_access`;
- `signals` - a device that came or went, reported another capacity or changed whether it is reachable wakes the
  collection at once;
- `routes` - `GET /v1/platform/operations`.

This module holds only names, so every area may import it to wake the collection.
"""

COLLECT_JOB = "ops.collect"
"""The wakeable job that collects the items (`agent_hub.jobs.wake`): called after the commit of a change it shows."""
SPACING_SECONDS = 0.4
"""The least time between the beginnings of two passes of the collection, and of the count of the waiting subscriptions
before it (`agent_hub.jobs.Job.spacing_seconds`): a change that takes both still reaches the page in under a second, and
many devices that report at once start at most 2.5 passes a second, never one each."""
