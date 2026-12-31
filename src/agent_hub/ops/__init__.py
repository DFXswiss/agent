"""The operations page (ADR-4753; 08-monitoring.md section 8): the state of every item the hub knows, kept in
`hub.ops_item` before a page asks for it.

- `store` - the row contract, the one function every writer uses (`write`) and the read of the route;
- `collect` - what the hub itself knows: the runner devices, its own environment and the waiting subscriptions;
- `jobs` - the jobs `ops.collect` and `ops.log_access`;
- `signals` - a device that came or went or reported another capacity wakes the collection at once;
- `routes` - `GET /v1/platform/operations`.

This module holds only names, so every area may import it to wake the collection.
"""

COLLECT_JOB = "ops.collect"
"""The wakeable job that collects the items (`agent_hub.jobs.wake`): called after the commit of a change it shows."""
