-- 20261228083000_merge_rule_verified_rows: Which repository owes the verified verdict on its heavy test rows, a field of the merge rule in place of a constant (ADR-3478)
-- requires: 20261227201500_merge_rule_ignores
--
-- `verified_rows` says that the repository names the verdict `heavy test rows` in an annotation of its light workflow,
-- and that the hub makes no head of it Ready and merges none without a green one (`agent_hub.automerge.heavyrows`).
-- One rule with it holds for every pull request of the repository, whatever its base. It is false for every rule until
-- an admin sets it, as without a rule. The hub that runs before this release writes a rule without the column, which
-- leaves it as it is.
--
-- Until this release a constant of the hub (`heavyrows.WORKFLOWS`) held dfxswiss/agent to it, whether or not a rule
-- names the repository. A rule about a repository is a setting (owner decision of 2026-12-26), so the constant is this
-- row now, written for every organization that keeps the repository: no head loses its hold by this migration, and
-- nobody has to set anything. A new row has the values that hold without one; an existing one keeps its other values,
-- and the trigger of the table keeps the row before in `hub.row_history` (rule E-66).

ALTER TABLE hub.core_merge_rule ADD COLUMN verified_rows boolean NOT NULL DEFAULT false;

INSERT INTO hub.core_merge_rule AS mr (org_id, repo, base, merge_after, pulls, set_by, set_at, verified_rows)
SELECT DISTINCT r.org_id, lower(r.full_name), 'develop', 'both', 'all', NULL::uuid, now(), true
FROM hub.core_repo r
WHERE lower(r.full_name) = 'dfxswiss/agent'
ON CONFLICT (org_id, repo, base) DO UPDATE SET verified_rows = true WHERE NOT mr.verified_rows;
