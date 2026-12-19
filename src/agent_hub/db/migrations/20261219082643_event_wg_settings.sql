-- 20261219082643_event_wg_settings: the newest settings.workgroup event of a workgroup scope through an index, for the hub's kept merge constraints (ADR-1316 D-7)
-- requires: 20261219082642_wg_merge_constraints
-- transaction: none
--
-- The hub keeps a workgroup's merge constraints only while the settings event they mirror is the newest
-- `settings.workgroup` event of the workgroup scope (`agent_hub.mergepolicy.constraints`): the publication, the read and
-- the merge executor's check each ask for that event. Without an index the newest one is found through the primary key
-- `(scope_id, scope_seq)` by walking back over every later event of the scope (sessions, tasks, results), which grows
-- with the workgroup's work; with it the lookup is one probe per scope, like `event_task_meta` for a task's newest
-- `task.meta` (20261211110549_task_meta_newest).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.event` and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.event_wg_settings;
CREATE INDEX CONCURRENTLY event_wg_settings ON hub.event (scope_id, scope_seq DESC) WHERE kind = 'settings.workgroup';
