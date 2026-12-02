-- 0065_hosted_orchestrators: any number of hosted orchestrators per user (ADR-432 section 7; 11-agent-access.md
-- section 11a).
--
-- The table of 0053 held one row per user (primary key `user_id`). A user now has any number of hosted orchestrators,
-- one row per task: the task becomes the primary key (it was unique already, so every existing row stays valid) and
-- `user_id` keeps an index for the list of the user's hosted orchestrators, newest first. Existing rows stay as they
-- are, closed tasks included (their row still marks the task's fixed profile).

ALTER TABLE hub.hosted_orchestrator DROP CONSTRAINT hosted_orchestrator_pkey;
ALTER TABLE hub.hosted_orchestrator ADD CONSTRAINT hosted_orchestrator_pkey PRIMARY KEY (task_id);
ALTER TABLE hub.hosted_orchestrator DROP CONSTRAINT hosted_orchestrator_task_id_key;
CREATE INDEX hosted_orchestrator_user ON hub.hosted_orchestrator (user_id, created_at DESC);
