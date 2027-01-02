-- 20270101060002_pull_life_lock_order: the table of when a pull request was open joins the locks the pending migrations take together (ADR-1516 section 18)
-- requires: 0001_hub
-- requires: 0019_session_context
-- requires: 0021_task_attention
-- requires: 0057_task_modes
-- requires: 0081_pr_involvement
-- requires: 20261214110324_core_pulls
-- requires: 20261215213012_core_pull_facts
-- requires: 20261217195912_pull_overview
-- requires: 20261217203000_core_pull_orders
-- requires: 20261218170000_merge_requests
-- requires: 20261218193348_access_pending
-- requires: 20261222133005_access_candidate
-- requires: 20261222193000_pr_link_pull
-- requires: 20261223213000_pull_record_pull
-- requires: 20261230231200_merge_release
-- requires: 20261231071500_core_pull_order_limit
-- requires: 20261231104300_pull_course
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101060010_list_totals_lock_order locks twenty-three tables they change together, so none of them is held while
-- another one is awaited. 20270102023500_pull_life_release adds a column to one more, which a running hub reads and
-- writes beside them: `pull_life`. 20270101060005_core_check_lock_order, the step after this one, takes `core_check` for
-- 20270102084700_core_check_counted_at, which a running hub writes in the same transactions as `core_pull`; taken only
-- there it would be awaited while this step's locks are held. So all twenty-five are locked here, in the order of their
-- names and each as strongly as these migrations need it; the next steps then have theirs and wait for nobody.
--
-- It tries all of them without waiting and, when a request holds one, gives back what it has and tries again; the run
-- fails after 60 seconds and changes nothing. The weaker lock before it, the order of the names and why the version is
-- earlier than the time this file was written are as in that step and in 20270101060100_release_tables_lock_order. No
-- step is ever changed. Where the next ones have run already, this one runs as a late migration and holds the tables for
-- a moment (ADR-504). It changes no schema.
DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.access_candidate, hub.access_pending, hub.core_branch_place, hub.core_check, hub.core_pull,
    hub.core_pull_facts, hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait,
    hub.core_repo, hub.device_request, hub.installation_reach, hub.merge_grant, hub.merge_request, hub.org_member,
    hub.pr_involvement, hub.pr_link, hub.pull_life, hub.pull_record_pull, hub.rules_release, hub.task_attention,
    hub.task_mode, hub.wg, hub.wg_access
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_branch_place, hub.core_check, hub.core_pull, hub.core_pull_merge_release,
        hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait, hub.device_request, hub.installation_reach,
        hub.merge_request, hub.pull_life, hub.rules_release, hub.task_mode
        IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.core_pull_facts, hub.core_repo, hub.merge_grant, hub.org_member, hub.pr_involvement, hub.pr_link,
        hub.pull_record_pull, hub.task_attention, hub.wg, hub.wg_access
        IN SHARE ROW EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.access_candidate, hub.access_pending IN SHARE MODE NOWAIT;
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
