-- 20261227185500_core_merge_rule_release_gate: A rule of when the hub merges may name the release gate of main (ADR-1153, amendment of 2026-12-27)
-- requires: 20261227090552_core_merge_rule
--
-- `hub.core_merge_rule` takes a third value of `merge_after`: `release_gate` - the hub merges a release into `main` only
-- once the status `release gate` passed on its head (`agent_hub.mergepolicy.inputs`). It holds for `main` alone and for
-- every pull request, and `main` takes no `review1`, so a rule of a release branch never loosens a condition; `both`,
-- the stored form of the default, takes such a rule back. `staging` stays refused.
--
-- The row below names the gate DFXswiss/packages has since DFXswiss/packages#409, for the organization that lists the
-- repository as a coordinated one.

ALTER TABLE hub.core_merge_rule DROP CONSTRAINT core_merge_rule_base_check;
ALTER TABLE hub.core_merge_rule ADD CONSTRAINT core_merge_rule_base_check
  CHECK (length(base) BETWEEN 1 AND 255 AND (base = 'main' OR lower(base) NOT IN ('staging', 'main')));
ALTER TABLE hub.core_merge_rule DROP CONSTRAINT core_merge_rule_merge_after_check;
ALTER TABLE hub.core_merge_rule ADD CONSTRAINT core_merge_rule_merge_after_check
  CHECK (merge_after IN ('review1', 'both', 'release_gate'));
ALTER TABLE hub.core_merge_rule ADD CONSTRAINT core_merge_rule_release_check
  CHECK (CASE WHEN base = 'main' THEN merge_after <> 'review1' ELSE merge_after <> 'release_gate' END);

INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)
SELECT r.org_id, lower(r.full_name), 'main', 'release_gate', 'all', NULL, now()
FROM hub.core_repo r
WHERE lower(r.full_name) = 'dfxswiss/packages' AND r.unlisted_at IS NULL AND r.coordinated
ON CONFLICT (org_id, repo, base) DO NOTHING;
