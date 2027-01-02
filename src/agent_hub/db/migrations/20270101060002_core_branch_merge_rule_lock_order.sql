-- 20270101060002_core_branch_merge_rule_lock_order: the pending migrations take `audit_read_wait`, `core_branch`, `core_merge_rule` and `notification` with their other tables (ADR-1517)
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
-- requires: 20261218173012_audit_read_wait
-- requires: 20261218193348_access_pending
-- requires: 20261222133005_access_candidate
-- requires: 20261222193000_pr_link_pull
-- requires: 20261223213000_pull_record_pull
-- requires: 20261227090552_core_merge_rule
-- requires: 20261230231200_merge_release
-- requires: 20261231071500_core_pull_order_limit
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- 20270102094500_core_branch_merge_check changes `core_branch`, 20270102130500_merge_rule_merge_result changes
-- `core_merge_rule`, 20270102113500_audit_wait_sign_in_places changes `audit_read_wait` and
-- 20270102101500_branch_expiring_notice changes `notification`. The step 20270101060005_core_check_lock_order locks
-- none of the four, and 20270101060003_notification_lock_order only the last one. A running hub reads or writes them in
-- the same transactions as `core_pull` and others of those steps, so each could wait for the other until PostgreSQL
-- aborts one of them. So this step comes before both and takes the twenty-four tables of
-- 20270101060005_core_check_lock_order and these four in the same way: first all of them in the order of their names
-- and in the weak mode, as a rebuild does, then as strongly as the pending migrations need them, without waiting, and
-- given back while a request holds one. The next steps have their locks already and wait for nobody.
--
-- The version is earlier than the time this file was written, on purpose: the locks help only before the first of these
-- migrations. Where they have run already, this one runs as a late migration and holds the tables for a moment
-- (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.access_candidate, hub.access_pending, hub.audit_read_wait, hub.core_branch, hub.core_branch_place,
    hub.core_check, hub.core_merge_rule, hub.core_pull, hub.core_pull_facts, hub.core_pull_merge_release,
    hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait, hub.core_repo, hub.device_request,
    hub.installation_reach, hub.merge_grant, hub.merge_request, hub.notification, hub.org_member, hub.pr_involvement,
    hub.pr_link, hub.pull_record_pull, hub.rules_release, hub.task_attention, hub.task_mode, hub.wg, hub.wg_access
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.audit_read_wait, hub.core_branch, hub.core_branch_place, hub.core_check, hub.core_merge_rule,
        hub.core_pull, hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait,
        hub.device_request, hub.installation_reach, hub.merge_request, hub.notification, hub.rules_release,
        hub.task_mode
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
