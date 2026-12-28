-- 20261227055624_event_ci_runs: the CI runs of a task, newest first (LISTS-CI-RUNS)
-- transaction: none
--
-- A run of the platform's own CI is the `ref` of its `ci.check` events (ADR-691). The list of a task's runs
-- (`agent_hub.contexts.ci_runs`, `GET /v1/tasks/{task}/ci-runs`) is the set of these `ref`s. No index holds the task
-- and the `ref` together: `event_task_kind` yields the events of a task in the order of their position, so the read
-- would walk every one of them to find its runs. This partial index finds the next run with one probe, counts the
-- events of a run and finds its newest ones; no event of another kind touches it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.event while it reads it and cannot run in a transaction
-- block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time,
-- and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid or
-- complete `event_ci_run`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.event_ci_run;
CREATE INDEX CONCURRENTLY event_ci_run ON hub.event (task_id, scope_id, ref, scope_seq) WHERE kind = 'ci.check';
