-- 20270102114600_pr_link_watch_reminded: Partial indexes of the watch rows whose told conflict the hub reminds of, by the task their standstill is shown on and by the task that took a reminder (ADR-608 section 7)
-- transaction: none
-- requires: 20270102114500_pr_watch_reminders
--
-- The attention record asks for a task whether the reminders of one of its conflicts are used up or not taken
-- (`agent_hub.openpulls.wakes.reminded_out`), and a job looks every minute for such conflicts
-- (`agent_hub.contexts.watch.reminders_used_up`). Both read the few told conflicts outside the core repositories, never
-- the table.
--
-- The assignment and the guard of open pull requests ask when a task last took a reminder
-- (`agent_hub.contexts.watch`, "A conflict that stands still"): the newest entry of the task in the second index.
--
-- `CREATE INDEX CONCURRENTLY` does not block the devices' reports, which write the table, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops both and builds them again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66). The previous hub code runs on this schema unchanged.

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_watch_reminded;
CREATE INDEX CONCURRENTLY pr_link_watch_reminded ON hub.pr_link_watch (remind_limit_task)
  WHERE remind_limit_task IS NOT NULL OR (state = 'conflict' AND told_at IS NOT NULL AND repo_id IS NULL);
DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_watch_taken;
CREATE INDEX CONCURRENTLY pr_link_watch_taken ON hub.pr_link_watch (reminded_task, reminded_at)
  WHERE reminded_task IS NOT NULL;
