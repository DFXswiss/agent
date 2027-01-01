-- 20261231064600_pr_involvement_created: the pull requests the platform created, in the order they reached the hub (ADR-4675)
-- transaction: none
--
-- The job `pulls.covered_created` (`agent_hub.pulls.covered.created`) walks over the rows in which a session created or
-- adopted a pull request, a batch of them per statement. This partial index holds those rows alone, so each batch reads
-- no row of another role.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.pr_involvement while it reads it and cannot run in a transaction
-- block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time,
-- and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid or
-- complete `pr_involvement_created`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_involvement_created;
CREATE INDEX CONCURRENTLY pr_involvement_created ON hub.pr_involvement (created_at, id)
  WHERE role IN ('created', 'adopted');
