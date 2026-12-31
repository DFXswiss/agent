-- 20261231132600_core_pull_facts_proven_at: until when the kept facts of a pull request prove that GitHub showed no run of a head (ADR-1661 section 5)
-- requires: 20261215213012_core_pull_facts
--
-- The hub recovers a lost start of the light checks only on facts that prove no run after it. A build may answer the
-- workflow runs from the stored deliveries, and a lost delivery shows only once GitHub's list of deliveries was compared
-- beyond it. After a long outage that comparison takes several passes, so the time of the build alone proves nothing.
-- `proven_at` keeps what the build proves (`agent_hub.automerge.hubfacts`), and a renewal without a build moves it as far
-- as the list is compared by then (`agent_hub.automerge.unchanged`). It is never later than `built_at`.
--
-- A null proves nothing: until the next build of a pull request fills it, the recovery waits for that build. Additive: no
-- existing row is rewritten, and the previous hub code starts on this schema and never names the column. A change of the
-- time alone keeps no history version, as one of `built_at`, so the history trigger is made anew with it.
--
-- Limit: where the previous code builds after this one (both run during a deployment, or a rollback), it replaces the
-- facts and leaves the time of the earlier build. That time can be later than what its own build proves, when GitHub
-- answered the earlier build and a mirror whose list was compared less far answered its own. This code then takes such
-- facts for proven further than they are, until its own next build of the pull request replaces them.

ALTER TABLE hub.core_pull_facts ADD COLUMN proven_at timestamptz;

DROP TRIGGER core_pull_facts_history ON hub.core_pull_facts;
CREATE TRIGGER core_pull_facts_history AFTER UPDATE OR DELETE ON hub.core_pull_facts
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '',
    'built_at,source_read_at,proven_at');
