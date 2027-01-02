-- 20270101060020_task_attention_lock_order: the attention records join the locks the pending migrations take together (ADR-5456)
-- requires: 0001_hub
-- requires: 0021_task_attention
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
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101060030_release_lock_name_order locks nineteen tables they change together, so none of them is held while
-- another one is awaited. 20270102084000_task_repair_since changes a twentieth, `task_attention`, which a running hub
-- reads and writes in the same transactions as `core_pull` and others: each could wait for the other until PostgreSQL
-- aborts one of them. So all twenty are locked here, each as strongly as these migrations need it, and the next steps
-- have their locks already and wait for nobody.
--
-- First they are awaited in the order of their names, the one of `agent-hub rebuild-projections`
-- (`agent_hub.backup.rebuild`), in a weak mode that holds up no request and ends an automatic vacuum. Then it tries all
-- of them without waiting and, when a request holds one, gives back what it has and tries again; the run fails after 60
-- seconds and changes nothing.
--
-- No step is ever changed, so this is one of its own. Its version is earlier than the time this file was written, on
-- purpose: the locks help only before the first of these migrations. Where the next steps have run already, this one
-- runs as a late migration and holds the tables for a moment (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.access_candidate, hub.access_pending, hub.core_branch_place, hub.core_pull, hub.core_pull_facts,
    hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_repo, hub.device_request,
    hub.installation_reach, hub.merge_grant, hub.merge_request, hub.org_member, hub.pull_record_pull,
    hub.rules_release, hub.task_attention, hub.task_mode, hub.wg, hub.wg_access
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_branch_place, hub.core_pull, hub.core_pull_merge_release, hub.core_pull_order,
        hub.core_pull_overview, hub.device_request, hub.installation_reach, hub.merge_request, hub.rules_release,
        hub.task_attention, hub.task_mode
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
