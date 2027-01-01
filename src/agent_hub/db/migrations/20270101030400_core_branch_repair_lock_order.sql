-- 20270101030400_core_branch_repair_lock_order: the tables 20270101035000_core_branch_repair changes join the locks that are taken together (ADR-4983)
-- requires: 20261231070500_core_branch_red
-- requires: 20261230133000_hub_ci_controller
-- requires: 20261231214800_merge_constraints_state
-- requires: 20261228190500_workflow_run_outside
-- requires: 20261226105500_measuring_runs
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101030500_core_branch_lock_order locks the twelve tables the other ones change together, so none of them is held
-- while another one is awaited. 20270101035000_core_branch_repair runs after it and changes `workflow_run_request` and
-- refers to `task` and `measuring_run`: it would wait for these three while it holds the twelve, and a request that
-- holds one of the three and reads one of the twelve would wait for it. So all fifteen are locked here, before both, each
-- as strongly as the strongest of these migrations needs it; 20270101030500_core_branch_lock_order then has its twelve.
--
-- A try that fails releases what it took and never queues. An automatic vacuum gives way only to somebody who queues, so
-- the run first queues for the lock that only a vacuum and a change of the schema hold up: no request waits for it or is
-- awaited with it, and no other vacuum of these tables begins before the run ends.
--
-- After 60 seconds, the lock timeout of the migrations, the run ends as `failed lock` and changes nothing. The version is
-- earlier than the time this file was written, on purpose, as that of 20270101030500_core_branch_lock_order. Where the
-- other migrations have run already, this one holds the tables for a moment as a late migration (ADR-504). It changes no
-- schema in any case.

LOCK TABLE hub.core_repo, hub.core_branch_red, hub.core_branch_red_cause, hub.auto_merge_state, hub.ci_head,
  hub.ci_check, hub.workflow_run_request, hub.session_ping, hub.wg_merge_constraints_state, hub.community_member,
  hub.community_message, hub.wg_merge_constraints, hub.row_history, hub.task, hub.measuring_run
  IN SHARE UPDATE EXCLUSIVE MODE;

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOOP
    BEGIN
      LOCK TABLE hub.core_repo, hub.core_branch_red, hub.core_branch_red_cause, hub.auto_merge_state, hub.ci_head,
        hub.ci_check, hub.workflow_run_request IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.session_ping, hub.wg_merge_constraints_state IN EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.community_member, hub.community_message, hub.wg_merge_constraints, hub.row_history, hub.task,
        hub.measuring_run IN SHARE ROW EXCLUSIVE MODE NOWAIT;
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
