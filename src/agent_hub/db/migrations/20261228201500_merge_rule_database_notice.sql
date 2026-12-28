-- 20261228201500_merge_rule_database_notice: Whether the hub judges the database change notice, a field of the merge rule (ADR-3826, amendment of 2026-12-28)
-- requires: 20261227201500_merge_rule_ignores
--
-- `database_notice` says whether the hub judges the database change notice of a pull request into the base of a rule
-- itself (`agent_hub.automerge.rules.database_notice`); a pull request into another base of a repository with such a
-- rule passes that check. It is false for every rule until an admin sets it, as without a rule, and the route refuses
-- it for `main`. The hub that runs before this release writes a rule without the column, which leaves it as it is.
--
-- The row below keeps the judgement in force from the first start: the one repository whose workflow it implements,
-- with its base `develop`, for the organization that lists it as a coordinated one. It is named here and not taken from
-- the kept facts of its trusted configuration, because the companion change of that repository takes the workflow out
-- of the required ones. A rule that exists keeps its other values; a new one is `both` for all, the default. The
-- trigger of the table keeps the row before in `hub.row_history` (rule E-66).

ALTER TABLE hub.core_merge_rule ADD COLUMN database_notice boolean NOT NULL DEFAULT false;

INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, database_notice, set_by, set_at)
SELECT r.org_id, lower(r.full_name), 'develop', 'both', 'all', true, NULL, now()
FROM hub.core_repo r
WHERE lower(r.full_name) = 'dfxswiss/backend' AND r.unlisted_at IS NULL AND r.coordinated
ON CONFLICT (org_id, repo, base) DO UPDATE SET database_notice = true;
