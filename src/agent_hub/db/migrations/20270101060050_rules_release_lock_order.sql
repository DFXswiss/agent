-- 20270101060050_rules_release_lock_order: the releases of rules documents join the locks the pending migrations take together (ADR-4767, addendum of 2027-01-02)
-- requires: 0001_hub
-- requires: 20261214110324_core_pulls
-- requires: 20261215213012_core_pull_facts
-- requires: 20261217195912_pull_overview
-- requires: 20261218170000_merge_requests
-- requires: 20261222193000_pr_link_pull
-- requires: 20261223213000_pull_record_pull
-- requires: 20261230231200_merge_release
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101060100_release_tables_lock_order locks fourteen tables they change together, so none of them is held while
-- another one is awaited. 20270102001500_rules_release_org_admin changes a fifteenth, `rules_release`, which a running
-- hub reads in the same transactions as `core_pull`: each could wait for the other until PostgreSQL aborts one of them.
-- So all fifteen are locked here, each as strongly as these migrations need it; the next step then has its fourteen.
--
-- It tries all of them without waiting and, when a request holds one, gives back what it has and tries again; the run
-- fails after 60 seconds and changes nothing. The weaker lock before it, and why the version is earlier than the time
-- this file was written, are as in 20270101060100_release_tables_lock_order, which is never changed. Where that one has
-- run already, this one runs as a late migration and holds the tables for a moment (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.core_pull_merge_release, hub.core_pull, hub.core_pull_overview, hub.device_request, hub.merge_request,
    hub.installation_reach, hub.core_branch_place, hub.rules_release, hub.org_member, hub.wg, hub.wg_access,
    hub.merge_grant, hub.core_repo, hub.core_pull_facts, hub.pull_record_pull
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_pull_merge_release, hub.core_pull, hub.core_pull_overview, hub.device_request,
        hub.merge_request, hub.installation_reach, hub.core_branch_place, hub.rules_release
        IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.org_member, hub.wg, hub.wg_access, hub.merge_grant, hub.core_repo, hub.core_pull_facts,
        hub.pull_record_pull
        IN SHARE ROW EXCLUSIVE MODE NOWAIT;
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
