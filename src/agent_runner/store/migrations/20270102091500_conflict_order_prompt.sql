-- 20270102091500_conflict_order_prompt: the conflict row names the hub's order and the reminder of its conflict
-- requires: 0061_keeper_findings
--
-- A conflict reaches a session once, by the watch's notice or by the hub's order "fix merge conflicts" (ADR-608, ADR-1088).
-- `runner.branch_keeper.order_prompt_id` is the platform prompt of the order that was handed for the row's conflict, null
-- where the watch's own notice tells it: whoever hands first takes the row, and the other one hands nothing, also after a
-- restart of the runner. Older rows have none: their notice was the watch's own.
--
-- One reminder names several conflicts of a session (ADR-608 section 7). `reminder_prompt_id` is the platform prompt of the
-- one that named the row's conflict, `reminder_at` the hub's time it was ordered with and `reminder_handed_at` when it was
-- handed over. They are null again once the hub acknowledged the report of it, so neither a restart nor a report that got
-- lost makes the runner hand a second reminder of a conflict the session was just reminded of.
ALTER TABLE runner.branch_keeper ADD COLUMN order_prompt_id uuid;
ALTER TABLE runner.branch_keeper ADD COLUMN reminder_prompt_id uuid;
ALTER TABLE runner.branch_keeper ADD COLUMN reminder_at timestamptz;
ALTER TABLE runner.branch_keeper ADD COLUMN reminder_handed_at timestamptz;
