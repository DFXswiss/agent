-- 0065_hosted_orchestrators: any number of hosted orchestrators per user (ADR-432 section 7; 11-agent-access.md
-- section 11a).
--
-- The table of 0053 held one row per user (primary key `user_id`). A user now has any number of hosted orchestrators,
-- one row per task: the task becomes the primary key (it was unique already, so every existing row stays valid) and
-- `user_id` keeps an index for the list of the user's hosted orchestrators, newest first. Existing rows stay as they
-- are, closed tasks included (their row still marks the task's fixed profile).
--
-- `number` tells the user's open hosted orchestrators apart ("Orchestrator", "Orchestrator 2", ...): the hub gives a new
-- one the smallest number that no open one of the user holds. Existing rows are numbered per user in the order of their
-- creation; only the numbers of open ones matter, so a closed one's number is free again.

ALTER TABLE hub.hosted_orchestrator DROP CONSTRAINT hosted_orchestrator_pkey;
ALTER TABLE hub.hosted_orchestrator ADD CONSTRAINT hosted_orchestrator_pkey PRIMARY KEY (task_id);
ALTER TABLE hub.hosted_orchestrator DROP CONSTRAINT hosted_orchestrator_task_id_key;
CREATE INDEX hosted_orchestrator_user ON hub.hosted_orchestrator (user_id, created_at DESC);
ALTER TABLE hub.hosted_orchestrator ADD COLUMN number integer;
UPDATE hub.hosted_orchestrator h SET number = n.number
  FROM (SELECT task_id, row_number() OVER (PARTITION BY user_id ORDER BY created_at, task_id) AS number
        FROM hub.hosted_orchestrator) n
  WHERE n.task_id = h.task_id;
ALTER TABLE hub.hosted_orchestrator ALTER COLUMN number SET NOT NULL;
ALTER TABLE hub.hosted_orchestrator ADD CONSTRAINT hosted_orchestrator_number CHECK (number >= 1);
