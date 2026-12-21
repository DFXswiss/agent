-- 20261219172651_session_vm_occupying: the occupying sessions by VM, for the platform overview's count of the sessions of each VM within 100 ms
-- requires: 20261216220500_central_build_device
-- transaction: none
--
-- `GET /v1/platform/fleet` (`agent_hub.platform.fleet`) counts per workgroup VM its occupying sessions, in its VM read
-- and in its summary. `hub.session` had no index by `vm_id`, so each count read the sessions of the whole history
-- (KONZEPT E-66 keeps every session): at 300 devices, 750 VMs and 520,000 sessions one statement of the route took more
-- than 20 s on a work VM with 4 cores (rule E-87, ADR-1191). `session_vm_occupying` holds only the sessions in a state
-- that takes a place on a VM, by VM: a count reads the few sessions on that VM now. The predicate names the states of
-- `agent_hub.scheduler.occupancy.OCCUPYING` as literals, as the reads write them (`fleet.OCCUPYING_SQL`), so the planner
-- uses the index with every plan.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_vm_occupying;
CREATE INDEX CONCURRENTLY session_vm_occupying ON hub.session (vm_id)
  WHERE vm_id IS NOT NULL AND state IN ('requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting',
  'prompt_delivering', 'working', 'idle', 'resuming', 'stopping');
