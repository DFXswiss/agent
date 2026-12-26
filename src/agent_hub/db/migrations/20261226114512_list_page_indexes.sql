-- 20261226114512_list_page_indexes: The indexes the pages of the monitors and of the support releases read by, built concurrently (ADR-1191)
-- requires: 0038_support
-- requires: 0057_task_modes
-- transaction: none
--
-- `task_mode_monitor` holds the tasks whose mode `monitor` is on, the last switched on first: the list of the monitors
-- (`agent_hub.monitor.routes`) finds by it the monitors that run and those without a record yet, instead of reading
-- every task. `support_release_newest` gives the pages of the support releases (`agent_hub.support.routes`) in their
-- order.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_mode_monitor;
CREATE INDEX CONCURRENTLY task_mode_monitor ON hub.task_mode (changed_at DESC, task_id DESC)
  WHERE mode = 'monitor' AND state = 'on';

DROP INDEX CONCURRENTLY IF EXISTS hub.support_release_newest;
CREATE INDEX CONCURRENTLY support_release_newest ON hub.support_release (granted_at DESC, wg_id);
