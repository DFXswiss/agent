-- 0082_task_links: links between two tasks of one organization (ADR-455 section 4; 02-data-model.md section 2.4,
-- 03-api.md section 4.6).
--
-- A link is plaintext metadata - two task IDs, a kind code, the user who made it and the time - so the hub keeps it and
-- shows it on both tasks without a scan of sealed events. `blocks` reads "is blocked by" and `duplicates` "is duplicated
-- by" from the other task; `relates` reads the same from both. One link of a kind exists per unordered pair
-- (`task_link_pair`): `relates` both ways would be the same link, mutual `blocks` or `duplicates` contradict each
-- other. A task never links to itself. A deleted task deletes its links. `task_link_from` and `task_link_to` serve the
-- links of a task. Like `hub.task` (`org_id`, `owner_id`, `assignee_id`), the organization and the user are plain IDs
-- without a foreign key: an export restores the rows in any order and a user's account may be deleted.

CREATE TABLE hub.task_link (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  from_task_id  uuid        NOT NULL REFERENCES hub.task (id) ON DELETE CASCADE,
  to_task_id    uuid        NOT NULL REFERENCES hub.task (id) ON DELETE CASCADE,
  kind          text        NOT NULL CHECK (kind IN ('relates', 'blocks', 'duplicates')),
  created_by    uuid        NOT NULL,
  created_at    timestamptz NOT NULL,
  CHECK (from_task_id <> to_task_id)
);

CREATE UNIQUE INDEX task_link_pair
  ON hub.task_link (LEAST(from_task_id, to_task_id), GREATEST(from_task_id, to_task_id), kind);
CREATE INDEX task_link_from ON hub.task_link (from_task_id);
CREATE INDEX task_link_to ON hub.task_link (to_task_id);

-- A link is never changed, only created or deleted: the writer gets no UPDATE.
REVOKE ALL ON hub.task_link FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.task_link TO {writer};
