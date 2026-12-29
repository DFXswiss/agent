-- 20261229013500_pr_involvement_reviewed: the reviews of a pull request in their order (LISTS-TOOK-PART)
-- transaction: none
--
-- One page of the tasks that took part in a pull request (`agent_hub.contexts.took_part`) names the number of each
-- review within its task and the time of the first review. Both follow from the reviews of the whole pull request, which
-- the rows of one page do not hold. `pr_involvement_pull (wg_id, epoch, tag, at, id)` yields the rows of every role, so
-- the read would walk every push, comment and read before it had the reviews. This partial index holds the reviews
-- alone, with what the read needs, so it reads no row of the table.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.pr_involvement while it reads it and cannot run in a transaction
-- block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time,
-- and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid or
-- complete `pr_involvement_reviewed`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_involvement_reviewed;
CREATE INDEX CONCURRENTLY pr_involvement_reviewed ON hub.pr_involvement (wg_id, epoch, tag, at, id)
  INCLUDE (task_id, session_id) WHERE role = 'reviewed';
