-- 20261231110130_platform_prompt_covers: an index for the prompts of a session that keep the jobs they hold (#4745)
-- requires: 20261223213040_platform_prompt_refused
-- Before a notice with jobs of the coordinator is handed, the runner looks for them in the prompts of the same session
-- that keep a list (`runner.platform_prompt.notice_covers`): one the guest accepted (`agent_runner.notices.delivery`,
-- `_TAKEN`), and one it neither accepted nor refused (`_PENDING`). A session keeps every prompt the runner wrote for it
-- until the task's wipe, so the partial index holds only those with a list. Additive: older code ignores it.
CREATE INDEX platform_prompt_covers ON runner.platform_prompt (session_id) WHERE notice_covers IS NOT NULL;
