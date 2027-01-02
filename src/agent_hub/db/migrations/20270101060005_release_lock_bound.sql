-- 20270101060005_release_lock_bound: the locks of the pending migrations are awaited for one time together (ADR-1517)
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
-- requires: 20261221213000_github_delivery_raw
-- requires: 20261222133005_access_candidate
-- requires: 20261222193000_pr_link_pull
-- requires: 20261223213000_pull_record_pull
-- requires: 20261230231200_merge_release
-- requires: 20261231071500_core_pull_order_limit
-- requires: 20261231140500_rules_release
-- requires: 20270101060000_core_branch_place
--
-- 20270101060020_core_pull_wait_lock_order takes its tables in one statement, and the lock timeout counts for each table
-- anew: several requests, one after the other, could hold the run far longer than that time while it held the tables it
-- had. That step ran on databases that follow develop and is never changed, so this one comes before it and takes the
-- same tables in the same order, each only for what is left of one time for all of them: the run's own lock timeout, or
-- 60 seconds without one. It also takes `github_delivery_relay`, which 20270102070000_github_delivery_installation
-- changes, and `pr_involvement`, `pr_link` and `task_attention`, which the stored lists of #5541 change: the first step
-- has to hold every table of the release, in whichever order the two are merged. The next steps have their locks
-- already and wait for nobody.
--
-- The version is earlier than the time this file was written, on purpose: the locks help only before the first of these
-- migrations. Where they have run already, this one runs as a late migration and holds the tables for a moment
-- (ADR-504). It changes no schema.

DO $$
DECLARE
  timeout_before text := pg_catalog.current_setting('lock_timeout');
  timeout_ms bigint := (SELECT s.setting::bigint FROM pg_catalog.pg_settings AS s WHERE s.name = 'lock_timeout');
  last_try timestamptz := clock_timestamp()
    + (CASE WHEN timeout_ms > 0 THEN timeout_ms ELSE 60000 END) * interval '1 millisecond';
  one text;
BEGIN
  FOREACH one IN ARRAY ARRAY[
    'access_candidate', 'access_pending', 'core_branch_place', 'core_pull', 'core_pull_facts',
    'core_pull_merge_release', 'core_pull_order', 'core_pull_overview', 'core_pull_wait', 'core_repo',
    'device_request', 'github_delivery_relay', 'installation_reach', 'merge_grant', 'merge_request', 'org_member',
    'pr_involvement', 'pr_link', 'pull_record_pull', 'rules_release', 'task_attention', 'task_mode', 'wg', 'wg_access'
  ] LOOP
    PERFORM pg_catalog.set_config('lock_timeout',
      GREATEST(1, CEIL(EXTRACT(EPOCH FROM last_try - clock_timestamp()) * 1000))::bigint::text || 'ms', true);
    EXECUTE 'LOCK TABLE hub.' || pg_catalog.quote_ident(one) || ' IN SHARE UPDATE EXCLUSIVE MODE';
  END LOOP;
  PERFORM pg_catalog.set_config('lock_timeout', timeout_before, true);
  LOOP
    BEGIN
      LOCK TABLE hub.core_branch_place, hub.core_pull, hub.core_pull_merge_release, hub.core_pull_order,
        hub.core_pull_overview, hub.core_pull_wait, hub.device_request, hub.github_delivery_relay,
        hub.installation_reach, hub.merge_request, hub.rules_release, hub.task_mode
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
