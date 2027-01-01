-- 20270101030200_quota_shown_lock_order: the two tables of the readings join the locks the pending migrations take together (ADR-4686)
-- requires: 20261231070500_core_branch_red
-- requires: 20261230133000_hub_ci_controller
-- requires: 20261231214800_merge_constraints_state
-- requires: 20261228190500_workflow_run_outside
-- requires: 20261226105500_measuring_runs
-- requires: 20261222190103_ci_placement
-- requires: 20261223213000_pull_record_pull
-- requires: 20261229131500_quota_mark
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101030300_core_branch_notice_lock_order locks eighteen tables they change together, so none of them is held while
-- another one is awaited. 20270101183042_quota_shown_at came later and changes `quota_snapshot` and
-- `subscription_quota`: the run would wait for these two while it holds the eighteen, and a running hub that stores a
-- reading holds one of the two and may take one of the eighteen after it, so each could wait for the other until
-- PostgreSQL aborts the migrations or the request. So all twenty are locked here, before the first of these changes, each
-- at least as strongly as the strongest of them needs it; the three steps after this one then have theirs.
--
-- How it tries, queues for a vacuum and ends after 60 seconds, and why a database without `core_branch_notice` goes on
-- without its lock, is as in 20270101030300_core_branch_notice_lock_order, which is never changed. The version is earlier
-- than the time this file was written, on purpose: the locks help only before the first of these migrations. Where they
-- have run already, this one runs as a late migration and holds the tables for a moment (ADR-504). It changes no schema
-- in any case.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
  notices boolean := pg_catalog.to_regclass('hub.core_branch_notice') IS NOT NULL;
BEGIN
  LOCK TABLE hub.core_repo, hub.core_branch_red, hub.core_branch_red_cause, hub.auto_merge_state, hub.ci_head,
    hub.ci_check, hub.ci_placement, hub.workflow_run_request, hub.session_ping, hub.wg_merge_constraints_state,
    hub.community_member, hub.community_message, hub.wg_merge_constraints, hub.row_history, hub.pull_record_pull,
    hub.task, hub.measuring_run, hub.quota_snapshot, hub.subscription_quota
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
        hub.ci_check, hub.ci_placement, hub.workflow_run_request, hub.quota_snapshot, hub.subscription_quota
        IN ACCESS EXCLUSIVE MODE NOWAIT;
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
