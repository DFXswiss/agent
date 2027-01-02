-- 20270101060040_core_pull_order_lock_order: the orders about open pull requests join the locks the pending migrations take together (ADR-1517)
-- requires: 0001_hub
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
-- 20270101060050_rules_release_lock_order locks fifteen tables they change together, so none of them is held while
-- another one is awaited. 20270101222500_core_pull_order_retired_session changes a sixteenth, `core_pull_order`, which a
-- running hub reads and writes in the same transactions as `core_pull`: each could wait for the other until PostgreSQL
-- aborts one of them. 20270101113202_org_model_list and 20270101235528_model_list_indexes build an index on two more,
-- `access_pending` and `access_candidate`, which wait for every writer of them. So all eighteen are locked here, each as
-- strongly as these migrations need it; the next two steps then have theirs.
--
-- It tries all of them without waiting and, when a request holds one, gives back what it has and tries again; the run
-- fails after 60 seconds and changes nothing. The weaker lock before it, and why the version is earlier than the time
-- this file was written, are as in 20270101060100_release_tables_lock_order. Neither step is ever changed. Where they
-- have run already, this one runs as a late migration and holds the tables for a moment (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.core_pull_merge_release, hub.core_pull, hub.core_pull_overview, hub.device_request, hub.merge_request,
    hub.installation_reach, hub.core_branch_place, hub.rules_release, hub.core_pull_order, hub.org_member, hub.wg,
    hub.wg_access, hub.merge_grant, hub.core_repo, hub.core_pull_facts, hub.pull_record_pull, hub.access_pending,
    hub.access_candidate
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_pull_merge_release, hub.core_pull, hub.core_pull_overview, hub.device_request,
        hub.merge_request, hub.installation_reach, hub.core_branch_place, hub.rules_release, hub.core_pull_order
        IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.org_member, hub.wg, hub.wg_access, hub.merge_grant, hub.core_repo, hub.core_pull_facts,
        hub.pull_record_pull
        IN SHARE ROW EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.access_pending, hub.access_candidate IN SHARE MODE NOWAIT;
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
