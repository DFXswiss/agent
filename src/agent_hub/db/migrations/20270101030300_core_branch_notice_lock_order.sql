-- 20270101030300_core_branch_notice_lock_order: three further tables join the locks the pending migrations take together (ADR-4679)
-- requires: 20261231070500_core_branch_red
-- requires: 20261230133000_hub_ci_controller
-- requires: 20261231214800_merge_constraints_state
-- requires: 20261228190500_workflow_run_outside
-- requires: 20261226105500_measuring_runs
-- requires: 20261222190103_ci_placement
-- requires: 20261223213000_pull_record_pull
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101030400_core_branch_repair_lock_order locks fifteen tables they change together, so none of them is held while
-- another one is awaited; twelve of them are those of 20270101030500_core_branch_lock_order. Three that came later are
-- missing in both:
--
-- - `core_branch_notice` (20270101153500_core_branch_notice_free);
-- - `pull_record_pull` (20270101183500_pull_record_pull_no_checks);
-- - `ci_placement` (20270101185500_ci_placement_task).
--
-- The run would wait for each of them while it holds the fifteen. A running hub that claims a notice holds
-- `core_branch_notice` and reads `core_branch_red`, and one that ends a check holds `ci_placement` and takes `ci_check`,
-- so each could wait for the other until PostgreSQL aborts the migrations or the request. So all eighteen are locked
-- here, before the first of these changes, each at least as strongly as the strongest of them needs it; the two steps
-- after this one then have theirs. The remaining pending migrations wait for no other table: those without a
-- transaction of their own run after this one has ended and hold none.
--
-- A try that fails releases what it took and never queues. An automatic vacuum gives way only to somebody who queues, so
-- the run first queues for the lock that only a vacuum and a change of the schema hold up: no request waits for it or is
-- awaited with it, and no other vacuum of these tables begins before the run ends. After 60 seconds, the lock timeout of
-- the migrations, the run ends as `failed lock` and changes nothing.
--
-- The version is earlier than the time this file was written, on purpose: the locks help only before the first of the
-- migrations named above, which are never edited. 20270101040000_core_branch_notice creates `core_branch_notice` after
-- it, so a database without that table, which no running hub knows, goes on without its lock. Where the migrations have
-- run already, this one runs as a late migration and holds the tables for a moment (ADR-504). It changes no schema in
-- any case.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
  notices boolean := pg_catalog.to_regclass('hub.core_branch_notice') IS NOT NULL;
BEGIN
  LOCK TABLE hub.core_repo, hub.core_branch_red, hub.core_branch_red_cause, hub.auto_merge_state, hub.ci_head,
    hub.ci_check, hub.ci_placement, hub.workflow_run_request, hub.session_ping, hub.wg_merge_constraints_state,
    hub.community_member, hub.community_message, hub.wg_merge_constraints, hub.row_history, hub.pull_record_pull,
    hub.task, hub.measuring_run
    IN SHARE UPDATE EXCLUSIVE MODE;
  IF notices THEN
    LOCK TABLE hub.core_branch_notice IN SHARE UPDATE EXCLUSIVE MODE;
  END IF;
  LOOP
    BEGIN
      IF notices THEN
        LOCK TABLE hub.core_branch_notice IN ACCESS EXCLUSIVE MODE NOWAIT;
      END IF;
      LOCK TABLE hub.core_repo, hub.core_branch_red, hub.core_branch_red_cause, hub.auto_merge_state, hub.ci_head,
        hub.ci_check, hub.ci_placement, hub.workflow_run_request IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.session_ping, hub.wg_merge_constraints_state IN EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.community_member, hub.community_message, hub.wg_merge_constraints, hub.row_history,
        hub.pull_record_pull, hub.task, hub.measuring_run IN SHARE ROW EXCLUSIVE MODE NOWAIT;
      EXIT;
    EXCEPTION WHEN lock_not_available THEN
      IF clock_timestamp() > last_try THEN
        RAISE;
      END IF;
    END;
    PERFORM pg_sleep(0.02);
  END LOOP;
END
$$;
