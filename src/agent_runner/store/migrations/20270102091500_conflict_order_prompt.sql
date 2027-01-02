-- 20270102091500_conflict_order_prompt: the conflict row names the hub's order that told its conflict
-- requires: 0061_keeper_findings
--
-- A conflict reaches a session once, by the watch's notice or by the hub's order "fix merge conflicts" (ADR-608, ADR-1088).
-- `runner.branch_keeper.order_prompt_id` is the platform prompt of the order that was handed for the row's conflict, null
-- where the watch's own notice tells it: whoever hands first takes the row, and the other one hands nothing, also after a
-- restart of the runner. Older rows have none: their notice was the watch's own.
ALTER TABLE runner.branch_keeper ADD COLUMN order_prompt_id uuid;
