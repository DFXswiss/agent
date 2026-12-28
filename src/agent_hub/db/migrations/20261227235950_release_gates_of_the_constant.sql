-- 20261227235950_release_gates_of_the_constant: The release gates three repositories had by a constant are values of the setting (ADR-1153, amendment of 2026-12-28)
-- requires: 20261227185500_core_merge_rule_release_gate
--
-- Until this release a constant of the hub (`DECLARED_GATES`) held every release into `main` of dfxswiss/agent,
-- dfxswiss/app and dfxswiss/wallet-api until the status `release gate` passed on its head, whatever the setting said. A
-- rule about a repository is a setting (owner decision of 2026-12-26), so the three are rows of `hub.core_merge_rule` now.
--
-- The constant held whether or not an organization coordinates the repository, so the rows are written for every
-- organization that keeps it. A stored `both` had no effect beside the constant, so it becomes `release_gate` as well:
-- no release loses its gate by this migration. The trigger of the table keeps the row before in `hub.row_history`.

INSERT INTO hub.core_merge_rule AS mr (org_id, repo, base, merge_after, pulls, set_by, set_at)
SELECT DISTINCT r.org_id, lower(r.full_name), 'main', 'release_gate', 'all', NULL::uuid, now()
FROM hub.core_repo r
WHERE lower(r.full_name) IN ('dfxswiss/agent', 'dfxswiss/app', 'dfxswiss/wallet-api')
ON CONFLICT (org_id, repo, base) DO UPDATE
  SET merge_after = EXCLUDED.merge_after, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at
  WHERE mr.merge_after <> EXCLUDED.merge_after;
