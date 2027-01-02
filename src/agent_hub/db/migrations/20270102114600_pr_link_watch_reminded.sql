-- 20270102114600_pr_link_watch_reminded: Partial index of the watch rows whose conflict was reminded of, by the task a used-up limit is shown on (ADR-608 section 7)
-- transaction: none
-- requires: 20270102114500_pr_watch_reminders
--
-- The attention record asks for a task whether the reminders of one of its conflicts are used up
-- (`agent_hub.openpulls.wakes.reminded_out`), and a job looks every minute for the conflicts that reached the limit
-- (`agent_hub.contexts.watch.reminders_used_up`). Both read the few rows with a reminder, never the table.
--
-- `CREATE INDEX CONCURRENTLY` does not block the devices' reports, which write the table, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66). The previous hub code runs on this schema unchanged.

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_watch_reminded;
CREATE INDEX CONCURRENTLY pr_link_watch_reminded ON hub.pr_link_watch (remind_limit_task)
  WHERE remind_limit_task IS NOT NULL OR reminders_total > 0;
