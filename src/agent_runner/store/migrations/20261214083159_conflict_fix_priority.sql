-- 20261214083159_conflict_fix_priority: platform prompts take the cause fix_order, a priority and the hub's hold: the hub's priority-1 order (ADR-1088)
-- requires: 20261212065927_monitor_turn_end
-- The hub's order "fix merge conflicts" (ADR-1088 section 6, `agent_runner.github.autofix`) is handed to the task's
-- newest main session as a prompt of the platform: `runner.platform_prompt.cause` (HOT-28, migrations
-- 0040_platform_continuation, 0041_turn_retry, 0048_branch_keeper, 0064_mode_wake, 20261210102738_wait_wake and
-- 20261211195312_monitor_cause) also takes `fix_order`; `priority` names the hub's priority of the prompt (1 for that
-- order, NULL for every other prompt), `handed_at` the newest hand-over to the guest and `hold_until` the end of the
-- hold the hub set on the order (`hold_s`): while a row of a priority is not accepted and its hold has not ended, the
-- deliverer registers no person's prompt for its session (`agent_runner.prompts.deliver`). The partial index keeps that
-- look small. Additive: older code ignores the columns.
ALTER TABLE runner.platform_prompt DROP CONSTRAINT platform_prompt_cause_check;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_cause_check
    CHECK (cause IN ('credit', 'model', 'retry', 'branch', 'mode', 'wait', 'monitor', 'fix_order'));
ALTER TABLE runner.platform_prompt ADD COLUMN priority smallint CHECK (priority IS NULL OR priority >= 1);
ALTER TABLE runner.platform_prompt ADD COLUMN handed_at timestamptz;
ALTER TABLE runner.platform_prompt ADD COLUMN hold_until timestamptz;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_priority_hold
    CHECK (priority IS NULL OR (handed_at IS NOT NULL AND hold_until IS NOT NULL));
CREATE INDEX platform_prompt_priority_open ON runner.platform_prompt (session_id)
    WHERE priority IS NOT NULL AND accepted_at IS NULL;
