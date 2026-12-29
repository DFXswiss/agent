-- 20261228201500_merge_rule_database_notice: Whether the hub judges the database change notice, a field of the merge rule (ADR-3826, amendment of 2026-12-28)
-- requires: 20261227201500_merge_rule_ignores
--
-- `database_notice` says whether the hub judges the database change notice of a pull request into the base of a rule
-- itself (`agent_hub.automerge.rules.database_notice`); a pull request into another base of a repository with such a
-- rule passes that check. It is false for every rule until an admin sets it, as without a rule, and the route refuses
-- it for `main`. The hub that runs before this release writes a rule without the column, which leaves it as it is.
--
-- The row below keeps the judgement in force from the first start: the one repository whose workflow it implements,
-- with its base `develop`, for the organization that lists it as a coordinated one. It is named here because the
-- database holds nothing it could be derived from: the trusted `.github/pr-guard.json` that requires the workflow lives
-- in the repository and is read per head by the build, never stored; kept facts name the check only for a pull request
-- built recently; and the companion change of that repository takes the workflow out of its trusted file after the
-- rollout, so not even that file would name it for long. The name is the key the code already uses for the repository
-- (`agent_hub.coordinator.light.PLATFORM`). A rule that exists keeps its other values; a new one is `both` for all, the
-- default. Where the migration changes the flag - in every rule of that base, since the column is new - the rule names
-- no admin (`set_by` NULL, "a rule a release brought" in the contract of the merge rules) and the time of the change, as
-- `20261227235950_release_gates_of_the_constant` does, so no row claims that an admin chose it. The trigger of the table keeps the row before in
-- `hub.row_history` (rule E-66).

ALTER TABLE hub.core_merge_rule ADD COLUMN database_notice boolean NOT NULL DEFAULT false;

INSERT INTO hub.core_merge_rule AS mr (org_id, repo, base, merge_after, pulls, database_notice, set_by, set_at)
SELECT r.org_id, lower(r.full_name), 'develop', 'both', 'all', true, NULL::uuid, now()
FROM hub.core_repo r
WHERE lower(r.full_name) = 'dfxswiss/backend' AND r.unlisted_at IS NULL AND r.coordinated
ON CONFLICT (org_id, repo, base) DO UPDATE
  SET database_notice = EXCLUDED.database_notice, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at
  WHERE NOT mr.database_notice;
