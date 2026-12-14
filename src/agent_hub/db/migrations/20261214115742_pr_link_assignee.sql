-- 20261214115742_pr_link_assignee: The responsible person a member set by hand for one pull-request link; null: the responsible person of its task.
--
-- Every pull request on the pages of a workgroup has one responsible person, as every task has one (calm pages WP-6,
-- the owner's order of 2026-12-14). By default it is the responsible person of the task the link belongs to (the
-- task's `assignee_id`, else who opened the task, which the client reads from the task's signed events, KOR-04); a
-- member with `task:write` in the workgroup may set another one for the link by hand
-- (the route `assignee` of a link, `agent_hub.contexts.store.set_assignee`, audit `pr.assignee`), and null returns the link to the
-- responsible person of its task. The column is the same concept and form as `hub.task.assignee_id`
-- (`0044_captured_tasks`): an active user member of the organization, kept as an ID without a foreign key, so a member
-- who leaves never removes a row (KONZEPT E-66); the previous value of a change stays in `row_history`.

ALTER TABLE hub.pr_link ADD COLUMN assignee_id uuid NULL;
