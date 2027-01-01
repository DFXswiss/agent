-- 20261231234915_platform_prompt_jobs: the prompts that hold a job are found by the job, not by their session (#4786)
-- requires: 20261231110130_platform_prompt_covers
-- Before a notice with jobs of the coordinator is handed, the runner looks for the prompts that hold one of them
-- (`agent_runner.notices.delivery`, `_TAKEN` and `_PENDING`), the second read under the lock of the session's row. The
-- index on `session_id` gave every prompt with a list the session ever got, so both reads grew with its history. This
-- index gives only the prompts that hold one of the jobs asked for, a few whatever the history. `fastupdate = off`:
-- a write goes to its place at once, so no read walks a pending list. Nothing else reads the index it replaces; an
-- older runner's reads have the same condition and use this one.
CREATE INDEX platform_prompt_jobs ON runner.platform_prompt USING gin (notice_covers) WITH (fastupdate = off)
    WHERE notice_covers IS NOT NULL;
DROP INDEX runner.platform_prompt_covers;
