-- 20261229033300_pr_involvement_made: the sessions that made a pull request, in their order (LISTS-TOOK-PART-MADE)
-- transaction: none
--
-- One page of the tasks that took part in a pull request (`agent_hub.contexts.took_part`) names, when it is asked for
-- them, the oldest rows in which a session created or adopted the pull request, whatever tasks the page holds.
-- `pr_involvement_pull (wg_id, epoch, tag, at, id)` yields the rows of every role: a pull request has one such row
-- among many, so the read would walk them all to know that there is no second one. This partial index holds those rows
-- alone, so the read ends after the few there are.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.pr_involvement while it reads it and cannot run in a transaction
-- block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time,
-- and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid or
-- complete `pr_involvement_made`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_involvement_made;
CREATE INDEX CONCURRENTLY pr_involvement_made ON hub.pr_involvement (wg_id, epoch, tag, at, id)
  WHERE role IN ('created', 'adopted') AND session_id IS NOT NULL;
