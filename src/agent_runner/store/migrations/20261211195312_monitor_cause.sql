-- 20261211195312_monitor_cause: platform prompts take the cause monitor: a monitor's notice to the hosted orchestrator (ADR-940 P3)
-- requires: 20261210102738_wait_wake
-- The notice of a monitor (a brake, stale, recovered, or the end of a turn after a wake or after the orchestrator's own
-- prompt) is handed to the owner's hosted orchestrator session as a prompt of the platform
-- (`agent_runner.monitor.notices`, ADR-940 section 7): `runner.platform_prompt.cause` (HOT-28, migrations
-- 0040_platform_continuation, 0041_turn_retry, 0048_branch_keeper, 0064_mode_wake and 20261210102738_wait_wake) also
-- takes `monitor`. It is stored for nobody: a notice is the platform's, never a person's instruction.
ALTER TABLE runner.platform_prompt DROP CONSTRAINT platform_prompt_cause_check;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_cause_check
    CHECK (cause IN ('credit', 'model', 'retry', 'branch', 'mode', 'wait', 'monitor'));
