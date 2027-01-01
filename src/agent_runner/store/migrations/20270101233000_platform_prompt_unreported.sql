-- 20270101233000_platform_prompt_unreported: a notice of an open pull request whose delivery the hub has not taken yet
-- requires: 20261231234915_platform_prompt_jobs
--
-- The guard of open pull requests may take an order back once its session has the prompt (ADR-1517 section 10), and the
-- hub lists such an order no more. Its `delivered` counts all the same, so the runner reports it until the hub took it,
-- also after a restart (#5303).
-- `notice_unreported`: the notice the prompt hands, written with its `covers` (`notice_covers`) before the registration
-- is sent (`agent_runner.notices.delivery._keeping`), and NULL again once the hub took the report or answered `404`. A
-- column of its own, since `notice_id` binds the continuation of an early stop, and an older runner reads every row
-- with one as such. That runner does not read this column.
ALTER TABLE runner.platform_prompt ADD COLUMN notice_unreported uuid NULL;
-- Only the accepted prompts with an open report, in the order the runner pages them (`delivery.unreported`): a prompt
-- the guest refused or never took is not in it.
CREATE INDEX platform_prompt_unreported ON runner.platform_prompt (created_at, prompt_id)
    WHERE notice_unreported IS NOT NULL AND accepted_at IS NOT NULL;
