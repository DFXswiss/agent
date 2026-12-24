-- 20261224120000_pull_decision_rules: The outcome of every rule of a stored decision, for the tree of merge conditions (#2505)
-- requires: 20261222132748_e93_pull_decision
--
-- The page of a pull request shows every condition of its merge as a tree (`agent_hub.mergepolicy.tree`), each with the
-- state the hub's own decision used. `hub.core_pull_decision` kept only the failing rules (`blockers`); `rules` keeps the
-- outcome of every rule of the same assessment: `{{"head", "stage", "authorization", "rules": [[code, outcome, word]]}}`,
-- where `word` is the fact's own state word (`success`, `missing`, ...) or null. It holds codes and the commit only, never
-- a name, a path, a title or a text (E-67), and no time, so a pass that changes nothing keeps no history version.
--
-- `rules` is null for a decision whose assessment failed and for one the previous hub code wrote first. The previous
-- hub code names no `rules` and leaves those of an existing row as they are; `head` says which commit they judged, so
-- rules of an older commit are never shown as those of the current one.
--
-- Additive: the previous hub code starts on this schema.

ALTER TABLE hub.core_pull_decision ADD COLUMN rules jsonb
  CONSTRAINT core_pull_decision_rules CHECK (rules IS NULL OR jsonb_typeof(rules) = 'object');
