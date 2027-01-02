-- 20270101060005_agent_acts_lock_order: the tables of what an agent registers or approves for production join the locks the pending migrations take together (ADR-5312)
-- requires: 0001_hub
-- requires: 0010_agent_access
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
-- requires: 20261219165955_deploy_mailbox
-- requires: 20261219170459_release_approvals
-- requires: 20261222133005_access_candidate
-- requires: 20261222193000_pr_link_pull
-- requires: 20261223213000_pull_record_pull
-- requires: 20261224102037_release_review
-- requires: 20261224114757_release_canary
-- requires: 20261230231200_merge_release
-- requires: 20261231071500_core_pull_order_limit
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101060010_list_totals_lock_order locks twenty-three tables they change together, so none of them is held while
-- another one is awaited. 20270101195500_agent_production_acts adds columns to six more, which a running hub reads and
-- writes in the same transactions as those: `agent`, `deploy_entry`, `deploy_target`, `release_approval`,
-- `release_approval_again` and `release_canary`. So all twenty-nine are locked here, in the order of their names and
-- each as strongly as these migrations need it; the next steps then have theirs and wait for nobody.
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
  LOCK TABLE hub.access_candidate, hub.access_pending, hub.agent, hub.core_branch_place, hub.core_pull,
    hub.core_pull_facts, hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait,
    hub.core_repo, hub.deploy_entry, hub.deploy_target, hub.device_request, hub.installation_reach, hub.merge_grant,
    hub.merge_request, hub.org_member, hub.pr_involvement, hub.pr_link, hub.pull_record_pull, hub.release_approval,
    hub.release_approval_again, hub.release_canary, hub.rules_release, hub.task_attention, hub.task_mode, hub.wg,
    hub.wg_access
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.agent, hub.core_branch_place, hub.core_pull, hub.core_pull_merge_release, hub.core_pull_order,
        hub.core_pull_overview, hub.core_pull_wait, hub.deploy_entry, hub.deploy_target, hub.device_request,
        hub.installation_reach, hub.merge_request, hub.release_approval, hub.release_approval_again,
        hub.release_canary, hub.rules_release, hub.task_mode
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
