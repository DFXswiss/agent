-- 0061_pr_missing: a task that changes a repository without a pull request is marked "no PR" (contracts/changes/
-- DRAFT-PR.md; docs/pull-request-lifecycle.md "Draft publication"; 02-data-model.md section 2.4).
--
-- `session.draft_missing_since` is the first change of a repository the session's task made without a draft pull
-- request its guest knew, as the device reported it with the outbox audit `session.pr_missing` (its detail `since`;
-- `agent_hub.contexts.outbox`; the first report of a session stays). The column is not named after pull requests: the
-- hub keeps no pull-request data (`hub.pr_link` holds only opaque tags). A task row names `no_pr_at` - the earliest of
-- its sessions plus ten minutes - while the task has no linked pull request (`hub.pr_link`) that is open or merged
-- (`outcome` not `closed`); such a link clears the mark without a write. NULL for every existing session: nothing
-- changes for anybody by the migration.

ALTER TABLE hub.session ADD COLUMN draft_missing_since timestamptz NULL;
