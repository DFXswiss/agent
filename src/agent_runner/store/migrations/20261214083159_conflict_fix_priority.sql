-- 20261214083159_conflict_fix_priority: platform prompts take the cause conflict_fix and a priority: the hub's priority-1 order (ADR-1088)
-- requires: 20261212065927_monitor_turn_end
-- The hub's order "fix merge conflicts" (ADR-1088 section 6, `agent_runner.github.autofix`) is handed to the task's
-- newest main session as a prompt of the platform: `runner.platform_prompt.cause` (HOT-28, migrations
-- 0040_platform_continuation, 0041_turn_retry, 0048_branch_keeper, 0064_mode_wake, 20261210102738_wait_wake and
-- 20261211195312_monitor_cause) also takes `conflict_fix`, and `priority` names the hub's priority of the prompt (1 for
-- that order, NULL for every other prompt): while a row of priority 1 is not accepted, the deliverer registers no
-- person's prompt for its session (`agent_runner.prompts.deliver`). The partial index keeps that look small.
-- Additive: older code ignores the column.
ALTER TABLE runner.platform_prompt DROP CONSTRAINT platform_prompt_cause_check;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_cause_check
    CHECK (cause IN ('credit', 'model', 'retry', 'branch', 'mode', 'wait', 'monitor', 'conflict_fix'));
ALTER TABLE runner.platform_prompt ADD COLUMN priority smallint CHECK (priority IS NULL OR priority >= 1);
CREATE INDEX platform_prompt_priority_open ON runner.platform_prompt (session_id)
    WHERE priority IS NOT NULL AND accepted_at IS NULL;
