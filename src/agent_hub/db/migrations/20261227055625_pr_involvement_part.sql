-- 20261227055625_pr_involvement_part: each task of a pull request once (LISTS-TOOK-PART)
-- transaction: none
--
-- One page of the tasks that took part in a pull request, with their total (`agent_hub.contexts.took_part`), needs each
-- task once with its newest row. `pr_involvement_pull (wg_id, epoch, tag, at, id)` yields the rows by time, so the read
-- would walk every row of the pull request. This index finds the next task with one probe and chooses the rows of a
-- task from its own entries (`id`, `role`), so only the rows a page shows are read from the table.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.pr_involvement while it reads it and cannot run in a transaction
-- block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time,
-- and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid or
-- complete `pr_involvement_part`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_involvement_part;
CREATE INDEX CONCURRENTLY pr_involvement_part ON hub.pr_involvement (wg_id, epoch, tag, task_id, at)
  INCLUDE (id, role);
