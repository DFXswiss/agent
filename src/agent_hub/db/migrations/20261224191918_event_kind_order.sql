-- 20261224191918_event_kind_order: a page of events of one kind read in order through an index, per scope and per task (ADR-1191)
-- requires: 0001_hub
-- transaction: none
--
-- A page of `GET /v1/scopes/{scope_id}/events` that names kinds (the titles of a workgroup, the operations of a task)
-- needs the next events of a kind in the order of `scope_seq` (`agent_hub.events.read`). No index held the kind before the
-- position for a scope or a task: the plans walked the scope's primary key or `event_task` and threw away the rows of
-- other kinds, or read every event of the kind through `event_kind_ref` and sorted them before the page's limit. In a
-- table of 1,220,000 events such statements read up to 82,000 pages for one page of an answer and took 124 to 6,542 ms,
-- over the bound of ADR-1191 (docs/platform/hub-call-inventory/V-PR2704.md). With these two indexes each kind is one
-- range in page order, so a statement reads the entries it answers and none of another kind.
--
-- `task_id` comes with `scope_id`, because the read names both and a task's events lie in one workgroup scope. `epoch` is
-- included for the filter of the device pull (`agent_hub.device.pull`), so the positions come from the index alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.event`, runs outside a transaction block
-- (`agent_hub.db.migrate`), and an interrupted build is dropped and built again by the next run. An index holds no data of
-- its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.event_scope_kind;
CREATE INDEX CONCURRENTLY event_scope_kind ON hub.event (scope_id, kind, scope_seq) INCLUDE (epoch);
DROP INDEX CONCURRENTLY IF EXISTS hub.event_task_kind;
CREATE INDEX CONCURRENTLY event_task_kind ON hub.event (task_id, scope_id, kind, scope_seq) INCLUDE (epoch);
