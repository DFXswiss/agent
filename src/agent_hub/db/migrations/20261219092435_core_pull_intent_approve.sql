-- 20261219092435_core_pull_intent_approve: widens the kind CHECK of hub.core_pull_intent to the approval of a fork's held runs (ci_approve, ADR-1661 step 5)
-- requires: 20261218175158_pr_flow_intent
--
-- The planner of the hub's pull request orchestration (`agent_hub.prflow.plan`) gets the intent `ci_approve`: the
-- approval of the initial runs GitHub holds for a fork's head (`action_required`), as the A38 guard's
-- `workflow_approval` approves them, once per head and open cycle, only while the hub's own facts of the head allow it
-- (`agent_hub.prflow.facts`). `prflow.live` carries it out like the other GitHub writes (`plan.WRITES`). The CHECK of
-- `kind` keeps every kind of migration `20261218175158_pr_flow_intent` and adds this one; no row changes.

ALTER TABLE hub.core_pull_intent DROP CONSTRAINT core_pull_intent_kind_check;
ALTER TABLE hub.core_pull_intent ADD CONSTRAINT core_pull_intent_kind_check CHECK (kind IN ('ci_cancel', 'draft_hold',
  'status', 'review_1', 'review_2', 'fix_review', 'ci_dispatch', 'ci_recover', 'ci_rerun', 'fix_checks', 'conflict',
  'ready', 'merge_request', 'ask', 'ci_approve'));
