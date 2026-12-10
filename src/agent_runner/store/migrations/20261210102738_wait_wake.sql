-- 20261210102738_wait_wake: A ping may wake an idle main session; platform prompts take the cause wait
-- The wake of an idle main session for a subagent or an operation it waits for is a prompt of the platform like the
-- wake of a working mode's driver (`pings.wake`, 05-runner.md section 9): `runner.platform_prompt.cause` (HOT-28,
-- migrations 0040_platform_continuation, 0041_turn_retry, 0048_branch_keeper and 0064_mode_wake) also takes `wait`. The
-- wake is stored only when it is handed over, with the person of the session's last turn, so its turn is reported as
-- the platform's and the hub never counts it as a delivered instruction of a person. `runner.ping.wake`: false for a
-- ping that never wakes an idle session (the end of a child whose VM moved: the ping of its last turn told the parent
-- of that turn already).
ALTER TABLE runner.platform_prompt DROP CONSTRAINT platform_prompt_cause_check;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_cause_check
    CHECK (cause IN ('credit', 'model', 'retry', 'branch', 'mode', 'wait'));

ALTER TABLE runner.ping ADD COLUMN wake boolean NOT NULL DEFAULT true;
