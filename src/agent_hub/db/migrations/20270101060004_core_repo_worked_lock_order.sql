-- 20270101060004_core_repo_worked_lock_order: the pending migrations take `core_repo_worked` with their other tables (ADR-1517)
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
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- 20270102011000_core_repo_worked_listed adds a column to `core_repo_worked`, which neither
-- 20270101060005_core_check_lock_order nor 20270101060010_list_totals_lock_order locks. A running hub notes a pass in
-- that table and settles the figures from `core_pull` in the same transaction (`agent_hub.pulls.shown.worked_out`,
-- `agent_hub.coordinator.nextstore._precounted`), and those steps hold `core_pull`: the column would wait for that hub
-- while the hub waits for the step's tables, until PostgreSQL aborts one of them. Those steps ran on databases that
-- follow develop and are never changed, so this one comes before them and takes their twenty-four tables and the
-- twenty-fifth in the same way: first all of them in the order of their names and in the weak mode, as a rebuild does,
-- then as strongly as the pending migrations need them, without waiting, and given back while a request holds one. The
-- next steps have their locks already and wait for nobody.
--
-- `core_repo_worked` comes from 20270101172000_core_repo_worked, whose version is later than this one, so it is not
-- required: on a database without it yet the table is created further on in this same transaction, where nobody else
-- knows it, and the step leaves it out; on a database of the release before it has it and locks it at its place among
-- the names. PL/pgSQL plans a statement only when it first runs it, so the branch that is not taken names no table.
--
-- The version is earlier than the time this file was written, on purpose: the locks help only before the first of these
-- migrations. Where they have run already, this one runs as a late migration and holds the tables for a moment
-- (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
  worked boolean := to_regclass('hub.core_repo_worked') IS NOT NULL;
BEGIN
  LOCK TABLE hub.access_candidate, hub.access_pending, hub.core_branch_place, hub.core_check, hub.core_pull,
    hub.core_pull_facts, hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait,
    hub.core_repo
    IN SHARE UPDATE EXCLUSIVE MODE;
  IF worked THEN
    LOCK TABLE hub.core_repo_worked IN SHARE UPDATE EXCLUSIVE MODE;
  END IF;
  LOCK TABLE hub.device_request, hub.installation_reach, hub.merge_grant, hub.merge_request, hub.org_member,
    hub.pr_involvement, hub.pr_link, hub.pull_record_pull, hub.rules_release, hub.task_attention, hub.task_mode, hub.wg,
    hub.wg_access
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_branch_place, hub.core_check, hub.core_pull, hub.core_pull_merge_release,
        hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait, hub.device_request, hub.installation_reach,
        hub.merge_request, hub.rules_release, hub.task_mode
        IN ACCESS EXCLUSIVE MODE NOWAIT;
      IF worked THEN
        LOCK TABLE hub.core_repo_worked IN ACCESS EXCLUSIVE MODE NOWAIT;
      END IF;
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
