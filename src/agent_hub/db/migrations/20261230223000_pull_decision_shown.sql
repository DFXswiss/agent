-- 20261230223000_pull_decision_shown: the last outcomes the hub knows of the rules of a head, for the tree of the merge conditions
-- requires: 20261224120000_pull_decision_rules
-- requires: 20261229125830_decision_blockers_total
--
-- The hub decides on kept facts only while they are fresh. Without fresh ones `rules` names the one rule `facts`, so the
-- page of a pull request lost the outcome of every other rule, although the hub still kept facts of exactly this head.
-- `shown_rules` keeps these outcomes in the form of `rules`: those of the newest facts of the head, also of facts too
-- old to decide on; `shown_facts_built_at` is when the hub built these facts. They are shown only and decide nothing:
-- `rules`, `verdict` and `blockers` stay exactly as they are, and no merge, no Ready and no hand-over reads the two
-- columns. `agent_hub.evaluation.decide` writes them with every decision, keeps them for a decision of the same head
-- that has none, and clears them for another head.
--
-- Codes, state words and the commit only, never a name, a path, a title or a text (E-67). A change of them alone keeps no
-- history version, as one of the times: the report of `agent_hub.evaluation.replay` takes the time of a version as the
-- time the hub decided.
--
-- Null until the next decision of a pull request, at most one cycle of the job. Additive: the previous hub code starts
-- on this schema and names neither column; `head` in `shown_rules` says which commit they judged, so what it leaves
-- behind is never shown for another one. The table has at most one row per pull request of a core repository, and a new
-- column without a default writes none of them.

ALTER TABLE hub.core_pull_decision
  ADD COLUMN shown_rules jsonb
    CONSTRAINT core_pull_decision_shown_rules CHECK (shown_rules IS NULL OR jsonb_typeof(shown_rules) = 'object'),
  ADD COLUMN shown_facts_built_at timestamptz;

DROP TRIGGER core_pull_decision_history ON hub.core_pull_decision;
CREATE TRIGGER core_pull_decision_history AFTER UPDATE OR DELETE ON hub.core_pull_decision
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '',
    'assessed_at,facts_built_at,source_changed_at,blockers_total,shown_rules,shown_facts_built_at');
