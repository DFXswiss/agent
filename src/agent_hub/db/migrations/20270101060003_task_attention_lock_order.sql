-- 20270101060003_task_attention_lock_order: the pending migrations take `task_attention` as strongly as a new column needs it (ADR-5456)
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
-- requires: 20261230231200_merge_release
-- requires: 20261231071500_core_pull_order_limit
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- All pending migrations run in one transaction, which keeps every lock to its end.
-- 20270101060005_core_check_lock_order locks twenty-four tables they change together, so none of them is held while
-- another one is awaited. It takes `task_attention` for new triggers, which wait for a writer and no reader.
-- 20270102084000_task_repair_since adds a column to it, which waits for readers too, and a running hub reads it in the
-- same transactions as `core_pull` and others: each could wait for the other until PostgreSQL aborts one of them. That
-- step is never changed, so this one comes before it and takes the same tables in the same way, `task_attention` in the
-- stronger mode: first all of them in the order of their names and in the weak mode, as a rebuild does, then as
-- strongly as the pending migrations need them, without waiting, and given back while a request holds one. The run
-- fails after 60 seconds and changes nothing.
--
-- It also takes `audit_read_wait`, whose check 20270102113500_audit_wait_sign_in_places renews: a running hub stores rows
-- there in transactions that hold other tables of this list.
--
-- `task_attention` stands in two lists, because the next step asks for it in SHARE ROW EXCLUSIVE, without waiting. Once
-- a writer waits for a table, PostgreSQL 16 refuses such a request also to the transaction that holds a stronger lock;
-- only a mode it holds already is granted again. So this step takes every mode the next steps ask for in that way, and
-- they find each of them held. The later statements ask with waiting for modes no stronger than those held (LOCK TABLE,
-- CREATE TRIGGER, CREATE INDEX, ALTER TABLE): PostgreSQL grants them at once, before the writer that waits for this
-- transaction, so neither waits for the other.
--
-- The version is earlier than the time this file was written, on purpose: the locks help only before the first of these
-- migrations. Where they have run already, this one runs as a late migration and holds the tables for a moment
-- (ADR-504). It changes no schema.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.access_candidate, hub.access_pending, hub.audit_read_wait, hub.core_branch_place, hub.core_check,
    hub.core_pull, hub.core_pull_facts, hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview,
    hub.core_pull_wait, hub.core_repo, hub.device_request, hub.installation_reach, hub.merge_grant, hub.merge_request,
    hub.org_member, hub.pr_involvement, hub.pr_link, hub.pull_record_pull, hub.rules_release, hub.task_attention,
    hub.task_mode, hub.wg, hub.wg_access
    IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.audit_read_wait, hub.core_branch_place, hub.core_check, hub.core_pull,
        hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_pull_wait,
        hub.device_request, hub.installation_reach, hub.merge_request, hub.rules_release, hub.task_attention,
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
