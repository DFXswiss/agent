-- 20270101060030_release_lock_name_order: the pending migrations take their tables in the order of the names first (ADR-1517)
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
-- 20270101060040_core_pull_order_lock_order waits for eighteen tables in an order of its own. `agent-hub rebuild`
-- (`agent_hub.backup.rebuild`) locks the same tables in the order of their names, so each could hold what the other one
-- waits for until PostgreSQL aborts one of them. Here the eighteen are taken in the order of the names, in the weak mode
-- that step begins with: whoever comes second waits at the first table they share and holds none of the later ones. The
-- next step then has these locks already and waits for no rebuild.
--
-- The mode holds up no request, which reads and writes rows beside it. That step is never changed. Where it has run
-- already, this one runs as a late migration (ADR-504). It changes no schema.

LOCK TABLE
  hub.access_candidate, hub.access_pending, hub.core_branch_place, hub.core_pull, hub.core_pull_facts,
  hub.core_pull_merge_release, hub.core_pull_order, hub.core_pull_overview, hub.core_repo, hub.device_request,
  hub.installation_reach, hub.merge_grant, hub.merge_request, hub.org_member, hub.pull_record_pull,
  hub.rules_release, hub.wg, hub.wg_access
  IN SHARE UPDATE EXCLUSIVE MODE;
