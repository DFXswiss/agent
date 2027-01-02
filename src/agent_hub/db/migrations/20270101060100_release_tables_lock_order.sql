-- 20270101060100_release_tables_lock_order: the pending migrations take the tables they change together, before the first of them (ADR-1153)
-- requires: 0001_hub
-- requires: 20261214110324_core_pulls
-- requires: 20261215213012_core_pull_facts
-- requires: 20261217195912_pull_overview
-- requires: 20261218170000_merge_requests
-- requires: 20261222193000_pr_link_pull
-- requires: 20261223213000_pull_record_pull
-- requires: 20261230231200_merge_release
-- requires: 20270101060000_core_branch_place
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101234500_merge_release_identity changes `core_pull_merge_release` and then waits for `core_pull`, which a
-- running hub reads in the same statements: each could wait for the other until PostgreSQL aborts one of them, and
-- every new reader of `core_pull` queues behind the waiting change. So the tables of the migrations of this release are
-- locked here together, each as strongly as these need it: `device_request` for the migration of #5285,
-- `core_pull_overview` for the one of #5365, `merge_request` for the one of #5402, `installation_reach` and
-- `core_branch_place` for the two of #5300. The tables with the weaker lock get the triggers of
-- 20270101203000_release_total and, `pull_record_pull`, the index of #5393.
--
-- It tries all of them without waiting and, when a request holds one, gives back what it has and tries again; the run
-- fails after 60 seconds and changes nothing. The weaker lock before it is awaited, because PostgreSQL ends an
-- automatic vacuum only for somebody who queues for its table, and no request holds one that conflicts with it. As in
-- 20270101030200_quota_shown_lock_order, which ran in production and is never changed, the version is earlier than the
-- time this file was written, on purpose: the locks help only before the first of these migrations. Where they have run
-- already, this one runs as a late migration and holds the tables for a moment (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.core_pull_merge_release, hub.core_pull, hub.core_pull_overview, hub.device_request, hub.merge_request,
    hub.installation_reach, hub.core_branch_place, hub.org_member, hub.wg, hub.wg_access, hub.merge_grant,
    hub.core_repo, hub.core_pull_facts, hub.pull_record_pull
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.core_pull_merge_release, hub.core_pull, hub.core_pull_overview, hub.device_request,
        hub.merge_request, hub.installation_reach, hub.core_branch_place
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
