-- 20270102130500_merge_rule_merge_result: Whether the light checks run on the merge result, a field of the merge rule (ADR-1660 section 4)
-- requires: 20261228201500_merge_rule_database_notice
--
-- `merge_result` says whether the light checks run on the merge result before the hub merges one of its own requests into
-- the base of a rule (`agent_hub.merging.mergecheck`). It is false for every rule until an admin sets it, as without a
-- rule, and the route refuses it for `main`. The hub that runs before this release writes a rule without the column, which
-- leaves it as it is.
--
-- The row below is the value this setting starts with: the hub's own repository with its base `develop`, for the
-- organization that lists it as a coordinated one. It is named here because the database holds nothing it could be derived
-- from. A rule that exists keeps its other values; a new one is `both` for all, the default. Where the migration changes
-- the flag the rule names no admin (`set_by` NULL, "a rule a release brought" in the contract of the merge rules) and the
-- time of the change, as `20261228201500_merge_rule_database_notice` does, so no row claims that an admin chose it. The
-- trigger of the table keeps the row before in `hub.row_history` (rule E-66).

ALTER TABLE hub.core_merge_rule ADD COLUMN merge_result boolean NOT NULL DEFAULT false;

INSERT INTO hub.core_merge_rule AS mr (org_id, repo, base, merge_after, pulls, merge_result, set_by, set_at)
SELECT r.org_id, lower(r.full_name), 'develop', 'both', 'all', true, NULL::uuid, now()
FROM hub.core_repo r
WHERE lower(r.full_name) = 'dfxswiss/agent' AND r.unlisted_at IS NULL AND r.coordinated
ON CONFLICT (org_id, repo, base) DO UPDATE
  SET merge_result = EXCLUDED.merge_result, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at
  WHERE NOT mr.merge_result;
