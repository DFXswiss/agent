-- 20261227201500_merge_rule_ignores: Whether an ignored test run must name its repair, a field of the merge rule (ADR-3374)
-- requires: 20261227090552_core_merge_rule
--
-- `repair_ignores` says whether a pull request into the base of a rule that ignores a row of the repository's list of
-- test runs longer than the base does must name the task that repairs it, or its overrun of 100 ms, for the hub to merge
-- it (`agent_hub.automerge.ignores`). It is false for every rule until an admin sets it, as without a rule. The hub that
-- runs before this release writes a rule without the column, which leaves it as it is.
--
-- The row below is the one the owner decided on 2026-12-27: dfxswiss/agent, develop. The trigger of the table keeps the
-- row before in `hub.row_history` (rule E-66).

ALTER TABLE hub.core_merge_rule ADD COLUMN repair_ignores boolean NOT NULL DEFAULT false;

UPDATE hub.core_merge_rule SET repair_ignores = true WHERE repo = 'dfxswiss/agent' AND base = 'develop';
