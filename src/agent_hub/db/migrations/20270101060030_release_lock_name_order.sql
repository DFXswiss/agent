-- 20270101060030_release_lock_name_order: the pending migrations take their tables together, by name first (ADR-1517)
-- requires: 0001_hub
-- requires: 0057_task_modes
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
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- 20270101060040_core_pull_order_lock_order waits for eighteen tables in an order of its own. `agent-hub
-- rebuild-projections` (`agent_hub.backup.rebuild`) locks the same tables in the order of their names, so each could
-- hold what the other one waits for until PostgreSQL aborts one of them. Here they are taken in the order of the names,
-- in the weak mode that step begins with: whoever comes second waits at the first table they share and holds none of
-- the later ones.
--
-- 20270102013500_task_mode_reason_hub_leads_off changes a nineteenth, `task_mode`, which a running hub reads and writes
-- in the same transactions as some of the others. So all nineteen are then locked as strongly as the pending migrations
-- need them, the way 20270101060040 describes: without waiting, and given back while a request holds one. The next
-- steps have their locks already and wait for nobody.
--
-- No step is ever changed. Where the next ones have run already, this one runs as a late migration and holds the tables
-- for a moment (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.access_candidate, hub.access_pending, hub.core_branch_place, hub.core_pull, hub.core_pull_facts,
    hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_repo, hub.device_request,
    hub.installation_reach, hub.merge_grant, hub.merge_request, hub.org_member, hub.pull_record_pull,
    hub.rules_release, hub.task_mode, hub.wg, hub.wg_access
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_branch_place, hub.core_pull, hub.core_pull_merge_release, hub.core_pull_order,
        hub.core_pull_overview, hub.device_request, hub.installation_reach, hub.merge_request, hub.rules_release,
        hub.task_mode
        IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.core_pull_facts, hub.core_repo, hub.merge_grant, hub.org_member, hub.pull_record_pull, hub.wg,
        hub.wg_access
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
