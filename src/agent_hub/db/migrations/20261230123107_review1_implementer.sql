-- 20261230123107_review1_implementer: who pushed last, of a pull request and of a task (ADR-4487)
-- transaction: none
--
-- A Review 1 runs the agent program of the implementer: the session that pushed to its pull request last, else the one
-- that pushed last in its task (`agent_hub.agents.implementer`). The registration of a `subagent.request` reads both
-- within its transaction, so each is one row at the end of an index, however large the pull request and the task are.
-- `pr_involvement_pull (wg_id, epoch, tag, at, id)` yields the rows of every role, and no index of hub.operation yields
-- the operations of one task by type: both reads would walk rows of other kinds first. The end of a push orders both, as
-- pushes can overlap; the `at` of an involvement row is that same time.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the two tables while it reads them and cannot run in a
-- transaction block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time, and a rerun after an interruption runs every statement again, so a drop removes only an invalid or complete
-- index of the same name. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_involvement_pushed;
CREATE INDEX CONCURRENTLY pr_involvement_pushed ON hub.pr_involvement (wg_id, epoch, tag, at, id)
  WHERE role = 'pushed';
DROP INDEX CONCURRENTLY IF EXISTS hub.operation_task_pushed;
CREATE INDEX CONCURRENTLY operation_task_pushed ON hub.operation (task_id, COALESCE(finished_at, created_at) DESC, id DESC)
  WHERE type = 'github.push' AND state IN ('accepted', 'executing', 'succeeded');
